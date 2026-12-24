"""Verify the claims in picked posts with Gemini and Google Search.

One model call extracts the claims, searches the web, and gives each claim a
verdict with the pages it relied on. Python then keeps only what it can check:
every cited page is fetched and hashed. A page that refuses our fetch (many
block scripts) is kept only if Google Search returned its site for this
request, and is marked as such. A verdict left without evidence drops to
not_enough_info. Attributed claims ("X posted that ...") are proven by the
post itself, stored verbatim by the collector.
"""

import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..config import Settings
from ..telemetry import external_call
from ..text_summarizer.llm_client import LLMError, billing_hint

PROMPT = Path(__file__).with_name("prompts") / "verify_prompt.md"
MAX_CLAIMS = 8
MAX_EVIDENCE = 4
MAX_ASSET_IDEAS = 8
MAX_PAGE_BYTES = 3_000_000


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class CitedPage(_Model):
    url: str
    publisher: str
    published_date: str
    stance: Literal["supports", "refutes", "context"]
    quote: str


class CheckedClaim(_Model):
    text: Annotated[str, Field(min_length=5, max_length=500)]
    kind: Literal["attributed", "factual"]
    source_posts: list[str] = Field(min_length=1)
    verdict: Literal["supported", "refuted", "not_enough_info"]
    rationale: Annotated[str, Field(min_length=1)]
    evidence: list[CitedPage] = Field(max_length=MAX_EVIDENCE)


class AssetIdea(_Model):
    """A page worth showing in the video, noted while searching (not evidence)."""
    url: str
    kind: Literal["page", "video", "image", "document"]
    what: str
    why: str
    publisher: str


class VerifyOutput(_Model):
    claims: list[CheckedClaim] = Field(min_length=1, max_length=MAX_CLAIMS)
    assets: list[AssetIdea] = Field(default_factory=list, max_length=MAX_ASSET_IDEAS)


@dataclass(frozen=True)
class SourcePost:
    """A picked post as the verifier sees it; `ref` is P1, P2, ... in the prompt."""
    ref: str
    x_post_id: str
    text: str
    username: str | None
    created_at: str | None
    metrics: dict[str, Any]
    raw_sha256: str
    first_seen_at: datetime

    @property
    def url(self) -> str:
        return f"https://x.com/{self.username or 'i'}/status/{self.x_post_id}"


@dataclass(frozen=True)
class VerifyReply:
    output: VerifyOutput
    model: str
    response_id: str
    search_queries: list[str]
    search_results: list[dict[str, str]]  # {"title": site, "uri": Google redirect link} from grounding


@dataclass(frozen=True)
class FetchedPage:
    final_url: str
    sha256: str
    retrieved_at: datetime


@dataclass
class ResolvedEvidence:
    url: str
    canonical_url: str
    publisher: str | None
    published_at: datetime | None
    retrieved_at: datetime
    sha256: str
    stance: str
    quote: str | None
    source_check: str  # fetched | x_post | search_result


@dataclass
class ResolvedClaim:
    text: str
    kind: str
    x_post_ids: list[str]
    verdict: str
    rationale: str
    evidence: list[ResolvedEvidence] = field(default_factory=list)


def build_prompt_input(topic: str, as_of: str, posts: list[SourcePost]) -> str:
    return json.dumps({"topic": topic, "as_of": as_of, "posts": [
        {"id": p.ref, "author": f"@{p.username}" if p.username else None, "created_at": p.created_at,
         "text": p.text, "metrics": p.metrics} for p in posts]}, ensure_ascii=False)


