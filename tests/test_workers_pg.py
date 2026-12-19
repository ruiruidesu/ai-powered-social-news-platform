import json
import unittest
from datetime import timedelta

from tests.pg_fixtures import FakeX, env, requires_pg, wipe

NOW = timedelta(0)
HOUR = timedelta(hours=1)


@requires_pg
class WorkerFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        from ai_power_social_news_platform.db import Database
        from ai_power_social_news_platform.db.reviewer import ReviewerStore
        from ai_power_social_news_platform.workers.collector import Collector

        wipe()
        e = env()
        self.orch = Database(e["DATABASE_URL_ORCHESTRATOR"])
        self.coll_db = Database(e["DATABASE_URL_COLLECTOR"])
        self.api = Database(e["DATABASE_URL_API"])
        self.x = FakeX()
        self.collector = Collector(self.coll_db, self.x, code_version="test")
        self.store = ReviewerStore(self.api, "Rui")

    def tearDown(self) -> None:
        for db in (self.orch, self.coll_db, self.api):
            db.close()

    def tick(self, interval=HOUR):
        from ai_power_social_news_platform.workers.orchestrator import tick

        return tick(self.orch, trends_interval=interval)

    def pull_trends(self, times=3):
        for _ in range(times):
            self.tick(NOW)
            self.collector.run_once()

    def test_trends_are_stored_verbatim_and_spike_detected(self) -> None:
        self.pull_trends()
        trends = self.store.trends()
        self.assertEqual([t["trend_name"] for t in trends], ["Seattle Center"])
        self.assertEqual(len(trends[0]["history"]), 2)
        with self.api.session() as s:
            raw = s.sql("SELECT raw::text AS raw FROM trend_snapshots ORDER BY id DESC LIMIT 1")[0]["raw"]
        self.assertEqual(raw, json.dumps(self.x.snapshots[2], indent=2))

    def test_interval_chosen_in_frontend_overrides_env_default(self) -> None:
        from ai_power_social_news_platform.db import Conflict

        self.assertEqual(self.tick(HOUR)["trends_queued"], 1)
        self.collector.run_once()
        self.assertEqual(self.tick(HOUR)["trends_queued"], 0)  # .env default: 1 h not yet passed
        self.assertEqual(self.store.set_trends_interval(15), 15)
        with self.orch.session() as s:  # pretend the last pull finished 16 min ago
            s.sql("UPDATE stage_runs SET finished_at = now() - interval '16 minutes' WHERE stage = 'trends'")
        self.assertEqual(self.tick(HOUR)["trends_queued"], 1)  # 15 min from the frontend wins
        with self.assertRaises(Conflict):
            self.store.set_trends_interval(5)
        with self.assertRaises(Conflict):  # the database refuses it too, not just Python
            with self.api.session() as s:
                s.all("Q46_set_trends_interval", minutes=5, by="Rui")
        self.assertEqual(self.store.summary()["trends_interval_minutes"], 15)

    def test_paused_in_frontend_stops_scheduled_pulls_until_resumed(self) -> None:
        self.assertFalse(self.store.summary()["trends_paused"])
        self.assertTrue(self.store.set_trends_paused(True))
        self.assertEqual(self.tick(HOUR)["trends_queued"], 0)  # never pulled, but paused: nothing queued
        self.assertTrue(self.store.request_trends_refresh())  # Refresh now still queues one pull
        self.collector.run_once()
        self.assertEqual(self.tick(HOUR)["trends_queued"], 0)
        self.assertFalse(self.store.set_trends_paused(False))
        with self.orch.session() as s:  # pretend the last pull finished long ago
            s.sql("UPDATE stage_runs SET finished_at = now() - interval '2 hours' WHERE stage = 'trends'")
        self.assertEqual(self.tick(HOUR)["trends_queued"], 1)
        self.collector.run_once()
        self.store.set_trends_paused(True)
        self.assertEqual(self.store.set_trends_interval(30), 30)  # choosing an interval resumes
        self.assertFalse(self.store.summary()["trends_paused"])
        with self.assertRaises(Exception):  # the orchestrator's login may read the switch, not flip it
            with self.orch.session() as s:
                s.all("Q100_set_trends_paused", paused=True, by="orchestrator")

    def test_cooldown_blocks_a_second_trigger(self) -> None:
        self.pull_trends(4)
        self.assertEqual(len(self.store.trends()), 1)

    def test_full_flow_from_spike_to_verifying(self) -> None:
        self.pull_trends()
        story_id = self.store.open_trend(self.store.trends()[0]["id"])
        self.assertEqual(self.tick()["jobs_queued"], 1)
        self.collector.run_once()
        self.assertEqual(self.x.queries, ['"Seattle Center" -is:retweet lang:en'])
        call = self.x.calls[0]
        self.assertEqual((call["sort_order"], call["graph"], call["max_results"]), ("recency", True, 100))
        self.assertIsNotNone(call["start_time"])  # window from before the topic first showed in Trends
        self.assertEqual(self.tick()["awaiting_selection"], 1)

        posts = self.store.posts(story_id)
        self.assertEqual([p["x_post_id"] for p in posts], ["9001", "9002"])
        self.assertEqual(posts[0]["username"], "SeattlePulse")
        self.assertTrue(posts[0]["has_media"])

        from ai_power_social_news_platform.db import Conflict

        with self.assertRaises(Conflict):
            self.store.submit_selection(story_id)  # nothing picked yet
        self.store.set_selection(story_id, "9001", "selected", "on_scene")
        self.store.set_selection(story_id, "9002", "rejected", "nothing_new")
        self.store.submit_selection(story_id, "check injuries")
        self.assertEqual(self.store.story(story_id)["status"], "verifying")
        with self.assertRaises(Conflict):
            self.store.set_selection(story_id, "9002", "selected", "other")  # locked after submit

        self.assertEqual(self.tick()["jobs_queued"], 2)  # verify job for Evidence Provider, assets job beside it
        board = {b["id"]: b for b in self.store.board()}
        self.assertEqual(board[story_id]["status"], "verifying")
        kinds = [d["kind"] for d in self.store.decided_trends()]
        self.assertEqual(kinds, ["open_story"])

    def test_protagonist_search_adds_posts_and_reranks(self) -> None:
        from tests.pg_fixtures import PROTAGONIST_POSTS

        from ai_power_social_news_platform.db import Conflict

        self.x.by_query["from:SeattlePD"] = PROTAGONIST_POSTS
        story_id = self.store.open_keyword("Seattle Center fire")
        self.tick()
        self.collector.run_once()
        self.tick()
        who = self.store.protagonists(story_id)
        self.assertEqual(who["reads"], 2)
        with self.assertRaises(Conflict):
            self.store.search_protagonist(story_id, "not a handle")
        self.assertTrue(self.store.search_protagonist(story_id, "SeattlePD"))
        self.assertFalse(self.store.search_protagonist(story_id, "SeattlePD"))  # one live search at a time
        self.collector.run_once()
        self.assertEqual(self.x.queries[-1], 'from:SeattlePD "Seattle Center fire" -is:retweet')
        posts = self.store.posts(story_id)
        self.assertEqual(posts[0]["x_post_id"], "9100")  # fresh, fast-rising official post ranks first
        self.assertEqual(posts[0]["source"], "protagonist")
        self.assertEqual(self.store.story(story_id)["status"], "awaiting_selection")  # an expand never moves the story
        with self.api.session() as s:
            run = s.sql("SELECT status, params, cost_usd FROM stage_runs WHERE stage = 'expand'")[0]
        self.assertEqual((run["status"], run["params"]), ("succeeded", {"from": "SeattlePD"}))
        self.assertGreater(float(run["cost_usd"]), 0)
        self.assertEqual(self.store.protagonists(story_id)["reads"], 3)

    def test_failing_collect_retries_then_story_fails(self) -> None:
        class Broken(FakeX):
            def search_recent_text(self, query, **kwargs):
                raise RuntimeError("X API 503")

        from ai_power_social_news_platform.workers.collector import Collector

        self.collector = Collector(self.coll_db, Broken(), code_version="test")
        story_id = self.store.open_keyword("Seattle Center fire")
        for _ in range(4):
            self.tick()
            self.collector.run_once()
            import psycopg  # skip the backoff wait
            from tests.pg_fixtures import ADMIN_URL

            with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
                conn.execute("UPDATE news.stage_runs SET run_after = now() WHERE status = 'queued'")
        self.assertEqual(self.tick()["failed"], 1)
        self.assertEqual(self.store.story(story_id)["status"], "failed")

    def test_budget_stops_collection(self) -> None:
        from ai_power_social_news_platform.workers.collector import Collector, CollectorConfig

        self.collector = Collector(self.coll_db, self.x, CollectorConfig(daily_budget_usd=0.1))
        self.store.open_keyword("Seattle Center fire")
        self.tick()
        self.collector.run_once()
        self.assertEqual(self.x.queries, [])
        with self.api.session() as s:
            err = s.sql("SELECT error FROM stage_runs WHERE status = 'failed'")[0]["error"]
        self.assertIn("BudgetExceeded", err)


if __name__ == "__main__":
    unittest.main()
