"""The Monitoring numbers against a real database (skipped without one)."""

import unittest

from tests.pg_fixtures import ADMIN_URL, env, requires_pg, wipe


@requires_pg
class MetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        from ai_power_social_news_platform.db import Database

        wipe()
        self.api = Database(env()["DATABASE_URL_API"])
        self.addCleanup(self.api.close)

    def sql(self, statement: str) -> None:
        import psycopg

        with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
            conn.execute("SET search_path = news, public")
            conn.execute(statement)

    def metrics(self, days=30):
        from ai_power_social_news_platform.db.metrics import metrics

        return metrics(self.api, days)

    def test_no_data_is_not_zero_percent(self) -> None:
        m = self.metrics()
        self.assertIsNone(m["jobs"]["success_rate"])
        self.assertIsNone(m["stories"]["success_rate"])
        self.assertIsNone(m["end_to_end"]["median_s"])
        self.assertIsNone(m["recording_since"])

    def test_stage_numbers(self) -> None:
        self.sql("INSERT INTO stories (topic_key, title, origin) VALUES ('a', 'A', 'manual')")
        self.sql("""INSERT INTO stage_runs (story_id, stage, attempt, status, started_at, finished_at, model, error, progress) VALUES
            (1, 'verify', 1, 'failed',    now() - interval '10 min', now() - interval '9 min', NULL, 'boom', NULL),
            (1, 'verify', 2, 'succeeded', now() - interval '5 min', now() - interval '3 min', 'g', NULL, NULL),
            (1, 'verify', 1, 'succeeded', now(), now(), NULL, NULL, NULL),              -- the story had moved on
            (1, 'write',  4, 'failed',    now() - interval '2 min', now() - interval '1 min', NULL, 'bad', NULL),
            (1, 'write',  5, 'dead',      NULL, now(), NULL, 'gave up', NULL),
            (1, 'render', 1, 'succeeded', now() - interval '60 min', now(), NULL, NULL, '{"phase": "done", "waited_s": 3000}'),
            (1, 'render', 1, 'succeeded', now() - interval '60 min', now(), NULL, NULL, '{"phase": "done"}'),
            (1, 'write',  1, 'succeeded', now() - interval '90 days', now() - interval '89 days', 'g', NULL, NULL)""")
        m = self.metrics()
        stage = {r["stage"]: r for r in m["stages"]}
        v = stage["verify"]
        self.assertEqual((v["attempts"], v["failed_attempts"], v["jobs"], v["jobs_retried"], v["timed"]), (3, 1, 2, 1, 1))
        self.assertAlmostEqual(v["median_s"], 120, delta=1)
        self.assertEqual(v["last_error"], "boom")
        w = stage["write"]
        self.assertEqual((w["attempts"], w["jobs"], w["jobs_succeeded"], w["jobs_retried"]), (1, 1, 0, 1))
        self.assertIsNone(w["median_s"])
        self.assertEqual(stage["render"]["timed"], 1)                  # the old render's wait is unknown
        self.assertAlmostEqual(stage["render"]["median_s"], 600, delta=1)
        self.assertEqual((m["jobs"]["finished"], m["jobs"]["succeeded"]), (5, 4))
        self.assertEqual(m["stages"][0]["stage"], "render")            # slowest first

    def test_queue_and_stories(self) -> None:
        self.sql("""INSERT INTO stories (topic_key, title, origin, status, closed_at) VALUES
            ('a', 'A', 'manual', 'published', now()), ('b', 'B', 'manual', 'failed', NULL),
            ('c', 'C', 'manual', 'abandoned', now()), ('d', 'D', 'manual', 'writing', NULL)""")
        self.sql("""INSERT INTO stage_runs (story_id, stage, status, run_after, started_at, locked_by, lease_expires_at) VALUES
            (2, 'write', 'queued', now() - interval '20 min', NULL, NULL, NULL),
            (4, 'write', 'queued', now() + interval '20 min', NULL, NULL, NULL),
            (4, 'assets', 'running', now(), now(), 'w', now() + interval '5 min')""")
        m = self.metrics()
        queue = {r["stage"]: r for r in m["queue"]}
        self.assertEqual((queue["write"]["ready"], queue["write"]["later"], queue["assets"]["running"]), (1, 1, 1))
        self.assertIsNotNone(queue["write"]["ready_since"])
        self.assertEqual(m["stories"], {"opened": 4, "published": 1, "failed": 1, "dropped": 1, "in_progress": 1,
                                        "success_rate": 0.5})

    def test_end_to_end_splits_the_wait(self) -> None:
        self.sql("""INSERT INTO stories (topic_key, title, origin, status, closed_at) VALUES
            ('a', 'A', 'manual', 'published', now())""")
        self.sql("DELETE FROM story_events")
        self.sql("""INSERT INTO story_events (story_id, from_status, to_status, actor, at)
            SELECT 1, f::story_status, t::story_status, 'x', now() - m * interval '1 min' FROM (VALUES
              (NULL, 'collecting', 100), ('collecting', 'awaiting_selection', 95), ('awaiting_selection', 'verifying', 65),
              ('verifying', 'failed', 60), ('failed', 'writing', 50), ('writing', 'rendering', 45),
              ('rendering', 'in_review', 25), ('in_review', 'approved', 5), ('approved', 'published', 0)) v(f, t, m)""")
        story = self.metrics()["end_to_end"]["stories"][0]
        minutes = {k: round(story[k] / 60) for k in ("total_s", "person_s", "video_s", "stopped_s", "system_s")}
        self.assertEqual(minutes, {"total_s": 100, "person_s": 50, "video_s": 20, "stopped_s": 10, "system_s": 20})

    def test_every_worker_login_can_record_and_the_page_adds_it_up(self) -> None:
        from ai_power_social_news_platform.db import Database
        from ai_power_social_news_platform.telemetry import external_call, recording

        self.sql("INSERT INTO stage_runs (stage) VALUES ('trends')")
        for login in ("DATABASE_URL_COLLECTOR", "DATABASE_URL_WRITER"):
            db = Database(env()[login])
            self.addCleanup(db.close)
            with recording(db, 1):
                with external_call("Gemini", "write") as call:
                    call.model, call.tokens = "g", {"input": 100, "output": 10, "thinking": None}
                with external_call("X API", "search") as call:
                    call.error = "HTTP 500"
        m = self.metrics()
        self.assertEqual([(t["tool"], t["calls"], t["failure_rate"]) for t in m["tools"]], [("X API", 2, 1.0), ("Gemini", 2, 0.0)])
        self.assertEqual(m["tokens"], [{"operation": "write", "model": "g", "calls": 2, "input_tokens": 200,
                                        "output_tokens": 20, "thinking_tokens": None}])

    def test_route(self) -> None:
        from fastapi.testclient import TestClient

        from ai_power_social_news_platform.api.app import create_app
        from ai_power_social_news_platform.db.reviewer import ReviewerStore

        with TestClient(create_app(ReviewerStore(self.api, "Rui"))) as client:
            self.assertEqual(client.get("/api/metrics?days=7").json()["days"], 7)
            self.assertEqual(client.get("/api/metrics?days=0").status_code, 422)


if __name__ == "__main__":
    unittest.main()
