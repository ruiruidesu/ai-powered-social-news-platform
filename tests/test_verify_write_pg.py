"""Verify and write in the Desk, against a real database (skipped without one).

The verifier and the model are fakes; the database rules, roles and queries are real.
"""

import unittest
from datetime import datetime, timezone

from tests.pg_fixtures import FakeX, env, requires_pg, wipe

NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)


class FakeVerifier:
    def __init__(self, claims=None, error=None):
        self.claims, self.error, self.calls = claims, error, 0

    def check(self, topic, as_of, posts):
        from ai_power_social_news_platform.evidence_provider.gemini_verifier import VerifyOutput, VerifyReply

        self.calls += 1
        if self.error:
            raise self.error
        claims = self.claims or [
            {"text": "Police are responding near Seattle Center.", "kind": "factual", "source_posts": ["P1"],
             "verdict": "supported", "rationale": "The city says so.",
             "evidence": [{"url": "https://www.seattle.gov/news/1", "publisher": "City of Seattle",
                           "published_date": "2026-12-10", "stance": "supports", "quote": "Police are on scene."}]},
            {"text": "SeattlePulse posted that police responded.", "kind": "attributed", "source_posts": ["P1"],
             "verdict": "supported", "rationale": "The post says it.", "evidence": []},
        ]
        return VerifyReply(VerifyOutput.model_validate({"claims": claims}), "fake-model", "r", ["seattle police"], [])


class FakeGatherer:
    created_by = "writer"

    def __init__(self):
        self.calls, self.fail_video = [], True

    def gather(self, story_id, posts, media, checked, have):
        from ai_power_social_news_platform.asset_collector import AssetRecord

        self.calls.append(set(have))
        out = []
        if "x_card:9001" not in have:
            out.append(AssetRecord("x_post_card", "x_card:9001", "@SeattlePulse on X", "Screenshot of the post",
                                   x_post_id="9001", path="story-1/card.png", mime="image/png", bytes=10, sha256="e" * 64))
        if "x_media:13_1" not in have:
            video = AssetRecord("x_video", "x_media:13_1", "@SeattlePulse on X", "Video 12s from the post", x_post_id="9001",
                                path="story-1/v.mp4", mime="video/mp4", bytes=99, sha256="f" * 64, duration_ms=12000)
            out.append(video.failed("download answered HTTP 403") if self.fail_video else video)
        return out


def fetch(url):
    from ai_power_social_news_platform.evidence_provider.gemini_verifier import FetchedPage

    return FetchedPage(final_url=url, sha256="d" * 64, retrieved_at=NOW)


