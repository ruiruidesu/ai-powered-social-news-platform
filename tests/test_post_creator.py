"""Post Creator tests: publishing logic with a fake driver, then the real
browser driver against a local fake X site. No X account, nothing posted."""

import contextlib
import io
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

from ai_power_social_news_platform.contracts import HumanApproval, PublicationDraft, ShortVideo
from ai_power_social_news_platform.post_creator import (
    DriverError, LoginRequired, PostCreator, PublishUncertain, XWebPublisher,
)
from ai_power_social_news_platform.post_creator.publisher import PostRefused, reply_texts, x_weighted_length
from ai_power_social_news_platform.post_creator.x_browser import created_post

TEXT = "Breaking: Seattle police respond near a food festival. Here is what early videos show."


def draft(video=None, text=TEXT):
    return PublicationDraft(
        text, ShortVideo(video) if video else None,
        original_source_links=("https://example.test/original", "https://example.test/original"),
        supporting_evidence_links=("https://example.test/evidence-1", "https://example.test/evidence-2"),
    )


class FakeDriver:
    """Records calls; failures are scripted per call name."""

    def __init__(self):
        self.posts, self.calls, self.fail = [], [], {}
        self.confirm_none = set()  # indexes of submits whose confirmation is lost
        self.prepared = None

    def _maybe_fail(self, name):
        if self.fail.get(name, 0) > 0:
            self.fail[name] -= 1
            raise DriverError(f"scripted {name} failure")

    def ensure_logged_in(self):
        self.calls.append("login")

    def prepare_post(self, text, media):
        self.calls.append("prepare_post")
        self._maybe_fail("prepare_post")
        self.prepared = (text, media, None)

    def prepare_reply(self, url, text):
        self.calls.append("prepare_reply")
        self._maybe_fail("prepare_reply")
        self.prepared = (text, None, url)

    def submit(self):
        self.calls.append("submit")
        self.posts.append(self.prepared)
        self.last_index = len(self.posts) - 1

    def confirm_url(self, text, known_urls=()):
        if self.last_index in self.confirm_none:
            return None
        return f"https://x.com/demo/status/{500 + self.last_index}"


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.driver = FakeDriver()

        @contextmanager
        def factory():
            yield self.driver
        self.publisher = XWebPublisher(factory, self.root / "log")

    def tearDown(self):
        self.directory.cleanup()

    def record(self, d):
        return json.loads(self.publisher.record_path(d).read_text(encoding="utf-8"))

    def test_publishes_main_post_then_one_reply_per_source(self):
        result = self.publisher.publish(draft())
        self.assertEqual([p[0] for p in self.driver.posts], [
            TEXT, "Source: https://example.test/original",
            "Supporting evidence: https://example.test/evidence-1",
            "Supporting evidence: https://example.test/evidence-2"][:4])
        self.assertEqual(result.post_id, "500")
        self.assertEqual(result.source_reply_ids, ("501", "502", "503"))
        self.assertTrue(all(p[2] == "https://x.com/demo/status/500" for p in self.driver.posts[1:]))
        self.assertTrue(all(s["status"] == "done" for s in [self.record(draft())["main"], *self.record(draft())["replies"]]))

    def test_rerun_after_success_posts_nothing(self):
        first = self.publisher.publish(draft())
        self.driver.calls.clear()
        self.assertEqual(self.publisher.publish(draft()), first)
        self.assertNotIn("submit", self.driver.calls)

    def test_failures_before_click_are_retried_without_duplicates(self):
        self.driver.fail = {"prepare_post": 2, "prepare_reply": 1}
        self.publisher.publish(draft())
        self.assertEqual(len(self.driver.posts), 4)
        self.assertEqual(self.driver.calls.count("prepare_post"), 3)

    def test_persistent_failure_before_click_leaves_step_pending(self):
        self.driver.fail = {"prepare_post": 99}
        with self.assertRaises(DriverError):
            self.publisher.publish(draft())
        self.assertEqual(self.driver.posts, [])
        self.assertFalse(self.publisher.record_path(draft()).exists())

    def test_lost_confirmation_is_never_clicked_again_automatically(self):
        self.driver.confirm_none = {0}
        with self.assertRaisesRegex(PublishUncertain, "main post"):
            self.publisher.publish(draft())
        self.assertEqual(self.record(draft())["main"]["status"], "clicked")
        with self.assertRaises(PublishUncertain):
            self.publisher.publish(draft())
        self.assertEqual(len(self.driver.posts), 1)  # no second click

        self.publisher.resolve(draft(), "https://x.com/demo/status/777")
        result = self.publisher.publish(draft())
        self.assertEqual(result.post_id, "777")
        self.assertEqual(len(self.driver.posts), 4)  # 1 original + 3 replies, main not re-posted
        self.assertTrue(all(p[2] == "https://x.com/demo/status/777" for p in self.driver.posts[1:]))

    def test_resolve_not_posted_allows_one_new_attempt(self):
        self.driver.confirm_none = {0}
        with self.assertRaises(PublishUncertain):
            self.publisher.publish(draft())
        self.publisher.resolve(draft(), None)
        self.publisher.publish(draft())
        self.assertEqual([p[0] for p in self.driver.posts].count(TEXT), 2)

    def test_uncertain_reply_does_not_repost_main(self):
        self.driver.confirm_none = {2}
        with self.assertRaisesRegex(PublishUncertain, "reply 2"):
            self.publisher.publish(draft())
        self.publisher.resolve(draft(), "https://x.com/demo/status/888")
        result = self.publisher.publish(draft())
        self.assertEqual([p[0] for p in self.driver.posts].count(TEXT), 1)
        self.assertEqual(result.source_reply_ids[1], "888")

    def test_resolve_validation(self):
        with self.assertRaisesRegex(ValueError, "Nothing to resolve"):
            self.publisher.resolve(draft(), None)
        self.driver.confirm_none = {0}
        with self.assertRaises(PublishUncertain):
            self.publisher.publish(draft())
        with self.assertRaisesRegex(ValueError, "/status/"):
            self.publisher.resolve(draft(), "https://x.com/demo")

    def test_content_checks_happen_before_any_browser_work(self):
        with self.assertRaisesRegex(ValueError, "limit 280"):
            self.publisher.publish(draft(text="a" * 281))
        with self.assertRaisesRegex(ValueError, "Video file not found"):
            self.publisher.publish(draft(video=str(self.root / "missing.mp4")))
        self.assertEqual(self.driver.calls, [])

    def test_changed_video_after_start_is_refused(self):
        video = self.root / "clip.mp4"
        video.write_bytes(b"first")
        self.driver.confirm_none = {0}
        with self.assertRaises(PublishUncertain):
            self.publisher.publish(draft(str(video)))
        video.write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "video file changed"):
            self.publisher.publish(draft(str(video)))

    def test_rehearse_never_submits(self):
        held = []
        self.publisher.rehearse(draft(), hold=lambda: held.append(True))
        self.assertEqual(held, [True])
        self.assertNotIn("submit", self.driver.calls)
        self.assertFalse(self.publisher.record_path(draft()).exists())

    def test_post_creator_checks_approval_first(self):
        creator = PostCreator(self.publisher)
        with self.assertRaises(PermissionError):
            creator.run(draft(), HumanApproval(False, draft(), "tester"))
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(creator.run(draft(), HumanApproval(True, draft(), "tester")).post_id, "500")

    def test_text_helpers(self):
        self.assertEqual(x_weighted_length("hi https://example.test/a/very/long/path"), 3 + 23)
        self.assertEqual(x_weighted_length("新闻"), 4)
        self.assertEqual(len(reply_texts(draft(), max_replies=2)), 2)

    def test_reads_x_answer_to_create(self):
        user = {"result": {"core": {"screen_name": "someone"}}}
        made = {"data": {"create_tweet": {"tweet_results": {"result": {
            "rest_id": "2133003667754410173", "core": {"user_results": user}}}}}}
        self.assertEqual(created_post(made), ("2133003667754410173", "someone", None))
        wrapped = {"data": {"notetweet_create": {"tweet_results": {"result": {
            "__typename": "TweetWithVisibilityResults", "tweet": {"rest_id": "42"}}}}}}
        self.assertEqual(created_post(wrapped), ("42", None, None))
        refused = {"errors": [{"message": "Status is a duplicate.", "code": 187}]}
        self.assertEqual(created_post(refused), (None, None, "Status is a duplicate."))
        self.assertEqual(created_post({"data": {}}), (None, None, None))
        self.assertEqual(created_post("not json"), (None, None, None))


def browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@unittest.skipUnless(browser_available(), "Playwright with Chromium is not installed")
class BrowserFlowTests(unittest.TestCase):
    """Real browser, fake site: exercises selectors, upload wait, toast and fallbacks."""

    def setUp(self):
        from fake_x_site import FakeXSite
        from ai_power_social_news_platform.post_creator.x_browser import PlaywrightXDriver

        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.site = FakeXSite().__enter__()
        self.pauses = []
        self.make_driver = lambda: PlaywrightXDriver(
            self.root / "profile", base_url=self.site.url, channel=None, headless=True,
            pause=self.pauses.append, action_timeout_s=3, upload_timeout_s=10, confirm_timeout_s=3)
        self.publisher = XWebPublisher(self.make_driver, self.root / "log")
        self.video = self.root / "clip.mp4"
        self.video.write_bytes(b"\x00" * 2048)

    def tearDown(self):
        self.site.__exit__()
        self.directory.cleanup()

    def test_full_publish_with_video_upload(self):
        result = self.publisher.publish(draft(str(self.video)))
        posts = self.site.state.posts
        self.assertEqual(len(posts), 4)
        self.assertEqual((posts[0]["text"], posts[0]["media"], posts[0]["reply_to"]), (TEXT, "clip.mp4", None))
        self.assertTrue(all(p["reply_to"] == posts[0]["id"] for p in posts[1:]))
        self.assertEqual(posts[1]["text"], "Source: https://example.test/original")
        self.assertEqual(result.post_id, posts[0]["id"])
        self.assertEqual(result.source_reply_ids, tuple(p["id"] for p in posts[1:]))

    def test_broken_page_is_retried_before_posting(self):
        self.site.state.broken_compose_loads = 2
        self.publisher.publish(draft())
        self.assertEqual([p["text"] for p in self.site.state.posts].count(TEXT), 1)

    def test_post_ids_come_from_x_answer_even_without_toast_or_profile(self):
        self.site.state.lost_confirmation = True   # no toast, nothing on the profile; X's answer still says
        result = self.publisher.publish(draft())
        posts = self.site.state.posts
        self.assertEqual(len(posts), 4)
        self.assertEqual(result.post_id, posts[0]["id"])
        self.assertEqual(result.source_reply_ids, tuple(p["id"] for p in posts[1:]))
        self.assertIn("/demo_user/status/", result.post_url)

    def test_refused_post_is_reported_and_can_be_tried_again(self):
        self.site.state.refuse = "Status is a duplicate."
        with self.assertRaises(PostRefused) as refused:
            self.publisher.publish(draft())
        self.assertIn("duplicate", str(refused.exception))
        self.assertEqual(self.site.state.posts, [])
        self.site.state.refuse = None              # X said it created nothing, so trying again is safe
        self.publisher.publish(draft())
        self.assertEqual([p["text"] for p in self.site.state.posts].count(TEXT), 1)

    def test_profile_fallback_when_toast_missing(self):
        self.site.state.create_response = False   # X's answer not seen: the page is the fallback
        self.site.state.hide_toast = True
        result = self.publisher.publish(draft(text="Main post found on the profile https://example.test/x"))
        posts = self.site.state.posts
        self.assertEqual(len(posts), 4)
        self.assertEqual(result.post_id, posts[0]["id"])
        self.assertEqual(result.source_reply_ids, tuple(p["id"] for p in posts[1:]))  # each reply matched correctly

    def test_fallback_tells_apart_links_that_look_the_same(self):
        self.site.state.create_response = False
        self.site.state.hide_toast = True
        same_start = PublicationDraft(TEXT, None, original_source_links=(
            "https://news.example.test/2026/12/08/story-part-one",
            "https://news.example.test/2026/12/08/story-part-two"))
        result = self.publisher.publish(same_start)
        replies = self.site.state.posts[1:]
        self.assertEqual(len(set(result.source_reply_ids)), 2)
        self.assertEqual(result.source_reply_ids, tuple(p["id"] for p in replies))

    def test_lost_confirmation_posts_exactly_once(self):
        self.site.state.create_response = False
        self.site.state.lost_confirmation = True
        with self.assertRaises(PublishUncertain):
            self.publisher.publish(draft())
        with self.assertRaises(PublishUncertain):
            self.publisher.publish(draft())
        self.assertEqual(len(self.site.state.posts), 1)

    def test_signed_out_profile_is_reported(self):
        self.site.state.logged_in = False
        with self.assertRaises(LoginRequired):
            self.publisher.publish(draft())
        self.assertEqual(self.site.state.posts, [])

    def test_verification_pauses_for_the_person(self):
        self.site.state.challenge_once = True
        self.publisher.publish(draft())
        self.assertEqual(len(self.pauses), 1)
        self.assertEqual(len(self.site.state.posts), 4)

    def test_cli_dry_run_and_publish(self):
        from ai_power_social_news_platform.post_creator.__main__ import main

        path = self.root / "draft.json"
        path.write_text(json.dumps({
            "social_post_text": TEXT, "video_path": "clip.mp4",
            "original_source_links": ["https://example.test/original"], "supporting_evidence_links": [],
        }), encoding="utf-8")
        common = ["--draft", str(path), "--launch", "--browser-channel", "bundled", "--headless", "--base-url", self.site.url,
                  "--profile-dir", str(self.root / "profile"), "--record-dir", str(self.root / "cli-log")]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(common + ["--dry-run"], ask=lambda message: ""), 0)
        self.assertIn("Nothing was posted", out.getvalue())
        self.assertEqual(self.site.state.posts, [])

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(common, ask=lambda message: "no"), 1)
        self.assertEqual(self.site.state.posts, [])

        answers = iter(["PUBLISH", "Rui"])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(common, ask=lambda message: next(answers)), 0)
        self.assertIn("Published:", out.getvalue())
        self.assertEqual([p["media"] for p in self.site.state.posts], ["clip.mp4", None])


