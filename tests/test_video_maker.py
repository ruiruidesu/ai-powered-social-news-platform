"""Video maker: the Dreamina form plan built from an edit script (no browser)."""

import tempfile
import unittest
from pathlib import Path

from ai_power_social_news_platform.video_maker.dreamina import (DreaminaError, Mention, Settings, build_plan,
                                                                build_plans, split_shots)


def shot(start, end, refs, clip=None, voiceover="Words."):
    return {"start_s": start, "end_s": end, "source_refs": refs, "clip": clip, "visual": "A screen.",
            "on_screen_text": "Title", "voiceover": voiceover, "transition": "cut"}


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in ("a.png", "b.png", "v.mp4"):
            (self.root / name).write_bytes(b"x")
        self.assets = [
            {"id": 1, "selected": True, "status": "ok", "path": "a.png", "mime": "image/png", "width": 100, "height": 100},
            {"id": 2, "selected": True, "status": "ok", "path": "b.png", "mime": "image/png", "width": 100, "height": 400},
            {"id": 3, "selected": True, "status": "ok", "path": "v.mp4", "mime": "video/mp4", "width": 1920, "height": 1080},
            {"id": 4, "selected": False, "status": "ok", "path": "a.png", "mime": "image/png"},
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def test_references_follow_the_shots_and_the_prompt_mentions_them(self):
        edit = {"shots": [shot(0, 4, ["A1", "F1"]), shot(4, 9, ["A2", "A1", "P2"]),
                          shot(9, 14.2, ["A3"], {"asset": "A3", "start_s": 10, "end_s": 16})]}
        plan = build_plan(edit, self.assets, self.root)
        self.assertEqual([r.name for r in plan.references], ["A1", "A2", "A3"])
        self.assertEqual(plan.references[2].clip, (10.0, 16.0))
        self.assertEqual(plan.settings.duration_s, 15)
        self.assertEqual(plan.settings.ratio, "9:16")
        mentions = [p.name for p in plan.prompt if isinstance(p, Mention)]
        self.assertEqual(mentions, ["A1", "A2", "A1", "A3"])
        text = plan.prompt_text()
        self.assertIn("Shot 3 (9.0-14.2s): play @A3 (6s clip)", text)
        self.assertIn("do not redraw", text)
        self.assertNotIn("F1", text)

    def test_the_same_video_cut_twice_is_two_references(self):
        edit = {"shots": [shot(0, 4, ["A3"], {"asset": "A3", "start_s": 0, "end_s": 4}),
                          shot(4, 8, ["A3"], {"asset": "A3", "start_s": 20, "end_s": 24})]}
        plan = build_plan(edit, self.assets, self.root)
        self.assertEqual([(r.name, r.clip) for r in plan.references], [("A3a", (0.0, 4.0)), ("A3b", (20.0, 24.0))])
        self.assertEqual([p.name for p in plan.prompt if isinstance(p, Mention)], ["A3a", "A3b"])

    def test_refuses_what_the_person_did_not_pick_or_too_much_video(self):
        with self.assertRaisesRegex(DreaminaError, "not a picked"):
            build_plan({"shots": [shot(0, 4, ["A4"])]}, self.assets, self.root)
        with self.assertRaisesRegex(DreaminaError, "which seconds"):
            build_plan({"shots": [shot(0, 4, ["A3"])]}, self.assets, self.root)
        too_long = {"shots": [shot(0, 30, ["A3"], {"asset": "A3", "start_s": 0, "end_s": 31})]}
        with self.assertRaisesRegex(DreaminaError, "at most 30s"):
            build_plan(too_long, self.assets, self.root)
        long_script = {"shots": [shot(0, 20, ["A1"]), shot(20, 45, ["A2"])]}
        with self.assertRaisesRegex(DreaminaError, "runs 45s.*2 Dreamina videos"):
            build_plan(long_script, self.assets, self.root)

    def test_a_long_script_is_made_in_parts_cut_between_shots(self):
        shots = [shot(0, 8, ["A1"]), shot(8, 17, ["A2"]), shot(17, 26, ["A1"]), shot(26, 33, ["A2"]),
                 shot(33, 41, ["A3"], {"asset": "A3", "start_s": 2, "end_s": 10}), shot(41, 52, ["A1"])]
        parts = split_shots(shots)
        self.assertEqual([[s["start_s"] for s in part] for part in parts], [[0, 8, 17], [26, 33, 41]])
        plans = build_plans({"shots": shots}, self.assets, self.root)
        self.assertEqual([(p.part, p.parts, p.settings.duration_s) for p in plans], [(1, 2, 26), (2, 2, 26)])
        self.assertEqual([r.name for r in plans[0].references], ["A1", "A2"])         # only its own shots' assets
        self.assertEqual([r.name for r in plans[1].references], ["A2", "A3", "A1"])
        second = plans[1].prompt_text()
        self.assertIn("part 2 of 2", second)
        self.assertIn("Shot 1 (0.0-7.0s): show @A2", second)                           # times start at 0 again
        self.assertIn("Shot 3 (15.0-26.0s)", second)
        self.assertEqual(sum(p.settings.duration_s for p in plans), 52)                # nothing is shortened

    def test_ninety_seconds_is_three_parts_and_a_shot_is_never_cut(self):
        shots = [shot(i * 10, i * 10 + 10, ["A1"]) for i in range(9)]
        self.assertEqual([len(p) for p in split_shots(shots)], [3, 3, 3])
        with self.assertRaisesRegex(DreaminaError, "shot 2 alone runs 31.0s"):
            split_shots([shot(0, 5, ["A1"]), shot(5, 36, ["A1"])])

    def test_given_settings_win(self):
        edit = {"shots": [shot(0, 4, ["A1"])]}
        plan = build_plan(edit, self.assets, self.root, Settings(ratio="16:9", duration_s=10))
        self.assertEqual((plan.settings.ratio, plan.settings.duration_s), ("16:9", 10))
        self.assertIn("horizontal (16:9)", plan.prompt_text())


if __name__ == "__main__":
    unittest.main()
