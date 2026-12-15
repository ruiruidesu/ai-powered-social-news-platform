"""Offline tests for the Asset Collector and the asset endpoints. No browser, no network."""

import hashlib
import tempfile
import unittest
from pathlib import Path

import httpx

from ai_power_social_news_platform.asset_collector import AssetGatherer, FileStore, visual_assets
from ai_power_social_news_platform.asset_collector.gather import (
    PageShots, PostCard, best_mp4, embed_variants, photo_url, post_link_targets, quote_snippets,
    summary,
)

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x02\x00\x00\x00\x01\x00" + b"\x00" * 40
POSTS = [{"x_post_id": "111", "post": {"id": "111", "text": "Introducing Astra. Watch this.",
                                        "attachments": {"media_keys": ["13_900", "3_901"]}},
          "author": {"id": "1", "username": "OpenAI"}}]
MEDIA = [{"media": {"media_key": "13_900", "type": "video", "duration_ms": 74466, "width": 1920, "height": 1080,
                    "preview_image_url": "https://pbs.twimg.com/amplify_video_thumb/900/img/a.jpg"}},
         {"media": {"media_key": "3_901", "type": "photo", "url": "https://pbs.twimg.com/media/HZ1.jpg",
                    "width": 1200, "height": 800}}]
CHECKED = [{"evidence": [
    {"id": 7, "url": "https://vertexaisearch.cloud.google.com/redirect/x", "canonical_url": "https://openai.com/astra",
     "publisher": "OpenAI", "published_at": "2026-12-10T00:00:00+00:00", "stance": "supports",
     "quote": "We're increasing usage by 3x.", "source_check": "fetched"},
    {"id": 8, "url": "https://x.com/OpenAI/status/111", "canonical_url": "https://x.com/OpenAI/status/111",
     "stance": "supports", "quote": "", "source_check": "x_post"},
]}]


class FakeRenderer:
    def __init__(self, blocked=False):
        self.blocked, self.cards, self.pages = blocked, [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def post_card(self, x_post_id):
        self.cards.append(x_post_id)
        return PostCard(PNG, [{"type": "video", "video_info": {"variants": [
            {"content_type": "application/x-mpegURL", "url": "https://video.twimg.com/amplify_video/900/pl/a.m3u8"},
            {"content_type": "video/mp4", "bitrate": 832000, "url": "https://video.twimg.com/amplify_video/900/vid/640.mp4"},
            {"content_type": "video/mp4", "bitrate": 10368000, "url": "https://video.twimg.com/amplify_video/900/vid/1920.mp4"},
        ]}}])

    def page(self, url, quotes):
        self.pages.append((url, list(quotes)))
        if self.blocked:
            return PageShots(None, title="Just a moment...", error="the site showed a bot check")
        return PageShots(PNG, {q: PNG for q in quotes}, "Introducing Astra")


def media_server(request):
    if request.url.host == "video.twimg.com":
        return httpx.Response(200, headers={"content-type": "video/mp4"}, content=b"mp4" * 1000)
    if request.url.host == "pbs.twimg.com":
        assert request.url.params.get("name") == "orig"
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"jpg" * 500)
    return httpx.Response(404)


class GatherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = FileStore(Path(self.tmp.name))
        self.client = httpx.Client(transport=httpx.MockTransport(media_server))
        self.addCleanup(self.client.close)

    def gather(self, renderer, have=frozenset()):
        g = AssetGatherer(self.store, renderer_factory=lambda: renderer, client=self.client)
        return g.gather(5, POSTS, MEDIA, CHECKED, set(have))

    def test_collects_post_media_and_screenshots_and_generates_nothing(self):
        renderer = FakeRenderer()
        records = {r.source_key: r for r in self.gather(renderer)}
        self.assertEqual(sorted(records), ["page:7", "page_quote:7:" + hashlib.sha256(b"We're increasing usage by 3x.").hexdigest()[:12],
                                           "x_card:111", "x_media:13_900", "x_media:3_901"])
        self.assertTrue(all(r.status == "ok" for r in records.values()))
        video = records["x_media:13_900"]
        self.assertEqual((video.kind, video.mime, video.duration_ms, video.attribution), ("x_video", "video/mp4", 74466, "@OpenAI on X"))
        self.assertEqual(video.bytes, 3000)   # the highest-bitrate mp4, not the playlist
        self.assertTrue((Path(self.tmp.name) / video.path).is_file())
        self.assertEqual(records["x_card:111"].width, 512)
        # the page is visited at its real address, not the search redirect; the post evidence is skipped
        self.assertEqual(renderer.pages, [("https://openai.com/astra", ["We're increasing usage by 3x."])])
        self.assertFalse(hasattr(renderer, "quote_card"))   # no image is drawn by the system

    def test_each_record_is_handed_over_as_soon_as_it_is_made(self):
        seen = []
        renderer = FakeRenderer()

        def sink(record):
            seen.append((record.source_key, list(renderer.pages)))
            if record.kind == "x_photo":
                raise RuntimeError("database hiccup")   # one failed store does not stop the pass

        g = AssetGatherer(self.store, renderer_factory=lambda: renderer, client=self.client)
        records = g.gather(5, POSTS, MEDIA, CHECKED, set(), on_record=sink)
        self.assertEqual([k for k, _ in seen], [r.source_key for r in records])
        self.assertEqual(seen[0][1], [])   # the post card was handed over before any page was visited

    def test_bot_check_is_recorded_not_evaded(self):
        records = {r.source_key.split(":")[0]: r for r in self.gather(FakeRenderer(blocked=True))}
        self.assertEqual((records["page"].status, records["page_quote"].status), ("failed", "failed"))
        self.assertIn("bot check", records["page"].error)
        self.assertNotIn("Just a moment", records["page"].description)   # the check page's title is not the page's
        self.assertNotIn("quote_card", records)   # no generated stand-in

    def test_already_collected_is_not_fetched_again(self):
        renderer = FakeRenderer()
        first = self.gather(renderer)
        again = self.gather(renderer, have={r.source_key for r in first})
        self.assertEqual(again, [])
        self.assertEqual(renderer.cards, ["111"])

    def test_asset_targets_are_screenshotted_once_and_cited_pages_not_twice(self):
        targets = [{"id": 1, "url": "https://openai.com/astra", "origin": "asset_plan", "kind": "page",
                    "what": "OpenAI's launch post", "why": "Open on the headline.", "publisher": "OpenAI", "x_post_id": None},
                   {"id": 2, "url": "https://www.youtube.com/watch?v=abc", "origin": "asset_plan", "kind": "video",
                    "what": "Launch video", "why": "", "publisher": "OpenAI", "x_post_id": None}]
        renderer = FakeRenderer()
        g = AssetGatherer(self.store, renderer_factory=lambda: renderer, client=self.client)
        records = {r.source_key: r for r in g.gather(5, POSTS, MEDIA, CHECKED, set(), targets)}
        self.assertNotIn("target:1", records)            # verification cited that page: its own screenshot covers it
        video = records["target:2"]
        self.assertEqual((video.kind, video.target_id, video.status), ("page_shot", 2, "ok"))
        self.assertIn("Launch video", video.description)
        self.assertIn("license", video.description)
        # before verification: the target is shot, and the cited page's top screenshot later is not taken twice
        renderer = FakeRenderer()
        g = AssetGatherer(self.store, renderer_factory=lambda: renderer, client=self.client)
        first = {r.source_key for r in g.gather(5, POSTS, MEDIA, [], set(), targets)}
        self.assertTrue({"target:1", "target:2"} <= first)
        later = {r.source_key for r in g.gather(5, POSTS, MEDIA, CHECKED, first, targets)}
        self.assertNotIn("page:7", later)
        self.assertTrue(any(k.startswith("page_quote:7:") for k in later))   # the highlighted line still is

    def test_links_in_posts_become_targets(self):
        posts = [{"x_post_id": "111", "author": {"username": "OpenAI"}, "post": {"entities": {"urls": [
            {"expanded_url": "https://openai.com/index/astra/?utm_source=x", "title": "Introducing Astra"},
            {"expanded_url": "https://x.com/OpenAI/status/111/video/1", "media_key": "13_900"},
            {"expanded_url": "https://twitter.com/i/web/status/111"},
            {"expanded_url": "http://127.0.0.1/admin"},
        ]}}}]
        rows = post_link_targets(posts)
        self.assertEqual([r["url"] for r in rows], ["https://openai.com/index/astra/"])
        self.assertEqual((rows[0]["origin"], rows[0]["x_post_id"]), ("post_link", "111"))
        self.assertIn("Introducing Astra", rows[0]["what"])

    def test_same_bytes_are_one_file(self):
        a = self.store.save(1, [b"same"], "png")
        b = self.store.save(1, [b"same"], "png")
        self.assertEqual(a, b)
        with self.assertRaises(ValueError):
            self.store.resolve("../../etc/passwd")
        with self.assertRaises(ValueError):
            self.store.save(1, [b"x" * 11], "bin", limit=10)


