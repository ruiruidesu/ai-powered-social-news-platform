"""Collect the material a video editor can use for a story.

From the picked posts: each post's photos, videos and GIFs (downloaded as files)
and a screenshot of the post as X's own embed shows it. From the pages that
verification cited: a screenshot of the page and one with the quoted line
highlighted. From asset targets (links inside the picked
posts, and the pages the verifier listed as worth showing): a screenshot each.
A site that shows a bot check is recorded as failed with that reason, for the
person to capture in their own browser or upload; nothing tries to get around
it. Nothing is generated: every asset is real source material.

Every asset keeps where it came from and who made the original. Getting one
asset wrong never stops the others; the failures are recorded too.
"""

import hashlib
import logging
import mimetypes
import re
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Protocol
from urllib.parse import urlsplit

import httpx

from ..evidence_provider.gemini_verifier import canonical_url, public_http_url
from ..telemetry import external_call

log = logging.getLogger("newsdesk.assets")

ASSET_ROOT = Path(__file__).resolve().parents[2] / "state" / "assets"
MAX_MEDIA_BYTES = 300 * 1024 * 1024
TIME_BUDGET_S = 300       # one collection pass; what is left over is collected on the next pass
DOWNLOAD_LIMIT_S = 180    # one file
EMBED_URL = "https://platform.twitter.com/embed/Tweet.html?id={id}&theme=light&lang=en&dnt=true&hideThread=true"
BOT_CHECK_TITLES = ("just a moment", "attention required", "access denied", "verify you are human",
                    "are you a robot", "security check", "pardon our interruption")
UPLOAD_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif", "video/mp4", "video/quicktime", "video/webm"}


# ----- what is stored -----------------------------------------------------------------
@dataclass(frozen=True)
class AssetRecord:
    kind: str
    source_key: str
    attribution: str
    description: str
    status: str = "ok"
    error: str | None = None
    x_post_id: str | None = None
    evidence_id: int | None = None
    target_id: int | None = None
    source_url: str | None = None
    quote: str | None = None
    path: str | None = None
    mime: str | None = None
    bytes: int | None = None
    sha256: str | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None

    def failed(self, error: str) -> "AssetRecord":
        """The same asset, recorded as not collected (a failed row has no file)."""
        return replace(self, status="failed", error=error[:300], path=None, mime=None, bytes=None, sha256=None)

    def params(self, story_id: int, created_by: str) -> dict[str, Any]:
        return {**self.__dict__, "story_id": story_id, "created_by": created_by}


class FileStore:
    """Files under state/assets/story-<id>/, named by content hash."""

    def __init__(self, root: Path = ASSET_ROOT) -> None:
        self.root = root

    def save(self, story_id: int, chunks: Iterable[bytes], ext: str, limit: int = MAX_MEDIA_BYTES) -> tuple[str, str, int]:
        folder = self.root / f"story-{story_id}"
        folder.mkdir(parents=True, exist_ok=True)
        digest, size = hashlib.sha256(), 0
        tmp = folder / f".incoming-{datetime.now(timezone.utc).strftime('%H%M%S%f')}"
        try:
            with tmp.open("wb") as out:
                for chunk in chunks:
                    size += len(chunk)
                    if size > limit:
                        raise ValueError(f"file is larger than {limit // (1024 * 1024)} MB")
                    digest.update(chunk)
                    out.write(chunk)
            if size == 0:
                raise ValueError("empty file")
            sha = digest.hexdigest()
            name = f"{sha[:20]}.{ext.lstrip('.').lower() or 'bin'}"
            target = folder / name
            if target.exists():
                tmp.unlink()
            else:
                tmp.replace(target)
            return f"story-{story_id}/{name}", sha, size
        finally:
            if tmp.exists():
                tmp.unlink()

    def resolve(self, rel: str) -> Path:
        path = (self.root / rel).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ValueError("asset path outside the asset folder")
        return path


# ----- the browser part (a fake in tests) ------------------------------------------------
@dataclass
class PostCard:
    png: bytes | None
    media: list[dict[str, Any]] = field(default_factory=list)   # X embed mediaDetails
    error: str | None = None


@dataclass
class PageShots:
    top: bytes | None
    quotes: dict[str, bytes | None] = field(default_factory=dict)
    title: str | None = None
    error: str | None = None


class Renderer(Protocol):
    def post_card(self, x_post_id: str) -> PostCard: ...
    def page(self, url: str, quotes: list[str]) -> PageShots: ...


