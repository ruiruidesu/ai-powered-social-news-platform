"""The video step and publishing in the Desk, against a real database (skipped without one).

Dreamina and X are fakes; the database rules, roles, queries and the studio's checks are real.
"""

import hashlib
import tempfile
import unittest
from pathlib import Path

from tests.pg_fixtures import requires_pg
import tests.test_verify_write_pg as base   # not the class itself: unittest would run its tests here too


class FakeDreamina:
    """Fills nothing; reports what the real one reports, then 'downloads' a video file."""

    def __init__(self, cancel_after_ready=False):
        self.plans, self.phases, self.cancel_after_ready = [], [], cancel_after_ready

    def __call__(self, plan, *, workdir, out_dir, report, keep_going):
        from ai_power_social_news_platform.video_maker.dreamina import Cancelled, Generated

        self.plans.append(plan)
        report("preparing")
        report("ready", cost="390", references=[r.name for r in plan.references])
        self.phases.append("ready")
        if self.cancel_after_ready or not keep_going():
            raise Cancelled("the story left the video step")
        report("generating", percent=40)
        out_dir.mkdir(parents=True, exist_ok=True)
        body = b"\x00\x00\x00\x18ftypmp42" + plan.prompt_text().encode() + b"x" * 2000
        digest = hashlib.sha256(body).hexdigest()
        path = out_dir / f"{digest[:20]}.mp4"
        path.write_bytes(body)
        return Generated(path, digest, 30.08, "https://cdn.example/v.mp4", "ws1")


class FakeX:
    def __init__(self):
        self.calls = []

    def __call__(self, draft, approval):
        from ai_power_social_news_platform.contracts import PublishedXPost

        self.calls.append((draft, approval))
        replies = tuple(str(9100 + i) for i, _ in enumerate(draft.supporting_evidence_links))
        return PublishedXPost("9099", "https://x.com/desk/status/9099", replies)


