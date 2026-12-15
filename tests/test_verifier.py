"""Offline tests for web verification and the writer's input. No real model, search or page fetch."""

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import httpx
import httpx2
from google import genai
from google.genai import types

from ai_power_social_news_platform.config import Settings
from ai_power_social_news_platform.evidence_provider.gemini_verifier import (
    FetchedPage, GeminiVerifier, SourcePost, VerifyOutput, canonical_url, fetch_page, found_by_search,
    public_http_url, resolve_claims, verification_passes,
)
from ai_power_social_news_platform.text_summarizer.llm_client import LLMError
from ai_power_social_news_platform.workers.writer import build_news_input

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
MODULE = "ai_power_social_news_platform.evidence_provider.gemini_verifier"
POSTS = [
    SourcePost(ref="P1", x_post_id="2131466959531442389", text="GPT-6.3 Astra is rolling out today.",
               username="OpenAI", created_at="2026-12-11T17:00:00.000Z", metrics={"like_count": 38942},
               raw_sha256="a" * 64, first_seen_at=NOW),
    SourcePost(ref="P2", x_post_id="2129235852333322526", text="OpenAI secretly testing Astra 6.3?",
               username="pr0mptcat", created_at="2026-12-05T10:00:00.000Z", metrics={}, raw_sha256="b" * 64,
               first_seen_at=NOW),
]


def page(url, stance="supports", quote="Astra is available today.", publisher="OpenAI", published="2026-12-11"):
    return {"url": url, "publisher": publisher, "published_date": published, "stance": stance, "quote": quote}


def claim(text, kind="factual", verdict="supported", evidence=(), sources=("P1",)):
    return {"text": text, "kind": kind, "source_posts": list(sources), "verdict": verdict,
            "rationale": "Because the sources say so.", "evidence": list(evidence)}


def output(*claims):
    return VerifyOutput.model_validate({"claims": list(claims)})


def fetch_ok(url):
    return FetchedPage(final_url=url + "?utm_source=x#top", sha256="c" * 64, retrieved_at=NOW)


def fetch_blocked(url):
    return None


class ResolveTests(unittest.TestCase):
    def test_attributed_claim_is_proven_by_the_post(self):
        [c] = resolve_claims(output(claim("OpenAI announced that Astra is rolling out today.", kind="attributed",
                                          verdict="not_enough_info")), POSTS, fetch_blocked, now=NOW)
        self.assertEqual(c.verdict, "supported")
        self.assertEqual([(e.source_check, e.sha256, e.canonical_url) for e in c.evidence],
                         [("x_post", "a" * 64, "https://x.com/OpenAI/status/2131466959531442389")])

    def test_fetched_page_keeps_verdict_with_canonical_url(self):
        [c] = resolve_claims(output(claim("Astra is available in ChatGPT today.",
                                          evidence=[page("https://openai.com/index/astra")])), POSTS, fetch_ok, now=NOW)
        self.assertEqual(c.verdict, "supported")
        e = c.evidence[0]
        self.assertEqual((e.source_check, e.canonical_url, e.published_at.date().isoformat()),
                         ("fetched", "https://openai.com/index/astra", "2026-12-11"))

    def test_blocked_page_counts_only_if_search_returned_its_site(self):
        cited = output(claim("Astra is available in ChatGPT today.", evidence=[page("https://www.openai.com/index/astra")]))
        [c] = resolve_claims(cited, POSTS, fetch_blocked, [{"title": "openai.com", "uri": "https://vertexaisearch/x"}], now=NOW)
        self.assertEqual((c.verdict, c.evidence[0].source_check), ("supported", "search_result"))
        [c] = resolve_claims(cited, POSTS, fetch_blocked, [{"title": "theverge.com", "uri": "https://vertexaisearch/y"}], now=NOW)
        self.assertEqual((c.verdict, c.evidence), ("not_enough_info", []))
        self.assertIn("Downgraded", c.rationale)

    def test_refuted_needs_refuting_evidence(self):
        [c] = resolve_claims(output(claim("Astra was cancelled.", verdict="refuted",
                                          evidence=[page("https://example.com/a", stance="context")])), POSTS, fetch_ok, now=NOW)
        self.assertEqual(c.verdict, "not_enough_info")

    def test_unknown_posts_social_links_and_private_urls_are_dropped(self):
        claims = resolve_claims(output(
            claim("A claim no picked post makes.", sources=["P9"]),
            claim("Astra launched for paid users.", evidence=[
                page("https://x.com/OpenAI/status/1"), page("http://127.0.0.1:8000/api/health"),
                page("http://localhost/x"), page("https://news.example.org/astra")]),
            claim("Astra launched for paid users.", evidence=[page("https://news.example.org/astra")]),
        ), POSTS, fetch_ok, now=NOW)
        self.assertEqual(len(claims), 1)  # unknown source dropped, duplicate text merged
        self.assertEqual([e.url for e in claims[0].evidence], ["https://news.example.org/astra"])

    def test_auto_continue_rule(self):
        self.assertTrue(verification_passes(3, 0, 1))
        self.assertTrue(verification_passes(1, 0, 1))      # half unverified is still fine
        self.assertFalse(verification_passes(1, 0, 2))     # most claims unverified
        self.assertFalse(verification_passes(5, 1, 0))     # anything refuted
        self.assertFalse(verification_passes(0, 0, 0))

    def test_url_helpers(self):
        self.assertFalse(public_http_url("http://10.0.0.5/x"))
        self.assertFalse(public_http_url("file:///etc/passwd"))
        self.assertTrue(public_http_url("https://openai.com/index"))
        self.assertEqual(canonical_url("HTTPS://News.Example.org/a?utm_medium=x&id=3#frag"), "https://news.example.org/a?id=3")
        self.assertIsNotNone(found_by_search("https://blog.openai.com/x", [{"title": "openai.com", "uri": "u"}]))
        self.assertIsNone(found_by_search("https://notopenai.com/x", [{"title": "openai.com", "uri": "u"}]))