class EdgeRenderer:
    """Headless Microsoft Edge through Playwright, with its own honest user agent."""

    def __enter__(self) -> "EdgeRenderer":
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            # Windows: the installed Edge. Elsewhere (Linux containers): Playwright's own Chromium.
            channel = "msedge" if sys.platform == "win32" else None
            self._browser = self._pw.chromium.launch(channel=channel, headless=True)
        except Exception:
            self._pw.stop()
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        self._browser.close()
        self._pw.stop()

    def post_card(self, x_post_id: str) -> PostCard:
        ctx = self._browser.new_context(viewport={"width": 600, "height": 1200}, device_scale_factor=2, locale="en-US")
        ctx.set_default_timeout(20_000)
        try:
            page = ctx.new_page()
            found: dict[str, Any] = {}

            def on_response(response: Any) -> None:
                if "tweet-result" in response.url and response.ok:
                    try:
                        found["post"] = response.json()
                    except Exception:
                        pass

            page.on("response", on_response)
            page.goto(EMBED_URL.format(id=x_post_id), wait_until="networkidle", timeout=30_000)
            article = page.locator("article").first
            if page.locator("article").count() == 0:
                return PostCard(None, error="X's embed did not show the post (deleted, protected or not embeddable)")
            article.wait_for(state="visible", timeout=10_000)
            page.wait_for_timeout(800)   # let the media thumbnails paint
            return PostCard(article.screenshot(), (found.get("post") or {}).get("mediaDetails") or [])
        finally:
            ctx.close()

    def page(self, url: str, quotes: list[str]) -> PageShots:
        ctx = self._browser.new_context(viewport={"width": 1280, "height": 800}, device_scale_factor=1.5, locale="en-US")
        ctx.set_default_timeout(20_000)
        try:
            page = ctx.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            try:
                page.wait_for_load_state("networkidle", timeout=8_000)
            except Exception:
                pass
            title = page.title()
            if any(t in title.lower() for t in BOT_CHECK_TITLES):
                return PageShots(None, title=title, error="the site showed a bot check to the automated browser; "
                                                          "upload a screenshot you take yourself")
            if response is not None and response.status >= 400:
                return PageShots(None, title=title, error=f"the site answered HTTP {response.status}")
            top = page.screenshot()
            shots: dict[str, bytes | None] = {}
            for quote in quotes:
                shots[quote] = self._highlight(page, quote)
            return PageShots(top, shots, title)
        finally:
            ctx.close()

    @staticmethod
    def _highlight(page: Any, quote: str) -> bytes | None:
        for snippet in quote_snippets(quote):
            box = page.evaluate(HIGHLIGHT_JS, snippet)
            if box:
                page.wait_for_timeout(600)
                png = page.screenshot()
                page.evaluate("document.getElementById('__newsdesk_mark')?.remove()")
                return png
        return None


# Finds the text (across elements), scrolls it to the middle and draws a box over it.
HIGHLIGHT_JS = """(snippet) => {
  getSelection().removeAllRanges();
  if (!window.find(snippet, false, false, true, false, true, false)) return null;
  const range = getSelection().getRangeAt(0);
  // Page coordinates, so the box stays on the text however the page scrolls (some scroll smoothly).
  const rects = Array.from(range.getClientRects()).map(r => ({x: r.left + scrollX, y: r.top + scrollY, w: r.width, h: r.height}));
  getSelection().removeAllRanges();
  if (!rects.length) return null;
  const layer = document.createElement('div');
  layer.id = '__newsdesk_mark';
  layer.style.cssText = 'position:absolute;left:0;top:0;width:0;height:0;pointer-events:none;z-index:2147483647';
  for (const r of rects) {
    const m = document.createElement('div');
    m.style.cssText = `position:absolute;left:${r.x - 3}px;top:${r.y - 2}px;width:${r.w + 6}px;height:${r.h + 4}px;` +
      'background:rgba(255,214,0,.38);outline:3px solid #f5b400;border-radius:3px';
    layer.appendChild(m);
  }
  document.body.appendChild(layer);
  const middle = rects[0].y + (rects[rects.length - 1].y + rects[rects.length - 1].h - rects[0].y) / 2;
  document.documentElement.style.scrollBehavior = 'auto';
  document.body.style.scrollBehavior = 'auto';
  window.scrollTo({left: 0, top: Math.max(0, middle - innerHeight / 2), behavior: 'instant'});
  return rects.length;
}"""


