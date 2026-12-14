"""Offline tests for Trend Monitor / News Collector; no network, no real token."""

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from ai_power_social_news_platform.config import Settings, XSettings
from ai_power_social_news_platform.contracts import TrendSnapshot
from ai_power_social_news_platform.news_collector import (
    NewsCollector, NoSpikeDetected, SnapshotStore, SpikeConfig, SpikeDetector, XApiError, XClient,
    normalize_trend_name, rank_posts,
)
from ai_power_social_news_platform.text_summarizer.input_loader import prepare_news
from ai_power_social_news_platform import trend_monitor

T0 = datetime(2026, 12, 8, 8, tzinfo=timezone.utc)


def trends(*rows):
    """rows: (name, tweet_count or None); rank is list position."""
    return {"data": [{"trend_name": name, **({"tweet_count": count} if count is not None else {})}
                     for name, count in rows], "meta": {"location": {"woeid": 23424977}}}


def filler(n, start=0):
    return [(f"Filler {i}", 50_000) for i in range(start, start + n)]


def snapshots(*payloads, step_hours=1):
    return [TrendSnapshot(T0 + timedelta(hours=i * step_hours), p) for i, p in enumerate(payloads)]


def search_response():
    return {
        "data": [
            {"id": "101", "text": "Low engagement", "author_id": "1",
             "public_metrics": {"like_count": 1, "retweet_count": 0, "reply_count": 0, "quote_count": 0}},
            {"id": "102", "text": "Viral on-scene video", "author_id": "2",
             "attachments": {"media_keys": ["3_1"]},
             "public_metrics": {"like_count": 900, "retweet_count": 300, "reply_count": 40, "quote_count": 20}},
            {"id": "103", "text": "Medium", "author_id": "3",
             "public_metrics": {"like_count": 50, "retweet_count": 10, "reply_count": 5, "quote_count": 1}},
        ],
        "includes": {
            "users": [{"id": "1", "username": "a"}, {"id": "2", "username": "b"}, {"id": "3", "username": "c"}],
            "media": [{"media_key": "3_1", "type": "video", "url": "https://example.test/v.mp4"},
                      {"media_key": "9_9", "type": "photo", "url": "https://example.test/unused.jpg"}],
        },
        "meta": {"result_count": 3, "newest_id": "103"},
    }


class FakeXClient:
    def __init__(self, trend_payloads=(), search=None):
        self.trend_payloads = list(trend_payloads)
        self.search = search if search is not None else search_response()
        self.search_calls = []
        self.trend_calls = 0

    def get_trends(self, woeid, *, max_trends=50):
        self.trend_calls += 1
        return self.trend_payloads.pop(0)

    def search_recent(self, query, *, max_results=50):
        self.search_calls.append((query, max_results))
        return json.loads(json.dumps(self.search))