@requires_pg
class StudioTests(unittest.TestCase):
    setUp_desk = base.VerifyWriteTests.setUp
    tearDown = base.VerifyWriteTests.tearDown
    writer = base.VerifyWriteTests.writer
    pick = base.VerifyWriteTests.pick
    tick = base.VerifyWriteTests.tick
    picked_story = base.VerifyWriteTests.picked_story
    status = base.VerifyWriteTests.status

    def setUp(self) -> None:
        self.setUp_desk()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.asset_root = root / "assets"
        (self.asset_root / "story-1").mkdir(parents=True)
        (self.asset_root / "story-1" / "p.png").write_bytes(b"png")
        self.render_root = root / "renders"

    def studio(self, dreamina=None, x=None, join=None):
        from ai_power_social_news_platform.workers.studio import Studio

        return Studio(self.writer_db, make_video=dreamina or FakeDreamina(), publish=x or FakeX(), join=join,
                      render_root=self.render_root, asset_root=self.asset_root, code_version="test")

    def written_story(self) -> int:
        story_id = self.picked_story()
        writer = self.writer()
        self.tick()
        writer.run_once()                       # verified
        self.pick(story_id)
        self.store.continue_writing(story_id)
        self.tick()
        writer.run_once()                       # written
        self.assertEqual(self.status(story_id), "written")
        return story_id

    def test_video_step_to_final_review_then_publish(self) -> None:
        from ai_power_social_news_platform.db import Conflict

        story_id = self.written_story()
        self.store.start_creation(story_id)
        self.tick()                                             # render job queued
        dreamina, x = FakeDreamina(), FakeX()
        studio = self.studio(dreamina, x)
        studio.run_once()
        self.assertEqual(self.status(story_id), "rendered")
        self.assertEqual(len(dreamina.plans[0].references), 1)
        info = self.store.studio(story_id)
        self.assertEqual(info["render"]["progress"]["phase"], "done")
        self.assertEqual(info["render"]["progress"]["cost"], "390")
        self.assertEqual(float(info["video"]["duration_s"]), 30.08)
        self.assertTrue(info["video"]["file_url"].startswith(f"/api/stories/{story_id}/video/"))
        self.assertEqual(sorted(self.store.drafts(story_id)["artifacts"]),   # the video doesn't hide the drafts
                         ["edit_script", "social_post", "voiceover_script"])

        self.tick()
        self.assertEqual(self.status(story_id), "in_review")
        with self.assertRaises(Conflict):
            self.store.start_creation(story_id)
        self.store.approve_publish(story_id, "ship it")
        self.assertEqual(self.status(story_id), "approved")
        self.tick()                                             # approved -> publishing, publish job queued
        self.assertEqual(self.status(story_id), "publishing")
        studio.run_once()
        self.assertEqual(self.status(story_id), "published")
        draft, approval = x.calls[0]
        self.assertTrue(approval.approved)
        self.assertEqual(approval.reviewer, "Rui")
        self.assertEqual(draft.supporting_evidence_links,   # the city page and the post itself back the claims
                         ("https://www.seattle.gov/news/1", "https://x.com/SeattlePulse/status/9001"))
        self.assertTrue(draft.short_video.file_path.endswith(".mp4"))
        posted = self.store.studio(story_id)["publications"]
        self.assertEqual([(p["position"], p["x_post_id"]) for p in posted], [(0, "9099"), (1, "9100"), (2, "9101")])

    def test_a_changed_video_is_not_posted(self) -> None:
        story_id = self.written_story()
        self.store.start_creation(story_id)
        self.tick()
        studio = self.studio()
        studio.run_once()
        self.tick()
        self.store.approve_publish(story_id)
        self.tick()
        video = self.store.studio(story_id)["video"]
        (self.render_root.parent / self.store.video_file(story_id, video["id"])).write_bytes(b"something else")
        x = FakeX()
        self.studio(x=x).run_once()
        self.assertEqual(x.calls, [])
        self.assertEqual(self.status(story_id), "publishing")
        self.assertIn("changed since it was approved", self.store.studio(story_id)["publish"]["last_error"])

    def test_going_back_while_waiting_for_generate_ends_the_job(self) -> None:
        story_id = self.written_story()
        self.store.start_creation(story_id)
        self.tick()
        self.studio(FakeDreamina(cancel_after_ready=True)).run_once()
        self.assertEqual(self.status(story_id), "rendering")
        run = self.store.studio(story_id)["render"]
        self.assertEqual((run["status"], run["progress"]["phase"]), ("succeeded", "ready"))
        self.assertIsNone(self.store.studio(story_id)["video"])
        self.store.back_to_script(story_id)
        self.assertEqual(self.status(story_id), "written")

    def test_make_the_video_again_from_final_review(self) -> None:
        story_id = self.written_story()
        self.store.start_creation(story_id)
        self.tick()
        studio = self.studio()
        studio.run_once()
        self.tick()
        first = self.store.studio(story_id)["video"]["id"]
        self.store.render_again(story_id)
        self.tick()                                             # a new render job for the new visit
        studio.run_once()
        self.tick()
        self.assertEqual(self.status(story_id), "in_review")
        self.assertNotEqual(self.store.studio(story_id)["video"]["id"], first)

    def test_a_long_script_is_made_in_parts_then_joined_and_parts_are_never_made_twice(self) -> None:
        from dataclasses import replace
        from unittest import mock

        import ai_power_social_news_platform.workers.studio as studio_mod

        real = studio_mod.build_plans

        def two_parts(edit, assets, root):   # the fake script is short: pretend it needs two Dreamina videos
            [plan] = real(edit, assets, root)
            return [replace(plan, part=1, parts=2), replace(plan, part=2, parts=2, prompt=plan.prompt + ["Part two."])]

        joined = []

        def join(paths, dest):
            joined.append([p.name for p in paths])
            dest.write_bytes(b"".join(p.read_bytes() for p in paths))

        story_id = self.written_story()
        self.store.start_creation(story_id)
        self.tick()
        dreamina = FakeDreamina()
        with mock.patch.object(studio_mod, "build_plans", two_parts):
            self.studio(dreamina, join=join).run_once()
            self.assertEqual(self.status(story_id), "rendered")
            self.assertEqual([p.part for p in dreamina.plans], [1, 2])
            self.assertEqual(len(joined[0]), 2)
            run = self.store.studio(story_id)["render"]
            self.assertEqual((run["progress"]["parts"], run["progress"]["parts_done"]), (2, 2))

            # a retry in the same visit keeps the finished part: part 2 fails once, part 1 isn't made again
            self.tick()
            self.store.render_again(story_id)             # a new visit: the person wants a new video
            self.tick()
            flaky = FakeDreamina()
            calls = []

            def fail_part_two(plan, **kw):
                calls.append(plan.part)
                if plan.part == 2 and calls.count(2) == 1:
                    raise RuntimeError("Dreamina hiccup")
                return flaky(plan, **kw)

            self.studio(fail_part_two, join=join).run_once()
            self.assertEqual(calls, [1, 2])               # both parts made anew for the new visit; part 2 failed
            with self.writer_db.session() as s:           # let the retry run now
                s.sql("UPDATE stage_runs SET run_after = now() WHERE status = 'queued'")
            self.studio(fail_part_two, join=join).run_once()
            self.assertEqual(calls, [1, 2, 2])            # the retry only made part 2: part 1 was kept
            self.assertEqual(self.status(story_id), "rendered")


if __name__ == "__main__":
    unittest.main()