class GeminiVerifier:
    def __init__(self, settings: Settings):
        self.settings = settings

    def check(self, topic: str, as_of: str, posts: list[SourcePost]) -> VerifyReply:
        config = types.GenerateContentConfig(
            system_instruction=PROMPT.read_text(encoding="utf-8"),
            tools=[types.Tool(google_search=types.GoogleSearch())],
            response_mime_type="application/json",
            response_json_schema=wire_schema(VerifyOutput.model_json_schema()),
            max_output_tokens=24000,
        )
        with external_call("Gemini", "verify") as call:
            try:
                with genai.Client(
                    api_key=self.settings.api_key,
                    http_options=types.HttpOptions(timeout=240_000, retry_options=types.HttpRetryOptions(attempts=2)),
                ) as client:
                    response = client.models.generate_content(
                        model=self.settings.model, contents=build_prompt_input(topic, as_of, posts), config=config)
                    call.used(response, self.settings.model)
            except errors.APIError as exc:
                hint = (" (429 with search on: the Gemini project needs billing enabled for Google Search)"
                        if exc.code == 429 else billing_hint(exc.code))
                raise LLMError(f"Gemini request failed ({type(exc).__name__}, status={exc.code}){hint}.") from None
            feedback = response.prompt_feedback
            if feedback is not None and feedback.block_reason is not None:
                raise LLMError(f"The model declined this request ({feedback.block_reason}).")
            if not response.candidates:
                raise LLMError("Model response contained no candidates.")
            candidate = response.candidates[0]
            if candidate.finish_reason != types.FinishReason.STOP:
                raise LLMError(f"Model response was not completed (finish_reason={candidate.finish_reason}).")
            try:
                output = parse_output(strip_fence(response.text or ""))
            except (ValidationError, ValueError):
                raise LLMError("Verifier output did not match the required schema.") from None
        grounding = candidate.grounding_metadata
        results = [{"title": c.web.title or "", "uri": c.web.uri or ""}
                   for c in (grounding.grounding_chunks or [] if grounding else []) if c.web]
        return VerifyReply(output=output, model=response.model_version or self.settings.model,
                           response_id=response.response_id or "",
                           search_queries=list(grounding.web_search_queries or []) if grounding else [],
                           search_results=results)


# Gemini refuses schemas whose length limits make it too complex to serve ("too many
# states"), so it gets the shape only; the limits are applied here instead.
LIMIT_KEYS = {"minLength", "maxLength", "minItems", "maxItems", "title"}


def wire_schema(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: wire_schema(v) for k, v in node.items() if k not in LIMIT_KEYS}
    if isinstance(node, list):
        return [wire_schema(v) for v in node]
    return node


def parse_output(text: str) -> VerifyOutput:
    """Keep the first claims and pages up to the limits, drop claims of impossible length, then validate."""
    data = json.loads(text)
    claims = [c for c in (data.get("claims") or []) if isinstance(c, dict)
              and isinstance(c.get("text"), str) and 5 <= len(c["text"].strip()) <= 500][:MAX_CLAIMS]
    for c in claims:
        c["text"] = c["text"].strip()
        c["evidence"] = (c.get("evidence") or [])[:MAX_EVIDENCE]
    ideas = [a for a in (data.get("assets") or []) if isinstance(a, dict) and isinstance(a.get("url"), str)
             and isinstance(a.get("what"), str) and a["what"].strip()][:MAX_ASSET_IDEAS]
    return VerifyOutput.model_validate({**data, "claims": claims, "assets": ideas})


def asset_targets(output: VerifyOutput) -> list[dict[str, str]]:
    """The asset list as rows for asset_targets: public web pages only (X and Reddit are not screenshotted)."""
    rows, seen = [], set()
    for idea in output.assets:
        url = idea.url.strip()
        host = (urlsplit(url).hostname or "").lower()
        if not public_http_url(url) or host.endswith(("x.com", "twitter.com", "reddit.com", "t.co")):
            continue
        key = canonical_url(url)
        if key in seen:
            continue
        seen.add(key)
        rows.append({"url": key, "kind": idea.kind, "what": idea.what.strip()[:300],
                     "why": idea.why.strip()[:500] or None, "publisher": idea.publisher.strip()[:200] or None})
    return rows


def strip_fence(text: str) -> str:
    """Tolerate a ```json fence around the object; nothing else is repaired."""
    match = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", text, flags=re.S)
    return match.group(1) if match else text