class FetchTests(unittest.TestCase):
    def client(self, handler):
        return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)

    def test_hashes_html_and_follows_redirects(self):
        def handler(request):
            if request.url.path == "/old":
                return httpx.Response(301, headers={"location": "https://example.org/new"})
            return httpx.Response(200, headers={"content-type": "text/html"}, content=b"<html>Astra</html>")
        with self.client(handler) as c:
            fetched = fetch_page("https://example.org/old", c)
        self.assertEqual(fetched.final_url, "https://example.org/new")
        self.assertEqual(len(fetched.sha256), 64)

    def test_refusals_and_non_pages_return_none(self):
        for response in (httpx.Response(403, headers={"content-type": "text/html"}),
                         httpx.Response(200, headers={"content-type": "image/png"}, content=b"png")):
            with self.subTest(response.status_code), self.client(lambda r, resp=response: resp) as c:
                self.assertIsNone(fetch_page("https://example.org/x", c))


class GeminiVerifierTests(unittest.TestCase):
    def call(self, handler):
        client = genai.Client(api_key="offline-test-key", http_options=types.HttpOptions(
            httpx_client=httpx2.Client(transport=httpx2.MockTransport(handler))))
        with patch(MODULE + ".genai.Client", return_value=client):
            return GeminiVerifier(Settings("offline-test-key", "configured-model")).check("Astra", "2026-12-11", POSTS)

    def test_request_uses_google_search_and_schema(self):
        body_out = {"claims": [claim("Astra is available in ChatGPT today.", evidence=[page("https://openai.com/a")])]}
        captured = []

        def handler(request):
            captured.append(json.loads(request.content))
            return httpx2.Response(200, json={
                "candidates": [{"content": {"role": "model", "parts": [{"text": "```json\n" + json.dumps(body_out) + "\n```"}]},
                                "finishReason": "STOP", "index": 0,
                                "groundingMetadata": {"webSearchQueries": ["GPT-6.3 Astra launch"],
                                                      "groundingChunks": [{"web": {"uri": "https://vertexaisearch/r", "title": "openai.com"}}]}}],
                "modelVersion": "offline-test-model", "responseId": "r1"})
        reply = self.call(handler)
        body = captured[0]
        self.assertIn("googleSearch", body["tools"][0])
        self.assertEqual(body["generationConfig"]["responseMimeType"], "application/json")
        self.assertEqual(json.loads(body["contents"][0]["parts"][0]["text"])["posts"][0]["author"], "@OpenAI")
        self.assertEqual(reply.search_queries, ["GPT-6.3 Astra launch"])
        self.assertEqual(reply.search_results, [{"title": "openai.com", "uri": "https://vertexaisearch/r"}])
        self.assertEqual(reply.output.claims[0].verdict, "supported")

    def test_schema_sent_without_length_limits_and_limits_applied_after(self):
        from ai_power_social_news_platform.evidence_provider.gemini_verifier import parse_output, wire_schema

        sent = json.dumps(wire_schema(VerifyOutput.model_json_schema()))
        for key in ("maxLength", "minItems", "maxItems", "minLength"):
            self.assertNotIn(key, sent)
        many = {"claims": [claim(f"Claim number {i} about Astra.", evidence=[page(f"https://e.org/{j}") for j in range(6)])
                           for i in range(10)] + [claim("tiny")]}
        out = parse_output(json.dumps(many))
        self.assertEqual(len(out.claims), 8)
        self.assertEqual(len(out.claims[0].evidence), 4)

    def test_asset_list_keeps_public_pages_once(self):
        from ai_power_social_news_platform.evidence_provider.gemini_verifier import asset_targets, parse_output

        idea = lambda url, what="Launch post": {"url": url, "kind": "page", "what": what, "why": "Open on it.",  # noqa: E731
                                                "publisher": "OpenAI"}
        out = parse_output(json.dumps({"claims": [claim("Astra launched today.")], "assets": [
            idea("https://openai.com/index/astra/?utm_source=x"), idea("https://openai.com/index/astra/"),
            idea("https://x.com/OpenAI/status/1"), idea("http://10.0.0.1/x"), idea("https://e.org/a", what=" "),
        ] + [idea(f"https://e.org/{i}") for i in range(10)]}))
        self.assertEqual(len(out.assets), 8)
        rows = asset_targets(out)
        self.assertEqual(rows[0], {"url": "https://openai.com/index/astra/", "kind": "page", "what": "Launch post",
                                   "why": "Open on it.", "publisher": "OpenAI"})
        self.assertEqual(len(rows), 5)    # of 8: duplicate, X link, private address dropped (blank "what" never kept)
        self.assertEqual(parse_output(json.dumps({"claims": [claim("Astra launched today.")]})).assets, [])

    def test_quota_error_explains_billing(self):
        with self.assertRaisesRegex(LLMError, "billing"):
            self.call(lambda r: httpx2.Response(429, json={"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED"}}))