def quote_snippets(quote: str) -> list[str]:
    """Pieces of the quote to look for, longest first: the whole quote as written and with plain dashes and
    apostrophes (models and pages differ), then shorter runs of words if the whole one is not found."""
    raw = re.sub(r"\s+", " ", quote).strip().strip('"“”').rstrip(".…")
    plain = raw.replace("‑", "-").replace("’", "'")
    curly = plain.replace("'", "’")
    out = [t for t in (raw, plain, curly) if len(t) <= 400]
    for text in (raw, plain):
        words = text.split(" ")
        for n in (12, 8, 5):
            if len(words) > n:
                out.append(" ".join(words[:n]))
                out.append(" ".join(words[len(words) // 2: len(words) // 2 + n]))
    return [s for s in dict.fromkeys(out) if len(s) >= 15]


# ----- X media -------------------------------------------------------------------------
def media_by_key(media_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in media_rows:
        m = row["media"] if "media" in row else row
        if m.get("media_key") and m["media_key"] not in out:   # rows come newest first
            out[m["media_key"]] = m
    return out


def best_mp4(variants: list[dict[str, Any]]) -> str | None:
    mp4 = [v for v in variants if v.get("content_type") == "video/mp4" and v.get("url")]
    return max(mp4, key=lambda v: v.get("bitrate") or 0)["url"] if mp4 else None


def embed_variants(media_key: str, index: int, details: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Video variants from X's embed for one media key: matched by its numeric id, else by position."""
    number = media_key.split("_", 1)[-1]
    videos = [d for d in details if d.get("type") in ("video", "animated_gif")]
    for d in videos:
        variants = (d.get("video_info") or {}).get("variants") or []
        if any(number in (v.get("url") or "") for v in variants) or number in (d.get("media_url_https") or ""):
            return variants
    return ((videos[index].get("video_info") or {}).get("variants") or []) if index < len(videos) else []


def photo_url(url: str) -> str:
    """The original-size image: pbs.twimg.com serves it with name=orig."""
    return url if "?" in url else url + "?name=orig"


def ext_for(url: str, mime: str | None, default: str) -> str:
    suffix = Path(urlsplit(url).path).suffix.lstrip(".").lower()
    if suffix in ("jpg", "jpeg", "png", "webp", "gif", "mp4", "mov", "webm"):
        return suffix
    return (mimetypes.guess_extension(mime or "") or f".{default}").lstrip(".")


# ----- gathering -----------------------------------------------------------------------
class _Records(list):
    """A list of records that hands each one to `sink` as it is added (so it is stored at once)."""

    def __init__(self, sink: Callable[[AssetRecord], None] | None) -> None:
        super().__init__()
        self.sink = sink

    def append(self, record: AssetRecord) -> None:   # type: ignore[override]
        super().append(record)
        if self.sink is not None:
            try:
                self.sink(record)
            except Exception as exc:   # stored again with the rest at the end
                log.warning("assets: could not store %s right away: %s", record.source_key, exc)


class AssetGatherer:
    """Collects what is missing for one story. Already collected assets are not fetched again."""

    def __init__(self, store: FileStore | None = None, renderer_factory: Any = EdgeRenderer,
                 client: httpx.Client | None = None, created_by: str = "writer",
                 time_budget_s: float = TIME_BUDGET_S) -> None:
        self.store = store or FileStore()
        self.time_budget_s = time_budget_s
        self._deadline = float("inf")
        self.renderer_factory = renderer_factory
        self.client = client
        self.created_by = created_by
        self._sink: Callable[[AssetRecord], None] | None = None

    def _records(self) -> _Records:
        return _Records(self._sink)

    def gather(self, story_id: int, posts: list[dict[str, Any]], media_rows: list[dict[str, Any]],
               checked: list[dict[str, Any]], have: set[str],
               targets: list[dict[str, Any]] = (),  # type: ignore[assignment]
               on_record: Callable[[AssetRecord], None] | None = None) -> list[AssetRecord]:
        """posts: Q54 rows; media_rows: Q70 rows; checked: Q62 rows; have: source keys already stored ok;
        targets: Q79 rows; on_record: called with each record as soon as it is made (to show it at once)."""
        records: list[AssetRecord] = []
        self._sink = on_record
        self._deadline = time.monotonic() + self.time_budget_s
        own_client = self.client is None
        client = self.client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60.0, connect=15.0),
                                             headers={"User-Agent": "NewsDesk-AssetCollector/1.0"})
        try:
            with self.renderer_factory() as renderer:
                records += self._from_posts(story_id, posts, media_by_key(media_rows), have, renderer, client)
                shot = {t["url"] for t in targets if f"target:{t['id']}" in have}
                records += self._from_pages(story_id, checked, have, renderer, shot)
                records += self._from_targets(story_id, targets, cited_pages(checked), have, renderer)
        finally:
            if own_client:
                client.close()
        return records

    # posts: screenshot + media
    def _from_posts(self, story_id: int, posts: list[dict[str, Any]], media: dict[str, dict[str, Any]],
                    have: set[str], renderer: Renderer, client: httpx.Client) -> list[AssetRecord]:
        records = self._records()
        for row in posts:
            if self._out_of_time():
                break
            post, author = row["post"], row["author"] or {}
            x_id = row["x_post_id"]
            log.info("assets: post %s", x_id)
            user = author.get("username") or "unknown"
            post_url = f"https://x.com/{user}/status/{x_id}"
            text = re.sub(r"\s+", " ", post.get("text") or "").strip()
            excerpt = text if len(text) <= 120 else text[:117] + "…"
            keys = (post.get("attachments") or {}).get("media_keys") or []
            want_card = f"x_card:{x_id}" not in have
            want_media = [k for k in keys if f"x_media:{k}" not in have]
            if not want_card and not want_media:
                continue
            card = self._safe_card(renderer, x_id) if want_card or any(
                (media.get(k) or {}).get("type") in ("video", "animated_gif") and not (media.get(k) or {}).get("variants")
                for k in want_media) else PostCard(None)
            if want_card:
                base = AssetRecord(kind="x_post_card", source_key=f"x_card:{x_id}", attribution=f"@{user} on X",
                                   description=f"Screenshot of @{user}'s post: “{excerpt}”",
                                   x_post_id=x_id, source_url=post_url)
                records.append(self._save_png(story_id, base, card.png) if card.png else
                               base.failed(card.error or "no screenshot"))
            for index, key in enumerate(keys):
                if key in want_media:
                    records.append(self._media(story_id, key, index, media.get(key) or {}, card, x_id, user,
                                               post_url, excerpt, client))
        return records

    def _out_of_time(self) -> bool:
        if time.monotonic() < self._deadline:
            return False
        log.info("assets: time budget used up; the rest is collected next time")
        return True

    def _timed(self, chunks: Iterable[bytes]) -> Iterable[bytes]:
        stop = min(self._deadline + 60, time.monotonic() + DOWNLOAD_LIMIT_S)
        for chunk in chunks:
            if time.monotonic() > stop:
                raise ValueError("download took too long")
            yield chunk

    def _safe_card(self, renderer: Renderer, x_id: str) -> PostCard:
        with external_call("X post embed", "screenshot") as call:
            try:
                card = renderer.post_card(x_id)
            except Exception as exc:
                card = PostCard(None, error=f"post screenshot failed: {type(exc).__name__}")
            call.error = card.error
        return card

    @staticmethod
    def _safe_page(renderer: Renderer, url: str, quotes: list[str]) -> PageShots:
        with external_call("Web page screenshot", "screenshot") as call:
            try:
                shots = renderer.page(url, quotes)
            except Exception as exc:
                shots = PageShots(None, error=f"page screenshot failed: {type(exc).__name__}")
            call.error = shots.error
        return shots

    def _media(self, story_id: int, key: str, index: int, m: dict[str, Any], card: PostCard, x_id: str, user: str,
               post_url: str, excerpt: str, client: httpx.Client) -> AssetRecord:
        kind = {"photo": "x_photo", "video": "x_video", "animated_gif": "x_gif"}.get(m.get("type", ""), "x_photo")
        seconds = f" {round(m['duration_ms'] / 1000)}s" if m.get("duration_ms") else ""
        label = {"x_photo": "Photo", "x_video": f"Video{seconds}", "x_gif": "GIF"}[kind]
        base = AssetRecord(kind=kind, source_key=f"x_media:{key}", attribution=f"@{user} on X",
                           description=f"{label} from @{user}'s post: “{excerpt}”", x_post_id=x_id,
                           source_url=post_url, width=_int(m.get("width")), height=_int(m.get("height")),
                           duration_ms=_int(m.get("duration_ms")))
        if not m:
            return base.failed("X did not return this media's details")
        if kind == "x_photo":
            url = m.get("url")
            if not url:
                return base.failed("no image address")
            url = photo_url(url)
        else:
            variants = m.get("variants") or embed_variants(key, index, card.media)
            url = best_mp4(variants)
            if not url:
                return base.failed(card.error or "no downloadable video for this post")
        return self._download(story_id, base, url, client)

    def _download(self, story_id: int, base: AssetRecord, url: str, client: httpx.Client) -> AssetRecord:
        if not public_http_url(url):
            return base.failed("not a public address")
        with external_call("X media download", "download") as call:
            record = self._fetch_file(story_id, base, url, client)
            call.error = record.error
        return record

    def _fetch_file(self, story_id: int, base: AssetRecord, url: str, client: httpx.Client) -> AssetRecord:
        try:
            with client.stream("GET", url) as r:
                if r.status_code != 200:
                    return base.failed(f"download answered HTTP {r.status_code}")
                mime = r.headers.get("content-type", "").split(";")[0].strip() or None
                path, sha, size = self.store.save(story_id, self._timed(r.iter_bytes()), ext_for(url, mime, "bin"))
        except (httpx.HTTPError, ValueError, OSError) as exc:
            return base.failed(f"download failed: {type(exc).__name__}: {exc}"[:200])
        mime = mime or mimetypes.guess_type(path)[0]
        return replace(base, path=path, sha256=sha, bytes=size, mime=mime)

    def _save_png(self, story_id: int, base: AssetRecord, png: bytes) -> AssetRecord:
        path, sha, size = self.store.save(story_id, [png], "png")
        width, height = png_size(png)
        return replace(base, path=path, sha256=sha, bytes=size, mime="image/png", width=width, height=height)

    # pages: screenshot, highlighted quotes
    def _from_pages(self, story_id: int, checked: list[dict[str, Any]], have: set[str],
                    renderer: Renderer, shot: set[str] = frozenset()) -> list[AssetRecord]:  # type: ignore[assignment]
        """shot: pages already screenshotted as an asset target (their top screenshot is not taken twice)."""
        pages: dict[str, dict[str, Any]] = {}
        for claim in checked:
            for e in claim["evidence"]:
                if e.get("source_check") == "x_post" or e.get("id") is None or e.get("stance") == "context":
                    continue
                page = pages.setdefault(e["canonical_url"], {**e, "quotes": []})   # first evidence row names it
                quote = (e.get("quote") or "").strip()
                if quote and quote not in page["quotes"]:
                    page["quotes"].append(quote)
        records = self._records()
        for e in pages.values():
            eid = e["id"]
            if self._out_of_time():
                break
            log.info("assets: page %s", e["canonical_url"])
            url = e["canonical_url"]   # the page itself; the cited address may be a search redirect
            site = (urlsplit(e["canonical_url"]).hostname or "").removeprefix("www.")
            publisher = e.get("publisher") or site
            quote_keys = {q: hashlib.sha256(q.encode()).hexdigest()[:12] for q in e["quotes"]}
            want_top = f"page:{eid}" not in have and url not in shot
            want_quotes = [q for q in e["quotes"] if f"page_quote:{eid}:{quote_keys[q]}" not in have]
            if want_top or want_quotes:
                shots = self._safe_page(renderer, url, want_quotes)
                if want_top:
                    base = AssetRecord(kind="page_shot", source_key=f"page:{eid}", attribution=publisher,
                                       description=f"Screenshot of {publisher} ({site})" +   # a bot check's title is not the page's
                                                   (f": “{shots.title}”" if shots.title and shots.top else ""),
                                       evidence_id=eid, source_url=e["canonical_url"])
                    records.append(self._save_png(story_id, base, shots.top) if shots.top else
                                   base.failed(shots.error or "no screenshot"))
                for q in want_quotes:
                    base = AssetRecord(kind="page_quote", source_key=f"page_quote:{eid}:{quote_keys[q]}",
                                       attribution=publisher, quote=q, evidence_id=eid, source_url=e["canonical_url"],
                                       description=f"Screenshot of {publisher} with this line highlighted: “{q}”")
                    png = shots.quotes.get(q)
                    records.append(self._save_png(story_id, base, png) if png else base.failed(
                        shots.error or "the quoted line was not found on the page as the browser saw it"))
        return records


    # asset targets: links in the posts, pages the verifier listed
    def _from_targets(self, story_id: int, targets: list[dict[str, Any]], cited: set[str], have: set[str],
                      renderer: Renderer) -> list[AssetRecord]:
        records = self._records()
        for t in targets:
            key = f"target:{t['id']}"
            if key in have or t["url"] in cited:
                continue   # done, or the cited page's own screenshot covers it
            if self._out_of_time():
                break
            log.info("assets: target %s", t["url"])
            site = (urlsplit(t["url"]).hostname or "").removeprefix("www.")
            publisher = t.get("publisher") or site
            shots = self._safe_page(renderer, t["url"], [])
            note = f" Suggested use: {t['why']}" if t.get("why") else ""
            if t.get("kind") == "video":
                note += " (The video's page; to use the footage, get it from the publisher where its license allows.)"
            base = AssetRecord(kind="page_shot", source_key=key, attribution=publisher, target_id=t["id"],
                               x_post_id=t.get("x_post_id"), source_url=t["url"],
                               description=f"Screenshot of {publisher} ({site}): {t['what']}" +
                                           (f" — page title “{shots.title}”" if shots.title and shots.top else "") + "." + note)
            records.append(self._save_png(story_id, base, shots.top) if shots.top else
                           base.failed(shots.error or "no screenshot"))
        return records


def cited_pages(checked: list[dict[str, Any]]) -> set[str]:
    """The web pages verification cited (the cited-page screenshots cover these)."""
    return {e["canonical_url"] for c in checked for e in c["evidence"]
            if e.get("source_check") != "x_post" and e.get("id") is not None and e.get("stance") != "context"}


SKIP_LINK_HOSTS = ("x.com", "twitter.com", "t.co", "pic.x.com", "pic.twitter.com")


def post_link_targets(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Links inside the picked posts (X returns them expanded) as asset targets. Media and X links are left out."""
    rows, seen = [], set()
    for row in posts:
        post, author = row["post"], row["author"] or {}
        user = author.get("username") or "unknown"
        for link in (post.get("entities") or {}).get("urls") or []:
            url = (link.get("unwound_url") or link.get("expanded_url") or "").strip()
            host = (urlsplit(url).hostname or "").lower()
            if not public_http_url(url) or host.endswith(SKIP_LINK_HOSTS) or link.get("media_key"):
                continue
            key = canonical_url(url)
            if key in seen:
                continue
            seen.add(key)
            title = (link.get("title") or "").strip()
            rows.append({"url": key, "origin": "post_link", "kind": "page",
                         "what": f"Page linked in @{user}'s post" + (f": “{title[:200]}”" if title else ""),
                         "why": None, "publisher": None, "x_post_id": row["x_post_id"], "run_id": None})
    return rows


def png_size(png: bytes) -> tuple[int | None, int | None]:
    if png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) >= 24:
        return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
    return None, None


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def visual_assets(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The assets the editor picked (Q84 rows) as the Text Summarizer's visual_assets (IDs A<id>, stable
    across rewrites). A video the AI watched carries its segments, so a shot can name its seconds."""
    out = []
    for a in rows:
        if a["status"] != "ok":
            continue
        video = (a["mime"] or "").startswith("video/")
        extra = []
        if a.get("width") and a.get("height"):
            extra.append(f"{a['width']}x{a['height']}")
        url = a.get("source_url")
        item = {"id": f"A{a['id']}", "kind": "video" if video else "image", "local_path": a["path"],
                "url": url if url and public_http_url(url) else None,
                "description": a["description"] + (f" ({', '.join(extra)})" if extra else ""),
                "availability": "available", "picked": True}
        review = a.get("review") or {}
        if video:
            if a.get("duration_ms"):
                item["duration_s"] = round(a["duration_ms"] / 1000, 1)
            if review.get("sha256") == a.get("sha256") and review.get("segments"):
                item["segments"] = review["segments"]
                item["description"] += f" AI summary of the footage: {review['summary']}"
        out.append(item)
    return out


def summary(records: list[AssetRecord]) -> str:
    ok = [r for r in records if r.status == "ok"]
    kinds: dict[str, int] = {}
    for r in ok:
        kinds[r.kind] = kinds.get(r.kind, 0) + 1
    parts = ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) or "nothing new"
    failed = len(records) - len(ok)
    return parts + (f"; {failed} could not be made" if failed else "")