@requires_pg
class VerifyWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        from ai_power_social_news_platform.db import Database
        from ai_power_social_news_platform.db.reviewer import ReviewerStore
        from ai_power_social_news_platform.workers.collector import Collector

        wipe()
        e = env()
        self.orch = Database(e["DATABASE_URL_ORCHESTRATOR"])
        self.coll_db = Database(e["DATABASE_URL_COLLECTOR"])
        self.api = Database(e["DATABASE_URL_API"])
        self.writer_db = Database(e["DATABASE_URL_WRITER"])
        self.collector = Collector(self.coll_db, FakeX(), code_version="test")
        self.store = ReviewerStore(self.api, "Rui")

    def tearDown(self) -> None:
        for db in (self.orch, self.coll_db, self.api, self.writer_db):
            db.close()

    def writer(self, verifier=None, assets=None):
        from ai_power_social_news_platform.text_summarizer import TextSummarizerAgent
        from ai_power_social_news_platform.workers.writer import Writer
        from test_text_summarizer import FakeLLM

        self.llm = FakeLLM()
        return Writer(self.writer_db, verifier or FakeVerifier(), TextSummarizerAgent(self.llm), fetch=fetch,
                      assets=assets, code_version="test")

    def tick(self):
        from datetime import timedelta
        from ai_power_social_news_platform.workers.orchestrator import tick

        return tick(self.orch, trends_interval=timedelta(hours=1))

    def picked_story(self, submit=True) -> int:
        story_id = self.store.open_keyword("Seattle Center")
        self.tick()
        self.collector.run_once()
        self.tick()
        self.store.set_selection(story_id, "9001", "selected", "on_scene")
        if submit:
            self.store.submit_selection(story_id)
        return story_id

    def status(self, story_id):
        return self.store.story(story_id)["status"]

    def test_verified_story_is_written_and_waits_for_review(self) -> None:
        story_id = self.picked_story()
        writer = self.writer()
        self.tick()
        writer.run_once()
        self.assertEqual(self.status(story_id), "verified")
        v = self.store.verification(story_id)
        self.assertEqual(v["counts"], {"supported": 2, "refuted": 0, "not_enough_info": 0})
        checks = sorted(e["source_check"] for c in v["claims"] for e in c["evidence"])
        self.assertEqual(checks, ["fetched", "x_post"])

        self.assertEqual(self.tick()["writing"], 1)       # passes: continues on its own
        self.tick()                                       # queue the write job
        writer.run_once()
        self.assertEqual(self.status(story_id), "written")
        self.assertEqual(self.tick()["in_review"], 1)
        d = self.store.drafts(story_id)
        self.assertEqual(sorted(d["artifacts"]), ["edit_script", "social_post", "voiceover_script"])
        self.assertFalse(d["verification_skipped"])
        facts = d["artifacts"]["voiceover_script"]["input"]["facts"]
        self.assertEqual([f["source_urls"] for f in facts], [["https://www.seattle.gov/news/1"]])
        with self.api.session() as s:  # Rule A: the voiceover is linked to the supported claim it cites
            linked = s.sql("SELECT count(*) AS n FROM artifact_claims")[0]["n"]
        self.assertGreaterEqual(linked, 1)

    def test_refuted_claim_stops_for_the_person(self) -> None:
        refuted = [{"text": "The fire destroyed the Space Needle.", "kind": "factual", "source_posts": ["P1"],
                    "verdict": "refuted", "rationale": "The city says it is open.",
                    "evidence": [{"url": "https://www.seattle.gov/news/2", "publisher": "City of Seattle",
                                  "published_date": "", "stance": "refutes", "quote": "The Space Needle is open."}]}]
        story_id = self.picked_story()
        writer = self.writer(FakeVerifier(refuted))
        self.tick()
        writer.run_once()
        self.assertEqual(self.tick()["writing"], 0)
        self.assertEqual(self.status(story_id), "verified")
        self.assertFalse(self.store.verification(story_id)["passes"])
        self.store.continue_writing(story_id)
        self.tick()
        writer.run_once()
        notes = self.store.drafts(story_id)["artifacts"]["voiceover_script"]["input"]["source_notes"]
        self.assertTrue(any(n.startswith("Contradicted online claim") for n in notes))

    def test_skip_while_verify_is_queued(self) -> None:
        story_id = self.picked_story()
        self.tick()                                   # verify job queued
        self.store.skip_verification(story_id, "breaking, write now")
        verifier = FakeVerifier()
        writer = self.writer(verifier)
        self.tick()                                   # write job queued
        writer.run_once()
        self.assertEqual(verifier.calls, 0)           # the queued verify job ended without calling Gemini
        self.assertEqual(self.status(story_id), "written")
        self.assertTrue(self.store.drafts(story_id)["verification_skipped"])
        self.assertEqual(self.tick()["failed"], 0)

    def test_skip_before_submitting(self) -> None:
        story_id = self.picked_story(submit=False)
        self.store.skip_verification(story_id)
        self.assertEqual(self.status(story_id), "writing")
        with self.api.session() as s:
            kinds = [r["kind"] for r in s.sql("SELECT kind FROM editorial_decisions ORDER BY id")]
        self.assertEqual(kinds[-1], "skip_verification")

    def test_dead_verify_fails_story_and_retry_queues_again(self) -> None:
        from ai_power_social_news_platform.text_summarizer.llm_client import LLMError

        story_id = self.picked_story()
        writer = self.writer(FakeVerifier(error=LLMError("Gemini request failed (ClientError, status=429)")))
        for _ in range(4):
            self.tick()
            with self.orch.session() as s:   # skip the backoff wait
                s.sql("UPDATE stage_runs SET run_after = now() WHERE status = 'queued'")
            writer.run_once()
        self.assertEqual(self.tick()["failed"], 1)
        self.assertEqual(self.status(story_id), "failed")
        self.assertIn("429", self.store.verification(story_id)["run"]["last_error"])
        self.store.retry_verification(story_id)
        self.assertEqual(self.tick()["jobs_queued"], 1)   # the old dead run does not block a new one
        self.assertEqual(self.tick()["failed"], 0)        # nor fail the story again

    def test_assets_reach_the_writer_and_failed_ones_are_retried(self) -> None:
        import json

        story_id = self.picked_story(submit=False)
        self.store.skip_verification(story_id)
        gatherer = FakeGatherer()
        writer = self.writer(assets=gatherer)
        self.tick()
        writer.run_once()
        assets = self.store.assets(story_id)
        self.assertEqual([(a["kind"], a["status"]) for a in assets], [("x_post_card", "ok"), ("x_video", "failed")])
        self.assertEqual(assets[0]["file_url"], f"/api/assets/{assets[0]['id']}/file")
        sent = json.loads(self.llm.contexts[-1].messages[-1]["content"])
        self.assertEqual([v["id"] for v in sent["visual_assets"]], [f"A{assets[0]['id']}"])   # failed ones are not offered

        gatherer.fail_video = False   # a rewrite tries the failed one again, keeps the good one
        self.tick()
        self.store.request_changes(story_id, "open on the video")
        self.assertEqual(self.tick()["writing"], 1)
        self.tick()
        writer.run_once()
        self.assertEqual(gatherer.calls[-1], {"x_card:9001"})
        assets = self.store.assets(story_id)
        self.assertEqual([(a["kind"], a["status"]) for a in assets], [("x_post_card", "ok"), ("x_video", "ok")])
        sent = json.loads(self.llm.contexts[-1].messages[-1]["content"])
        self.assertIn("The editor asked for this rewrite: open on the video", sent["source_notes"])
        self.assertEqual(len(sent["visual_assets"]), 2)
        self.assertEqual(self.status(story_id), "written")
        self.assertTrue(self.store.drafts(story_id)["verification_skipped"])   # still from the posts only

    def test_upload_is_recorded_once(self) -> None:
        story_id = self.picked_story(submit=False)
        first = self.store.add_upload(story_id, filename="shot.png", mime="image/png", path="story-1/x.png",
                                      sha256="a" * 64, size=5)
        again = self.store.add_upload(story_id, filename="copy.png", mime="image/png", path="story-1/x.png",
                                      sha256="a" * 64, size=5)
        self.assertIsNotNone(first)
        self.assertIsNone(again)
        [a] = self.store.assets(story_id)
        self.assertEqual((a["kind"], a["created_by"], a["description"]), ("upload", "Rui", "Uploaded file “shot.png”"))

    def test_only_drafts_in_review_can_be_sent_back(self) -> None:
        from ai_power_social_news_platform.db import Conflict

        story_id = self.picked_story()
        with self.assertRaises(Conflict):
            self.store.request_changes(story_id, "too early")

    def test_writer_role_cannot_pick_posts(self) -> None:
        from ai_power_social_news_platform.db import Conflict

        story_id = self.picked_story()
        with self.assertRaises(Conflict):
            with self.writer_db.session() as s:
                s.sql("UPDATE story_posts SET selection = 'rejected' WHERE story_id = %(id)s", id=story_id)


if __name__ == "__main__":
    unittest.main()