class WriterInputTests(unittest.TestCase):
    ROWS = [{"x_post_id": "2131466959531442389", "raw_sha256": "a" * 64, "first_seen_at": NOW,
             "post": {"id": "2131466959531442389", "text": "GPT-6.3 Astra is rolling out today.", "author_id": "1",
                      "created_at": "2026-12-11T17:00:00.000Z"},
             "author": {"id": "1", "username": "OpenAI", "name": "OpenAI"}}]

    def checked(self, verdict, kind="factual", check="fetched", stance="supports"):
        return {"id": 7, "text": "Astra is available in ChatGPT today.", "kind": kind, "verdict": verdict,
                "rationale": "r", "evidence": [{"canonical_url": "https://openai.com/a", "source_check": check, "stance": stance}]}

    def test_supported_factual_claims_become_facts(self):
        news, claims = build_news_input("Astra", "2026-12-11", self.ROWS, [self.checked("supported")], skipped_by=None)
        self.assertEqual(news["facts"], [{"id": "F1", "text": "Astra is available in ChatGPT today.",
                                          "source_urls": ["https://openai.com/a"]}])
        self.assertEqual(claims, {"F1": 7})
        self.assertEqual(news["posts"][0]["author"], "OpenAI")

    def test_refuted_and_unverified_become_notes_and_skip_is_said(self):
        news, claims = build_news_input("Astra", "2026-12-11", self.ROWS,
                                        [self.checked("refuted", stance="refutes"), self.checked("not_enough_info")],
                                        skipped_by=None)
        self.assertEqual((news["facts"], claims), ([], {}))
        notes = news["source_notes"]
        self.assertTrue(any(n.startswith("Contradicted online claim") and "never state it as fact" in n for n in notes))
        self.assertTrue(any(n.startswith("Unconfirmed online view") and "some users think" in n for n in notes))
        self.assertTrue(any(n.startswith("What people online think") for n in notes))
        news, _ = build_news_input("Astra", "2026-12-11", self.ROWS, [], skipped_by="Rui")
        self.assertTrue(any("skipped by the editor (Rui)" in n for n in news["source_notes"]))


if __name__ == "__main__":
    unittest.main()
