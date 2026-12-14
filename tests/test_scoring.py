import unittest
from datetime import datetime, timedelta, timezone

from ai_power_social_news_platform.news_collector.scoring import find_protagonists, noise_flags, velocity_score

NOW = datetime(2026, 12, 11, 21, 0, tzinfo=timezone.utc)


def post(text="", likes=0, hours_ago=1.0, mentions=(), author_id="1", **metrics):
    created = (NOW - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")
    return {"id": "1", "text": text, "author_id": author_id, "created_at": created,
            "public_metrics": {"like_count": likes, **metrics},
            "entities": {"mentions": [{"username": m} for m in mentions]}}


class VelocityTests(unittest.TestCase):
    def test_fresh_viral_post_beats_old_post_with_more_total(self) -> None:
        launch = post(likes=34000, hours_ago=1.5)
        rumour = post(likes=429, hours_ago=146)
        self.assertGreater(velocity_score(launch, NOW), 1000 * velocity_score(rumour, NOW))

    def test_old_big_post_still_beats_fresh_post_with_nothing(self) -> None:
        self.assertGreater(velocity_score(post(likes=3000, hours_ago=24), NOW), velocity_score(post(hours_ago=0.1), NOW))

    def test_flags_rank_down_and_missing_date_counts_as_old(self) -> None:
        p = post(likes=1000)
        self.assertAlmostEqual(velocity_score(p, NOW, ["promo"]), velocity_score(p, NOW) * 0.05)
        undated = {"public_metrics": {"like_count": 1000}}
        self.assertLess(velocity_score(undated, NOW), velocity_score(post(likes=1000, hours_ago=24), NOW))


class NoiseTests(unittest.TestCase):
    def test_bots_and_promotions(self) -> None:
        self.assertEqual(noise_flags(post("On Plus it gets 3x"), {"username": "grok"}), ["bot"])
        self.assertEqual(noise_flags(post("Join Arc Astra - Digital Ecosystem! Use my referral"), {"username": "x"}),
                         ["promo"])
        self.assertEqual(noise_flags(post("Astra 6.3 is good"), {"username": "someone"}), [])


class ProtagonistTests(unittest.TestCase):
    def test_finds_the_organisation_not_the_topic_or_product_words(self) -> None:
        posts = [
            post("OpenAI released GPT-6.3 Astra, its new flagship model."),
            post("Okay OpenAI is so back with 6.3 Astra"),
            post("GPT-6.3 Astra vs Claude Fable 5.2"),
            post("DON'T USE GPT ASTRA 6.3 TO BUILD PERSONAL PROJECTS"),
            post("AI brief: OpenAI introduces GPT-6.3 Astra"),
            post("Nice. Join the ecosystem today"),
        ]
        found = find_protagonists(posts, [], "Astra")
        self.assertEqual(found[0].name, "OpenAI")
        self.assertEqual((found[0].posts, found[0].handle, found[0].handle_source), (3, "OpenAI", "guess"))
        names = {p.name for p in found}
        self.assertNotIn("GPT", names)    # part of the product name, next to the topic word
        self.assertNotIn("Astra", names)  # the topic itself
        self.assertNotIn("Nice", names)

    def test_mentions_and_author_names_give_real_handles(self) -> None:
        posts = [post("Statement from Seattle Police on the fire"), post("Seattle Police say the area is closed"),
                 post("Update via @KING5Seattle", mentions=["KING5Seattle"]),
                 post("@KING5Seattle has video", mentions=["KING5Seattle"]),
                 post("thanks @grok", mentions=["grok"]), post("@grok is this true", mentions=["grok"])]
        users = [{"id": "9", "username": "SeattlePD", "name": "Seattle Police"}]
        found = {p.name: p for p in find_protagonists(posts, users, "Pike Place fire")}
        self.assertEqual((found["Seattle Police"].handle, found["Seattle Police"].handle_source), ("SeattlePD", "author"))
        self.assertEqual(found["KING5Seattle"].handle_source, "mention")
        self.assertNotIn("grok", {p.handle for p in found.values()})  # bots are never protagonists


if __name__ == "__main__":
    unittest.main()