class HelperTests(unittest.TestCase):
    def test_video_variant_choice_and_photo_size(self):
        self.assertIsNone(best_mp4([{"content_type": "application/x-mpegURL", "url": "u"}]))
        details = [{"type": "video", "video_info": {"variants": [{"content_type": "video/mp4", "bitrate": 1, "url": "https://v/777/a.mp4"}]}},
                   {"type": "video", "video_info": {"variants": [{"content_type": "video/mp4", "bitrate": 1, "url": "https://v/888/b.mp4"}]}}]
        self.assertEqual(embed_variants("13_888", 0, details)[0]["url"], "https://v/888/b.mp4")   # by id, not position
        self.assertEqual(photo_url("https://pbs.twimg.com/media/X.jpg"), "https://pbs.twimg.com/media/X.jpg?name=orig")

    def test_quote_snippets_tolerate_typography(self):
        snippets = quote_snippets("We’re introducing GPT‑6.3 Astra, our new flagship model for your hardest work.")
        self.assertIn("We're introducing GPT-6.3 Astra, our new flagship model for your hardest work", snippets)
        self.assertTrue(all(len(s) >= 15 for s in snippets))

    def test_visual_assets_for_the_writer(self):
        rows = [{"id": 12, "status": "ok", "mime": "video/mp4", "path": "story-1/a.mp4", "description": "Video from @OpenAI",
                 "source_url": "https://x.com/OpenAI/status/1", "duration_ms": 74466, "width": 1920, "height": 1080},
                {"id": 13, "status": "failed", "mime": None, "path": None, "description": "x", "source_url": None},
                {"id": 14, "status": "ok", "mime": "image/png", "path": "story-1/b.png", "description": "Uploaded file",
                 "source_url": None}]
        rows[0].update(sha256="a" * 64, review={"sha256": "a" * 64, "summary": "A demo of the model.",
                                                "segments": [{"start_s": 0, "end_s": 6.5, "shows": "Logo", "speech": None}]})
        out = visual_assets(rows)
        self.assertEqual([a["id"] for a in out], ["A12", "A14"])
        self.assertEqual((out[0]["kind"], out[0]["duration_s"], out[0]["picked"]), ("video", 74.5, True))
        self.assertEqual(out[0]["segments"][0]["shows"], "Logo")
        self.assertIn("A demo of the model", out[0]["description"])
        self.assertIsNone(out[1]["url"])
        rows[0]["review"]["sha256"] = "b" * 64   # the file changed since the AI watched it: no stale segments
        self.assertNotIn("segments", visual_assets(rows)[0])

    def test_summary(self):
        from ai_power_social_news_platform.asset_collector import AssetRecord

        line = summary([AssetRecord("x_video", "k1", "a", "d"), AssetRecord("x_video", "k2", "a", "d").failed("no")])
        self.assertEqual(line, "1 x_video; 1 could not be made")