class SpikeDetectorTests(unittest.TestCase):
    def detect(self, *payloads, **config):
        return SpikeDetector(SpikeConfig(**config)).detect(snapshots(*payloads))

    def test_new_trend_rising_twice_is_detected(self):
        found = self.detect(
            trends(*filler(10)),
            trends(*filler(10), ("Seattle Center", 8_000)),
            trends(("Seattle Center", 40_000), *filler(10)),
        )
        self.assertEqual([c.trend_name for c in found], ["Seattle Center"])
        signals = found[0].signals
        self.assertTrue(signals["new_entry"])
        self.assertEqual(signals["rising_streak"], 2)
        self.assertEqual(signals["growth_ratio"], 5.0)
        self.assertEqual(found[0].query, '"Seattle Center" -is:retweet lang:en')
        self.assertEqual(found[0].first_seen, T0 + timedelta(hours=1))

    def test_steady_perennial_trend_is_ignored(self):
        self.assertEqual(self.detect(*(trends(("NFL", 900_000), *filler(5)) for _ in range(4))), [])

    def test_single_appearance_is_not_enough(self):
        self.assertEqual(self.detect(trends(*filler(5)), trends(*filler(5)), trends(("Blip", 99_000), *filler(5))), [])

    def test_slow_growth_without_rank_jump_is_ignored(self):
        self.assertEqual(self.detect(
            trends(("Slow", 1_000), *filler(5)), trends(("Slow", 1_100), *filler(5)), trends(("Slow", 1_200), *filler(5)),
        ), [])

    def test_rank_only_signal_when_counts_missing(self):
        def at(position):
            rows = [(f"Other {i}", None) for i in range(30)]
            rows.insert(position, ("#Quake", None))
            return trends(*rows)
        found = self.detect(at(29), at(17), at(4))
        self.assertEqual(found[0].trend_name, "#Quake")
        self.assertEqual(found[0].signals["rank_jump"], 25)
        self.assertIsNone(found[0].signals["growth_ratio"])
        self.assertEqual(found[0].query, "#Quake -is:retweet lang:en")

    def test_hashtag_and_case_variants_are_one_trend(self):
        self.assertEqual(normalize_trend_name("  #Earthquake "), normalize_trend_name("EARTHQUAKE"))
        found = self.detect(trends(*filler(3)), trends(("#Earthquake", 5_000)), trends(("earthquake", 20_000)))
        self.assertEqual(len(found), 1)

    def test_snapshots_outside_window_are_ignored(self):
        old = [TrendSnapshot(T0, trends(("Story", 100)))]
        recent = snapshots(trends(("Story", 1_000)), trends(("Story", 1_500)), trends(("Story", 2_500)))
        recent = [TrendSnapshot(s.observed_at + timedelta(hours=10), s.trends) for s in recent]
        found = SpikeDetector(SpikeConfig(window_hours=6)).detect(old + recent)
        self.assertEqual(found[0].signals["growth_ratio"], 2.5)
        self.assertFalse(found[0].signals["new_entry"])

    def test_candidates_are_ranked_and_capped(self):
        found = self.detect(
            trends(*filler(5)),
            trends(("A", 1_000), ("B", 1_000), ("C", 1_000), ("D", 1_000)),
            trends(("A", 2_000), ("B", 16_000), ("C", 4_000), ("D", 8_000)),
            max_candidates=2,
        )
        self.assertEqual([c.trend_name for c in found], ["B", "D"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = SnapshotStore(Path(self.directory.name) / "nested" / "trends.sqlite3")

    def tearDown(self):
        self.directory.cleanup()

    def test_snapshot_round_trip_keeps_raw_json(self):
        payload = trends(("Story", 10))
        payload["vendor_extension"] = {"keep": True}
        for snapshot in snapshots(payload, trends(("Story", 20))):
            self.store.save_snapshot(1, snapshot)
        history = self.store.history(1, since=T0 + timedelta(minutes=1))
        self.assertEqual([s.observed_at for s in history], [T0 + timedelta(hours=1)])
        self.assertEqual(self.store.history(1, since=T0)[0].trends, payload)
        self.assertEqual(self.store.history(2, since=T0), [])

    def test_triggers_and_post_budget(self):
        candidate = SpikeDetector().detect(snapshots(trends(*filler(2)), trends(("X", 1)), trends(("X", 5))))[0]
        self.assertIsNone(self.store.last_triggered(1, candidate.key))
        self.store.record_trigger(1, candidate, T0)
        self.assertEqual(self.store.last_triggered(1, candidate.key), T0)
        self.store.record_post_reads(30, "q", T0)
        self.store.record_post_reads(20, "q", T0 + timedelta(hours=2))
        self.assertEqual(self.store.post_reads_since(T0 + timedelta(hours=1)), 20)

    def test_naive_datetimes_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.history(1, since=datetime(2026, 1, 1))


class CollectorTests(unittest.TestCase):
    def test_rank_posts_orders_filters_includes_and_keeps_posts_unchanged(self):
        raw = search_response()
        result = rank_posts(raw, top_k=2, query="q", collected_at=T0)
        self.assertEqual([p["id"] for p in result["data"]], ["102", "103"])
        self.assertEqual(result["data"][0], raw["data"][1])
        self.assertEqual({u["id"] for u in result["includes"]["users"]}, {"2", "3"})
        self.assertEqual([m["media_key"] for m in result["includes"]["media"]], ["3_1"])
        self.assertEqual(result["meta"]["newest_id"], "103")
        self.assertIn("query: q", result["meta"]["source"])
        self.assertEqual(result["collection"]["returned"], 3)
        self.assertEqual(raw, search_response())  # input not mutated

    def test_collected_posts_feed_text_summarizer_input(self):
        posts = rank_posts(search_response(), top_k=3, query="q", collected_at=T0)
        prepared = prepare_news(posts, topic="Test", as_of="2026-12-08")
        self.assertEqual(prepared.news.posts[0].author, "b")
        self.assertEqual(prepared.news.posts[0].source_url, "https://x.com/i/status/102")
        self.assertEqual(prepared.news.visual_assets[0].source_refs, ["P1"])

    def test_collect_and_run(self):
        client = FakeXClient()
        collector = NewsCollector(client, max_results=40, top_k=2, clock=lambda: T0)
        history = snapshots(trends(*filler(3)), trends(("Story", 1_000)))
        posts = collector.run(trends(("Story", 9_000)), observed_at=T0 + timedelta(hours=2), history=history)
        self.assertEqual(client.search_calls, [("Story -is:retweet lang:en", 40)])
        self.assertEqual(len(posts["data"]), 2)

    def test_failures_are_explicit(self):
        with self.assertRaises(NoSpikeDetected):
            NewsCollector(FakeXClient()).run(trends(("Story", 1)), observed_at=T0)
        with self.assertRaisesRegex(RuntimeError, "no X client"):
            NewsCollector().collect("q")
        with self.assertRaisesRegex(LookupError, "no posts"):
            NewsCollector(FakeXClient(search={"meta": {"result_count": 0}})).collect("q")


class XClientTests(unittest.TestCase):
    def test_trends_request_and_secret_handling(self):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with patch("ai_power_social_news_platform.news_collector.x_client.urlopen",
                   return_value=Response(json.dumps(trends(("A", 1))).encode())) as opened:
            XClient(XSettings("offline-test-token")).get_trends(23424977)
        request = opened.call_args.args[0]
        self.assertIn("/2/trends/by/woeid/23424977?max_trends=50&trend.fields=trend_name%2Ctweet_count", request.full_url)
        self.assertEqual(request.get_header("Authorization"), "Bearer offline-test-token")
        self.assertNotIn("offline-test-token", repr(XSettings("offline-test-token")))

    def test_http_error_hides_body(self):
        error = HTTPError("https://api.x.com", 402, "Payment Required", {}, io.BytesIO(b"secret server detail"))
        with patch("ai_power_social_news_platform.news_collector.x_client.urlopen", side_effect=error):
            with self.assertRaises(XApiError) as caught:
                XClient(XSettings("t")).search_recent("q")
        self.assertEqual(caught.exception.status, 402)
        self.assertIn("insufficient credits", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))

    def test_argument_limits(self):
        client = XClient(XSettings("t"))
        with self.assertRaises(ValueError):
            client.search_recent("q", max_results=500)
        with self.assertRaises(ValueError):
            client.get_trends(1, max_trends=0)

    def test_shared_env_file_serves_both_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            # The old OPENAI_* keys are still accepted (ignored) so an existing .env keeps parsing.
            path.write_text("GEMINI_API_KEY=k\nGEMINI_MODEL=m\nOPENAI_API_KEY=old\nX_BEARER_TOKEN=x\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(Settings.from_env(path).model, "m")
                self.assertEqual(XSettings.from_env(path).bearer_token, "x")
            with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "X_BEARER_TOKEN"):
                XSettings.from_env()


class TrendMonitorTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.args = trend_monitor.build_parser().parse_args(
            ["--db", str(root / "trends.sqlite3"), "--output-dir", str(root / "out")])
        self.root = root

    def tearDown(self):
        self.directory.cleanup()

    def cycle(self, client, hour, **overrides):
        args = argparse.Namespace(**{**vars(self.args), **overrides})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = trend_monitor.run_cycle(args, clock=lambda: T0 + timedelta(hours=hour), client=client)
        self.assertEqual(code, 0)
        return out.getvalue()

    def test_alert_only_then_cooldown(self):
        client = FakeXClient([trends(*filler(3)), trends(("Story", 1_000)), trends(("Story", 9_000)),
                              trends(("Story", 30_000))])
        self.cycle(client, 0)
        self.cycle(client, 1)
        third = self.cycle(client, 2)
        self.assertIn("ALERT Story", third)
        self.assertEqual(client.search_calls, [])  # default: alert only, nothing spent on posts
        alerts = list((self.root / "out" / "trend_alerts").glob("*.json"))
        self.assertEqual(len(alerts), 1)
        self.assertEqual(json.loads(alerts[0].read_text(encoding="utf-8"))["trend_name"], "Story")
        self.assertIn("cooldown", self.cycle(client, 3))

    def test_collect_respects_budget(self):
        client = FakeXClient([trends(*filler(3)), trends(("Story", 1_000)), trends(("Story", 9_000))])
        self.cycle(client, 0, collect=True)
        self.cycle(client, 1, collect=True)
        output = self.cycle(client, 2, collect=True)
        self.assertIn("Collected 3 posts", output)
        posts = list((self.root / "out" / "collected").glob("*/posts.json"))
        self.assertEqual(len(posts), 1)
        skipped = self.cycle(client, 3, keyword="Story", daily_post_budget=40)
        self.assertIn("budget", skipped)
        self.assertEqual(len(client.search_calls), 1)

    def test_trends_file_needs_no_token(self):
        path = self.root / "saved.json"
        path.write_text(json.dumps(trends(("A", 1))), encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True):
            output = self.cycle(None, 0, trends_file=path)
        self.assertIn("Snapshot stored", output)


if __name__ == "__main__":
    unittest.main()
