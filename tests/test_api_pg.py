import unittest
from datetime import timedelta

from tests.pg_fixtures import FakeX, env, requires_pg, wipe


@requires_pg
class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        from fastapi.testclient import TestClient

        from ai_power_social_news_platform.api import create_app
        from ai_power_social_news_platform.db import Database
        from ai_power_social_news_platform.workers.collector import Collector

        wipe()
        e = env()
        self.orch = Database(e["DATABASE_URL_ORCHESTRATOR"])
        self.coll_db = Database(e["DATABASE_URL_COLLECTOR"])
        self.collector = Collector(self.coll_db, FakeX())
        self.client = TestClient(create_app(database_url=e["DATABASE_URL_API"], reviewer="Rui"))
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self.orch.close()
        self.coll_db.close()

    def work(self, interval=timedelta(hours=1)):
        from ai_power_social_news_platform.workers.orchestrator import tick

        tick(self.orch, trends_interval=interval)
        self.collector.run_once()
        tick(self.orch, trends_interval=interval)

    def test_today_to_pick_posts_over_http(self) -> None:
        c = self.client
        self.assertEqual(c.get("/api/health").json()["reviewer"], "Rui")
        for _ in range(3):
            self.work(timedelta(0))
        trends = c.get("/api/trends").json()
        self.assertEqual(trends[0]["trend_name"], "Seattle Center")
        self.assertEqual(c.get("/api/summary").json()["spikes_open"], 1)

        story_id = c.post(f"/api/trends/{trends[0]['id']}/open").json()["story_id"]
        self.assertEqual(c.get("/api/trends").json(), [])
        self.assertEqual(c.get("/api/trends/decided").json()[0]["kind"], "open_story")
        self.work()
        self.assertEqual(c.get(f"/api/stories/{story_id}").json()["status"], "awaiting_selection")
        posts = c.get(f"/api/stories/{story_id}/posts").json()
        self.assertEqual(len(posts), 2)

        r = c.post(f"/api/stories/{story_id}/submit-selection")
        self.assertEqual(r.status_code, 409)
        self.assertIn("no selected posts", r.json()["detail"])
        r = c.put(f"/api/stories/{story_id}/posts/9001", json={"selection": "selected", "reason": "venting"})
        self.assertEqual(r.status_code, 409)  # a skip reason on a pick
        r = c.put(f"/api/stories/{story_id}/posts/9001", json={"selection": "selected", "reason": "on_scene"})
        self.assertEqual(r.status_code, 204)
        self.assertEqual(c.put(f"/api/stories/{story_id}/posts/1234", json={"selection": "selected"}).status_code, 404)
        self.assertEqual(c.post(f"/api/stories/{story_id}/submit-selection", json={"note": "go"}).status_code, 204)
        board = c.get("/api/board").json()
        self.assertEqual(board[0]["status"], "verifying")

    def test_keyword_ignore_refresh_and_errors(self) -> None:
        c = self.client
        self.assertEqual(c.post("/api/stories", json={"keyword": "x"}).status_code, 422)
        story_id = c.post("/api/stories", json={"keyword": "Pike Place fire"}).json()["story_id"]
        self.assertEqual(c.post("/api/stories", json={"keyword": "pike place  FIRE"}).json()["story_id"], story_id)
        self.assertTrue(c.post("/api/trends/refresh").json()["queued"])
        self.assertFalse(c.post("/api/trends/refresh").json()["queued"])
        self.assertEqual(c.get("/api/stories/999").status_code, 404)
        self.assertEqual(c.post("/api/trends/999/ignore", json={"reason": "not_news"}).status_code, 404)
        self.assertEqual(c.post(f"/api/stories/{story_id}/abandon", json={"note": "dup"}).status_code, 409)
        self.assertIn("ignore", c.get("/api/reasons").json())
        self.assertIsNone(c.get("/api/summary").json()["trends_interval_minutes"])
        r = c.put("/api/settings/trends-interval", json={"minutes": 15})
        self.assertEqual(r.json(), {"trends_interval_minutes": 15})
        self.assertEqual(c.get("/api/summary").json()["trends_interval_minutes"], 15)
        self.assertEqual(c.put("/api/settings/trends-interval", json={"minutes": 20}).status_code, 422)
        self.assertFalse(c.get("/api/summary").json()["trends_paused"])
        self.assertEqual(c.put("/api/settings/trends-paused", json={"paused": True}).json(), {"trends_paused": True})
        self.assertTrue(c.get("/api/summary").json()["trends_paused"])
        self.assertEqual(c.put("/api/settings/trends-paused", json={}).status_code, 422)
        c.put("/api/settings/trends-interval", json={"minutes": 60})  # picking an interval resumes
        self.assertFalse(c.get("/api/summary").json()["trends_paused"])


if __name__ == "__main__":
    unittest.main()