class UploadApiTests(unittest.TestCase):
    """The file endpoints with a stand-in for the database part."""

    class Store:
        def __init__(self):
            self.uploads = []

        def story(self, story_id):
            return {"id": story_id}

        def add_upload(self, story_id, **kw):
            self.uploads.append(kw)
            return 41

        def asset(self, asset_id):
            u = self.uploads[-1]
            return {"id": asset_id, "status": "ok", "path": u["path"], "mime": u["mime"]}

    def setUp(self):
        from fastapi.testclient import TestClient
        from ai_power_social_news_platform.api import create_app

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = self.Store()
        self.client = TestClient(create_app(self.store, asset_store=FileStore(Path(self.tmp.name))))
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_upload_then_serve_with_ranges(self):
        body = b"\x00\x00\x00\x18ftypmp42" + b"v" * 5000
        r = self.client.post("/api/stories/3/assets?filename=my%20clip.mp4", content=body, headers={"content-type": "video/mp4"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(self.store.uploads[0]["sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(self.store.uploads[0]["filename"], "my clip.mp4")
        got = self.client.get("/api/assets/41/file", headers={"range": "bytes=0-99"})
        self.assertEqual((got.status_code, len(got.content)), (206, 100))

    def test_refuses_other_file_types(self):
        r = self.client.post("/api/stories/3/assets?filename=run.exe", content=b"MZ", headers={"content-type": "application/x-msdownload"})
        self.assertEqual(r.status_code, 415)
        self.assertEqual(self.store.uploads, [])



class CaptureApiTests(unittest.TestCase):
    """Capture in the editor's Edge: the page's failed screenshot and quotes are filled in place."""

    class Store(UploadApiTests.Store):
        def __init__(self):
            super().__init__()
            self.filled, self.decisions = [], []
            self.group = [{"id": 25, "kind": "page_shot", "quote": None, "source_url": "https://openai.com/astra"},
                          {"id": 26, "kind": "page_quote", "quote": "Line one is here.", "source_url": "https://openai.com/astra"},
                          {"id": 27, "kind": "page_quote", "quote": "Line two is missing.", "source_url": "https://openai.com/astra"}]

        def page_group(self, story_id, asset_id):
            return self.group

        def fill_failed(self, story_id, asset_id, **kw):
            self.filled.append((asset_id, kw["how"], kw["width"]))
            return asset_id

        def record_capture(self, story_id, url, filled, missing):
            self.decisions.append((url, filled, missing))

    class Edge:
        def __init__(self, error=None):
            self.error, self.opened = error, []

        def open_page(self, url):
            self.opened.append(url)

        def capture(self, url, quotes):
            if self.error:
                raise self.error
            return PageShots(PNG, {"Line one is here.": PNG, "Line two is missing.": None}, "Astra")

    def client_for(self, edge):
        from fastapi.testclient import TestClient
        from ai_power_social_news_platform.api import create_app

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = self.Store()
        client = TestClient(create_app(self.store, asset_store=FileStore(Path(tmp.name)), edge=edge))
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def test_open_then_capture_fills_the_page_and_found_quotes(self):
        edge = self.Edge()
        client = self.client_for(edge)
        self.assertEqual(client.post("/api/stories/1/assets/25/open-in-edge").status_code, 204)
        self.assertEqual(edge.opened, ["https://openai.com/astra"])
        r = client.post("/api/stories/1/assets/25/capture")
        self.assertEqual(r.json(), {"filled": [25, 26], "not_found": [27]})
        self.assertEqual(self.store.filled[0], (25, "captured in the editor's Edge", 512))
        self.assertEqual(self.store.decisions, [("https://openai.com/astra", [25, 26], [27])])

    def test_a_page_still_checking_is_refused_not_worked_around(self):
        from ai_power_social_news_platform.asset_collector.edge_capture import StillChecking

        client = self.client_for(self.Edge(StillChecking("The page still shows the site's check.")))
        r = client.post("/api/stories/1/assets/25/capture")
        self.assertEqual(r.status_code, 409)
        self.assertIn("check", r.json()["detail"])
        self.assertEqual(self.store.filled, [])


class ShotRuleTests(unittest.TestCase):
    """With picked assets, every shot shows one and a video shot names its seconds."""

    def setUp(self):
        from ai_power_social_news_platform.text_summarizer.schemas import VisualAsset

        self.assets = {
            "A1": VisualAsset(id="A1", kind="video", picked=True, availability="available", duration_s=20.0,
                              segments=[{"start_s": 0, "end_s": 20, "shows": "Demo"}]),
            "A2": VisualAsset(id="A2", kind="image", picked=True, availability="available"),
        }

    def shot(self, refs, clip=None):
        from ai_power_social_news_platform.text_summarizer.schemas import EditShot

        return EditShot(voiceover="Hi.", visual="v", on_screen_text="", transition="cut", source_refs=refs, clip=clip)

    def test_rules(self):
        from ai_power_social_news_platform.text_summarizer.agent import check_shot_assets

        check_shot_assets(self.shot(["A2"]), self.assets)
        check_shot_assets(self.shot(["A1"], {"asset": "A1", "start_s": 3, "end_s": 6.5}), self.assets)
        for refs, clip in ((["P1"], None),                                       # no asset: a generated visual
                           (["A1"], None),                                       # video without its seconds
                           (["A1"], {"asset": "A1", "start_s": 18, "end_s": 25}),   # past the end
                           (["A2"], {"asset": "A2", "start_s": 0, "end_s": 2})):    # a clip on a photo
            with self.assertRaises(ValueError):
                check_shot_assets(self.shot(refs, clip), self.assets)
        check_shot_assets(self.shot(["P1"]), {})   # nothing picked (the CLI): free as before


class VideoReviewTests(unittest.TestCase):
    def test_segments_must_be_in_order_and_inside_the_video(self):
        from ai_power_social_news_platform.asset_collector.video_review import _Segment, check_segments
        from ai_power_social_news_platform.text_summarizer.llm_client import LLMError

        seg = lambda a, b: _Segment(start_s=a, end_s=b, shows="x")   # noqa: E731
        out = check_segments([seg(5, 9), seg(0, 5)], 9.4)
        self.assertEqual([(o["start_s"], o["end_s"]) for o in out], [(0, 5), (5, 9)])
        with self.assertRaises(LLMError):
            check_segments([seg(0, 5), seg(2, 8)], 9)      # overlapping
        with self.assertRaises(LLMError):
            check_segments([seg(0, 30)], 9)                # past the end


if __name__ == "__main__":
    unittest.main()
