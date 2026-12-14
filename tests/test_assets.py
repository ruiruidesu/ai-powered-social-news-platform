"""Offline tests for the Asset Collector and the asset endpoints. No browser, no network."""

import hashlib
import tempfile
import unittest
from pathlib import Path

import httpx

from ai_power_social_news_platform.asset_collector import AssetGatherer, FileStore, visual_assets
from ai_power_social_news_platform.asset_collector.gather import (
    PageShots, PostCard, best_mp4, embed_variants, photo_url, quote_card_html, quote_snippets, summary,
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
        self.blocked, self.cards, self.pages, self.quote_cards = blocked, [], [], []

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

    def quote_card(self, card_html):
        self.quote_cards.append(card_html)
        return PNG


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

    def test_collects_post_media_screenshots_and_quote_cards(self):
        renderer = FakeRenderer()
        records = {r.source_key: r for r in self.gather(renderer)}
        self.assertEqual(sorted(records), ["page:7", "page_quote:7:" + hashlib.sha256(b"We're increasing usage by 3x.").hexdigest()[:12],
                                           "quote_card:7:" + hashlib.sha256(b"We're increasing usage by 3x.").hexdigest()[:12],
                                           "x_card:111", "x_media:13_900", "x_media:3_901"])
        self.assertTrue(all(r.status == "ok" for r in records.values()))
        video = records["x_media:13_900"]
        self.assertEqual((video.kind, video.mime, video.duration_ms, video.attribution), ("x_video", "video/mp4", 74466, "@OpenAI on X"))
        self.assertEqual(video.bytes, 3000)   # the highest-bitrate mp4, not the playlist
        self.assertTrue((Path(self.tmp.name) / video.path).is_file())
        self.assertEqual(records["x_card:111"].width, 512)
        # the page is visited at its real address, not the search redirect; the post evidence is skipped
        self.assertEqual(renderer.pages, [("https://openai.com/astra", ["We're increasing usage by 3x."])])
        self.assertIn("not a screenshot", records[next(k for k in records if k.startswith("quote_card"))].description)

    def test_bot_check_is_recorded_not_evaded_and_quote_card_still_made(self):
        records = {r.source_key.split(":")[0]: r for r in self.gather(FakeRenderer(blocked=True))}
        self.assertEqual((records["page"].status, records["page_quote"].status), ("failed", "failed"))
        self.assertIn("bot check", records["page"].error)
        self.assertEqual(records["quote_card"].status, "ok")

    def test_already_collected_is_not_fetched_again(self):
        renderer = FakeRenderer()
        first = self.gather(renderer)
        again = self.gather(renderer, have={r.source_key for r in first})
        self.assertEqual(again, [])
        self.assertEqual(renderer.cards, ["111"])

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

    def test_quote_card_escapes_text(self):
        html = quote_card_html("<script>x</script>", "A&B", "example.org", "")
        self.assertNotIn("<script>x", html)
        self.assertIn("&lt;script&gt;", html)

    def test_visual_assets_for_the_writer(self):
        rows = [{"id": 12, "status": "ok", "mime": "video/mp4", "path": "story-1/a.mp4", "description": "Video from @OpenAI",
                 "source_url": "https://x.com/OpenAI/status/1", "duration_ms": 74466, "width": 1920, "height": 1080},
                {"id": 13, "status": "failed", "mime": None, "path": None, "description": "x", "source_url": None},
                {"id": 14, "status": "ok", "mime": "image/png", "path": "story-1/b.png", "description": "Uploaded file",
                 "source_url": None}]
        out = visual_assets(rows)
        self.assertEqual([a["id"] for a in out], ["A12", "A14"])
        self.assertEqual(out[0]["kind"], "video")
        self.assertIn("74 s long", out[0]["description"])
        self.assertIsNone(out[1]["url"])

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


if __name__ == "__main__":
    unittest.main()
