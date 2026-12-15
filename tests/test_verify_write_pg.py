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
        ideas = [{"url": "https://www.seattle.gov/press/live", "kind": "page", "what": "The city's live updates page",
                  "why": "Show the latest update.", "publisher": "City of Seattle"}]
        return VerifyReply(VerifyOutput.model_validate({"claims": claims, "assets": ideas}), "fake-model", "r",
                           ["seattle police"], [])


class FakeGatherer:
    created_by = "writer"
    store = type("Store", (), {"root": __import__("pathlib").Path("unused")})()   # the fake video reviewer reads no file

    def __init__(self):
        self.calls, self.fail_video, self.targets, self.checked = [], True, [], []

    def gather(self, story_id, posts, media, checked, have, targets=(), on_record=None):
        from ai_power_social_news_platform.asset_collector import AssetRecord

        self.calls.append(set(have))
        self.targets.append([t["url"] for t in targets])
        self.checked.append(len(checked))
        out = []
        if "x_card:9001" not in have:
            out.append(AssetRecord("x_post_card", "x_card:9001", "@SeattlePulse on X", "Screenshot of the post",
                                   x_post_id="9001", path="story-1/card.png", mime="image/png", bytes=10, sha256="e" * 64))
        if "x_media:13_1" not in have:
            video = AssetRecord("x_video", "x_media:13_1", "@SeattlePulse on X", "Video 12s from the post", x_post_id="9001",
                                path="story-1/v.mp4", mime="video/mp4", bytes=99, sha256="f" * 64, duration_ms=12000)
            out.append(video.failed("download answered HTTP 403") if self.fail_video else video)
        return out