@unittest.skipUnless(browser_available(), "Playwright with Chromium is not installed")
class ConnectModeTests(unittest.TestCase):
    """Default mode: attach to a browser the person opened (here: Chromium started separately)."""

    def setUp(self):
        import socket
        import subprocess
        import time
        import urllib.request
        from playwright.sync_api import sync_playwright
        from fake_x_site import FakeXSite

        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.site = FakeXSite().__enter__()
        with sync_playwright() as p:
            executable = p.chromium.executable_path
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.browser = subprocess.Popen(
            [executable, "--headless=new", "--no-sandbox", f"--remote-debugging-port={self.port}",
             f"--user-data-dir={self.root / 'person-profile'}", f"{self.site.url}/home"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=1)
                break
            except Exception:
                time.sleep(0.1)

    def tearDown(self):
        self.browser.kill()
        self.browser.wait()
        self.site.__exit__()
        self.directory.cleanup()

    def tabs(self):
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list") as response:
            return [t for t in json.load(response) if t["type"] == "page"]

    def test_publishes_in_a_new_tab_and_leaves_the_window_open(self):
        from ai_power_social_news_platform.post_creator.x_browser import PlaywrightXDriver

        before = len(self.tabs())
        publisher = XWebPublisher(lambda: PlaywrightXDriver(
            self.root / "unused", base_url=self.site.url, cdp_url=f"http://127.0.0.1:{self.port}",
            action_timeout_s=3, confirm_timeout_s=3), self.root / "log")
        result = publisher.publish(draft())
        self.assertEqual(len(self.site.state.posts), 4)
        self.assertEqual(result.post_id, self.site.state.posts[0]["id"])
        self.assertIsNone(self.browser.poll())          # the person's browser is still running
        self.assertEqual(len(self.tabs()), before)      # only our own tab was closed

    def test_cli_default_connects_and_reports_missing_window(self):
        from ai_power_social_news_platform.post_creator.__main__ import main

        path = self.root / "draft.json"
        path.write_text(json.dumps({"social_post_text": TEXT, "video_path": None,
                                    "original_source_links": ["https://example.test/a"]}), encoding="utf-8")
        common = ["--draft", str(path), "--base-url", self.site.url, "--record-dir", str(self.root / "log")]
        answers = iter(["PUBLISH", "Rui"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(common + ["--port", str(self.port)], ask=lambda m: next(answers)), 0)
        self.assertEqual(len(self.site.state.posts), 2)

        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(main(common + ["--port", "1", "--dry-run"], ask=lambda m: ""), 1)
        self.assertIn("open_x_browser.bat", err.getvalue())


class PostCreatorApprovalTests(unittest.TestCase):
    def test_unapproved_draft_is_refused(self):
        draft = PublicationDraft("Synthetic text", ShortVideo("mock-only.mp4"), ())
        with self.assertRaises(PermissionError):
            PostCreator().run(draft, HumanApproval(False, draft, "simulated-test-reviewer"))

    def test_without_a_publisher_nothing_is_faked(self):
        draft = PublicationDraft("Synthetic text", ShortVideo("mock-only.mp4"), ())
        with self.assertRaisesRegex(RuntimeError, "Post Creator: no publisher"):
            PostCreator().run(draft, HumanApproval(True, draft, "simulated-test-reviewer"))


if __name__ == "__main__":
    unittest.main()