# ----- evidence pages ----------------------------------------------------------
def public_http_url(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    host = parts.hostname.lower()
    if host == "localhost" or host.endswith((".local", ".localhost", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True  # a name, not an IP literal


def canonical_url(url: str) -> str:
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")])
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", query, ""))


def fetch_page(url: str, client: httpx.Client) -> FetchedPage | None:
    """GET a cited page; None if it is not a public page that answers 200 with HTML or text."""
    if not public_http_url(url):
        return None
    with external_call("Cited web page", "fetch") as call:
        page, call.error = _fetch(url, client)
    return page


def _fetch(url: str, client: httpx.Client) -> tuple[FetchedPage | None, str | None]:
    """The page, or why there is none."""
    try:
        with client.stream("GET", url) as response:
            if response.status_code != 200:
                return None, f"HTTP {response.status_code}"
            if not public_http_url(str(response.url)):
                return None, "redirected to an address that is not public"
            kind = response.headers.get("content-type", "")
            if not any(t in kind for t in ("text/html", "text/plain", "application/xhtml", "application/pdf")):
                return None, "not a readable page type"
            digest, size = hashlib.sha256(), 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_PAGE_BYTES:
                    return None, "page too large"
                digest.update(chunk)
            return FetchedPage(final_url=str(response.url), sha256=digest.hexdigest(),
                               retrieved_at=datetime.now(timezone.utc)), None
    except httpx.HTTPError as exc:
        return None, type(exc).__name__


def http_client() -> httpx.Client:
    return httpx.Client(follow_redirects=True, timeout=15.0, max_redirects=5, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/140.0 Safari/537.36 NewsdeskVerifier/0.1",
        "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.8",
    })


def _site(host: str) -> str:
    host = host.lower().strip().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def found_by_search(url: str, search_results: list[dict[str, str]]) -> dict[str, str] | None:
    """The grounding result for the cited page's site, if Google Search returned one this call."""
    host = _site(urlsplit(url).hostname or "")
    for result in search_results:
        site = _site(result.get("title", ""))
        if host and site and (host == site or host.endswith("." + site)):
            return result
    return None


def _date(value: str) -> datetime | None:
    try:
        return datetime.combine(date.fromisoformat(value.strip()), datetime.min.time(), timezone.utc)
    except ValueError:
        return None


def resolve_claims(output: VerifyOutput, posts: list[SourcePost],
                   fetch: Callable[[str], FetchedPage | None],
                   search_results: list[dict[str, str]] = (), now: datetime | None = None) -> list[ResolvedClaim]:
    """Keep what can be checked: known posts, retrievable pages, verdicts their evidence backs."""
    now = now or datetime.now(timezone.utc)
    by_ref = {p.ref: p for p in posts}
    resolved, seen = [], set()
    for claim in output.claims:
        sources = [by_ref[r] for r in dict.fromkeys(claim.source_posts) if r in by_ref]
        text = " ".join(claim.text.split())
        if not sources or text in seen:
            continue  # a claim no picked post makes is not this story's claim
        seen.add(text)
        out = ResolvedClaim(text=text, kind=claim.kind, x_post_ids=[p.x_post_id for p in sources],
                            verdict=claim.verdict, rationale=claim.rationale.strip(), evidence=[])
        if claim.kind == "attributed":
            # The stored post proves it was said; that is all an attributed claim asserts.
            out.verdict = "supported"
            for p in sources:
                out.evidence.append(ResolvedEvidence(
                    url=p.url, canonical_url=p.url, publisher=f"X @{p.username}" if p.username else "X",
                    published_at=_parse_iso(p.created_at), retrieved_at=p.first_seen_at, sha256=p.raw_sha256,
                    stance="supports", quote=p.text[:500], source_check="x_post"))
        for page in claim.evidence:
            if "x.com/" in page.url or "twitter.com/" in page.url:
                continue  # posts are sources, not independent evidence
            if not public_http_url(page.url):
                continue
            fetched = fetch(page.url)
            common = dict(url=page.url, publisher=page.publisher.strip() or None, published_at=_date(page.published_date),
                          stance=page.stance, quote=page.quote.strip()[:500] or None)
            if fetched is not None:
                out.evidence.append(ResolvedEvidence(**common, canonical_url=canonical_url(fetched.final_url),
                                                     retrieved_at=fetched.retrieved_at, sha256=fetched.sha256,
                                                     source_check="fetched"))
                continue
            result = found_by_search(page.url, search_results)
            if result is not None:
                # Not page content: the hash identifies the search result the page was found through.
                record = json.dumps({"cited_url": page.url, "search_result": result}, sort_keys=True)
                out.evidence.append(ResolvedEvidence(**common, canonical_url=canonical_url(page.url), retrieved_at=now,
                                                     sha256=hashlib.sha256(record.encode()).hexdigest(),
                                                     source_check="search_result"))
        needed = {"supported": "supports", "refuted": "refutes"}.get(out.verdict)
        if needed and not any(e.stance == needed for e in out.evidence):
            out.verdict = "not_enough_info"
            out.rationale += " (Downgraded: none of the cited pages could be retrieved or matched to a search result.)"
        resolved.append(out)
    return resolved


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def verification_passes(supported: int, refuted: int, not_enough_info: int) -> bool:
    """Continue to writing on its own only if nothing is refuted and most claims are not unverified."""
    total = supported + refuted + not_enough_info
    return total > 0 and refuted == 0 and not_enough_info * 2 <= total