class FakeVideoReviewer:
    def __init__(self):
        self.calls = []

    def review(self, path, mime, duration_s, context):
        from ai_power_social_news_platform.asset_collector.video_review import VideoReview

        self.calls.append((path.name, mime, duration_s))
        return VideoReview("Officers walk past the fountain.",
                           [{"start_s": 0.0, "end_s": 6.0, "shows": "Officers at the fountain", "speech": None},
                            {"start_s": 6.0, "end_s": 12.0, "shows": "Police tape", "speech": None}],
                           "fake-video-model", {"prompt": 1200, "output": 80, "thinking": None})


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

    def writer(self, verifier=None, assets=None, videos=None):
        from ai_power_social_news_platform.text_summarizer import TextSummarizerAgent
        from ai_power_social_news_platform.workers.writer import Writer
        from test_text_summarizer import FakeLLM

        self.llm = FakeLLM()
        return Writer(self.writer_db, verifier or FakeVerifier(), TextSummarizerAgent(self.llm), fetch=fetch,
                      assets=assets, videos=videos, code_version="test")

    def pick(self, story_id) -> int:
        """The editor's own screenshot, picked for the video (writing needs at least one picked asset)."""
        asset_id = self.store.add_upload(story_id, filename="shot.png", mime="image/png", path="story-1/p.png",
                                         sha256="9" * 64, size=5)
        self.store.select_asset(story_id, asset_id, True)
        return asset_id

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

    def test_verified_story_waits_for_the_picks_then_is_written(self) -> None:
        from ai_power_social_news_platform.db import Conflict

        story_id = self.picked_story()
        writer = self.writer()
        self.tick()
        writer.run_once()
        self.assertEqual(self.status(story_id), "verified")
        v = self.store.verification(story_id)
        self.assertEqual(v["counts"], {"supported": 2, "refuted": 0, "not_enough_info": 0})
        checks = sorted(e["source_check"] for c in v["claims"] for e in c["evidence"])
        self.assertEqual(checks, ["fetched", "x_post"])

        self.assertEqual(self.tick()["writing"], 0)       # waits for the editor to pick the assets
        self.assertEqual(self.status(story_id), "verified")
        with self.assertRaises(Conflict):
            self.store.continue_writing(story_id)         # nothing picked yet
        self.pick(story_id)
        self.store.continue_writing(story_id)
        self.tick()                                       # queue the write job
        writer.run_once()
        self.assertEqual(self.status(story_id), "written")
        self.tick()
        self.assertEqual(self.status(story_id), "written")   # waits for the editor to confirm the script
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
        self.pick(story_id)
        self.store.continue_writing(story_id)
        self.tick()
        writer.run_once()
        notes = self.store.drafts(story_id)["artifacts"]["voiceover_script"]["input"]["source_notes"]
        self.assertTrue(any(n.startswith("Contradicted online claim") for n in notes))

    def test_skip_while_verify_is_queued(self) -> None:
        story_id = self.picked_story()
        self.tick()                                   # verify job queued
        self.pick(story_id)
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
        from ai_power_social_news_platform.db import Conflict

        story_id = self.picked_story(submit=False)
        with self.assertRaises(Conflict):
            self.store.skip_verification(story_id)    # no asset picked for the video
        self.pick(story_id)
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

    def test_only_picked_assets_reach_the_writer_and_videos_are_watched_once(self) -> None:
        import json

        from ai_power_social_news_platform.db import Conflict

        story_id = self.picked_story()
        gatherer, videos = FakeGatherer(), FakeVideoReviewer()
        writer = self.writer(assets=gatherer, videos=videos)
        self.tick()
        writer.run_assets_once()                         # collected before writing: the editor sees them first
        card, video = self.store.assets(story_id)
        self.assertEqual([(a["kind"], a["status"], a["selected"]) for a in (card, video)],
                         [("x_post_card", "ok", False), ("x_video", "failed", False)])   # nothing picked by default
        with self.assertRaises(Conflict):
            self.store.select_asset(story_id, video["id"], True)   # a failed one cannot be picked
        self.store.select_asset(story_id, card["id"], True)
        self.store.skip_verification(story_id)
        self.tick()
        writer.run_once()
        self.assertEqual(self.status(story_id), "written")
        sent = json.loads(self.llm.contexts[-1].messages[-1]["content"])
        self.assertEqual([(v["id"], v["picked"]) for v in sent["visual_assets"]], [(f"A{card['id']}", True)])
        shots = self.store.drafts(story_id)["artifacts"]["edit_script"]["shots"]
        self.assertTrue(all(s["source_refs"] == [f"A{card['id']}"] for s in shots))

        gatherer.fail_video = False                      # a rewrite tries the failed one again ...
        self.store.request_changes(story_id, "open on the video")
        self.tick()
        self.tick()
        writer.run_once()
        self.assertEqual(gatherer.calls[-1], {"x_card:9001"})
        sent = json.loads(self.llm.contexts[-1].messages[-1]["content"])
        self.assertEqual(len(sent["visual_assets"]), 1)  # ... but only picked assets are used
        self.assertIn("The editor asked for this rewrite: open on the video", sent["source_notes"])

        video = self.store.assets(story_id)[1]           # pick the video: the AI watches it once
        self.store.select_asset(story_id, video["id"], True)
        for _ in range(2):
            self.store.request_changes(story_id, "again")
            self.tick()
            self.tick()
            writer.run_once()
        self.assertEqual(videos.calls, [("v.mp4", "video/mp4", 12.0)])
        sent = json.loads(self.llm.contexts[-1].messages[-1]["content"])
        clip_video = next(v for v in sent["visual_assets"] if v["kind"] == "video")
        self.assertEqual((clip_video["duration_s"], clip_video["segments"][1]["shows"]), (12.0, "Police tape"))
        shots = self.store.drafts(story_id)["artifacts"]["edit_script"]["shots"]
        self.assertTrue(any(s["clip"] and s["clip"]["asset"] == f"A{video['id']}" for s in shots))
        with self.api.session() as s:
            kinds = [r["kind"] for r in s.sql("SELECT kind FROM editorial_decisions WHERE kind LIKE '%%select_asset'")]
        self.assertEqual(kinds, ["select_asset", "select_asset"])

    def test_assets_start_with_the_picks_and_come_again_after_verification(self) -> None:
        story_id = self.picked_story()                       # posts confirmed: verifying
        gatherer = FakeGatherer()
        writer = self.writer(assets=gatherer)
        self.tick()
        with self.api.session() as s:
            queued = sorted(r["stage"] for r in s.sql(
                "SELECT stage::text FROM stage_runs WHERE story_id = %(id)s AND status = 'queued'", id=story_id))
        self.assertEqual(queued, ["assets", "verify"])        # side by side
        self.assertEqual(writer.run_assets_once(), 1)
        self.assertEqual((gatherer.checked, gatherer.targets), ([0], [[]]))   # post material, before any verdict
        self.assertEqual(len(self.store.assets(story_id)), 2)
        self.assertEqual(self.tick()["jobs_queued"], 0)       # nothing new to collect yet

        writer.run_once()                                     # verify: the verifier's asset list is kept
        with self.api.session() as s:
            [t] = s.sql("SELECT origin, url, what FROM asset_targets WHERE story_id = %(id)s", id=story_id)
        self.assertEqual((t["origin"], t["url"]), ("asset_plan", "https://www.seattle.gov/press/live"))
        self.tick()                                           # a verification finished: another pass
        self.assertEqual(writer.run_assets_once(), 1)
        self.assertEqual(gatherer.targets[-1], ["https://www.seattle.gov/press/live"])
        self.assertEqual(gatherer.checked[-1], 2)          # both checked claims reach the gatherer

        self.assertTrue(self.store.collect_assets(story_id))  # the button
        self.assertFalse(self.store.collect_assets(story_id))  # already queued

        failed = next(a for a in self.store.assets(story_id) if a["status"] == "failed")
        new = self.store.add_upload(story_id, filename="mine.mp4", mime="video/mp4", path="story-1/m.mp4",
                                    sha256="c" * 64, size=9, for_asset=failed["id"])
        self.assertEqual(new, failed["id"])                 # filled in place
        filled = next(a for a in self.store.assets(story_id) if a["id"] == new)
        self.assertEqual((filled["status"], filled["kind"], filled["attribution"], filled["created_by"]),
                         ("ok", "x_video", failed["attribution"], "Rui"))
        self.assertEqual(filled["description"], "Video 12s from the post (uploaded by Rui)")

    def test_assets_wait_for_confirmed_picks(self) -> None:
        from ai_power_social_news_platform.db import Conflict

        story_id = self.picked_story(submit=False)
        with self.assertRaises(Conflict):
            self.store.collect_assets(story_id)
        self.tick()
        with self.api.session() as s:
            n = s.sql("SELECT count(*) AS n FROM stage_runs WHERE story_id = %(id)s AND stage = 'assets'", id=story_id)
        self.assertEqual(n[0]["n"], 0)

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

    def test_confirming_the_script_starts_creation(self) -> None:
        from ai_power_social_news_platform.db import Conflict

        story_id = self.picked_story(submit=False)
        with self.assertRaises(Conflict):
            self.store.start_creation(story_id)             # no script yet
        self.pick(story_id)
        self.store.skip_verification(story_id)
        writer = self.writer()
        self.tick()
        writer.run_once()
        self.store.start_creation(story_id, "looks good")
        self.assertEqual(self.status(story_id), "rendering")
        self.assertEqual(self.tick()["jobs_queued"], 1)     # the render job (the studio fills Dreamina)
        with self.api.session() as s:
            [d] = s.sql("SELECT note, shown FROM editorial_decisions WHERE kind = 'start_creation'")
        self.assertEqual(d["note"], "looks good")
        self.assertEqual(sorted(d["shown"]["artifacts"]), ["edit_script", "social_post", "voiceover_script"])
        self.store.back_to_script(story_id)
        self.assertEqual(self.status(story_id), "written")
        self.store.request_changes(story_id, "shorter")      # a rewrite straight from the script gate
        self.assertEqual(self.tick()["writing"], 1)

    def test_only_finished_drafts_can_be_sent_back(self) -> None:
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
