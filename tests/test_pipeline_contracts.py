"""Contract tests only: all collection/research/video/publication are mocks.

No API calls, approvals by real users, generated videos or published posts.
"""

from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
from pathlib import Path
import unittest
from unittest.mock import create_autospec

from ai_power_social_news_platform.contracts import (
    EvidenceResult, HumanApproval, PublicationDraft, PublishedXPost, ShortVideo,
    TextSummaryResult, TrendSnapshot,
)
from ai_power_social_news_platform.evidence_provider import EvidenceProvider
from ai_power_social_news_platform.news_collector import NewsCollector, NoSpikeDetected
from ai_power_social_news_platform.pipeline import Pipeline
from ai_power_social_news_platform.post_creator import PostCreator
from ai_power_social_news_platform.text_summarizer.adapter import TextSummarizer
from ai_power_social_news_platform.text_summarizer.agent import TextSummarizerAgent
from ai_power_social_news_platform.video_summarizer import VideoSummarizer

# Reuse the existing offline LLM fixture without changing its implementation.
from test_text_summarizer import FakeLLM


ROOT = Path(__file__).resolve().parents[1]
TOPIC = "Eva Yi Xie detention and social media reactions"
AS_OF = "2026-11-23"


def sample_posts():
    return json.loads((ROOT / "data/posts_eva_yi_xie.json").read_text(encoding="utf-8"))


def mock_evidence():
    return EvidenceResult(
        verified_claims=[{"id": "mock-claim", "text": "Synthetic test claim, not verified news.",
                          "evidence_ids": ["mock-evidence"]}],
        supporting_evidence=[{"id": "mock-evidence", "url": "https://example.test/evidence"}],
        original_sources=[{"url": "https://example.test/source", "publisher": "Test fixture"}],
    )


class TextAdapterTests(unittest.TestCase):
    def test_raw_sample_reaches_existing_agent_without_mutation(self):
        raw = sample_posts()
        raw["future_extension"] = {"preserve": [1, 2, None]}
        before = deepcopy(raw)
        fake_llm = FakeLLM()
        adapter = TextSummarizer(TextSummarizerAgent(fake_llm))
        result = adapter.run(raw, topic=TOPIC, as_of=AS_OF, asset_root=ROOT)
        self.assertEqual(raw, before)
        self.assertEqual(result.voiceover_script, result.voiceover_details["content"]["voiceover_script"])
        self.assertEqual(result.voiceover_details["provenance"]["raw_input"], before)
        self.assertEqual(result.voiceover_details["provenance"]["source_index"]["P2"]["raw_pointer"], "/data/1")
        self.assertIsNone(result.news_brief)
        self.assertEqual(result.social_post_text, result.voiceover_details["content"]["x_post"]["text"])
        self.assertEqual(len(fake_llm.contexts), 1)
        self.assertEqual(json.loads(json.dumps(asdict(result)))["voiceover_script"], result.voiceover_script)

    def test_voiceover_method_keeps_full_existing_result(self):
        adapter = TextSummarizer(TextSummarizerAgent(FakeLLM()))
        result = adapter.generate_voiceover(sample_posts(), topic=TOPIC, as_of=AS_OF)
        self.assertTrue(result.content.claim_source_map)
        self.assertEqual(result.input.topic, TOPIC)
        self.assertEqual(len(result.provenance.raw_input["data"]), 6)

    def test_unimplemented_news_brief_does_not_call_llm(self):
        fake_llm = FakeLLM()
        adapter = TextSummarizer(TextSummarizerAgent(fake_llm))
        with self.assertRaises(NotImplementedError):
            adapter.generate_news_brief(sample_posts(), topic=TOPIC, as_of=AS_OF)
        self.assertEqual(fake_llm.contexts, [])

    def test_social_post_text_comes_from_the_generated_x_post(self):
        fake_llm = FakeLLM()
        text = TextSummarizer(TextSummarizerAgent(fake_llm)).generate_social_post_text(
            sample_posts(), topic=TOPIC, as_of=AS_OF)
        self.assertEqual(text, "A library just opened. Here is why readers care.")
        self.assertEqual(len(fake_llm.contexts), 1)


class PlaceholderTests(unittest.TestCase):
    def test_unimplemented_agents_never_fabricate_success(self):
        with self.assertRaisesRegex(NoSpikeDetected, "News Collector"):
            NewsCollector().run({}, observed_at=datetime.now(timezone.utc))
        with self.assertRaisesRegex(NotImplementedError, "Evidence Provider"):
            EvidenceProvider().run(sample_posts())
        with self.assertRaisesRegex(NotImplementedError, "Video Summarizer"):
            VideoSummarizer().run("Synthetic test voiceover", sample_posts())
        draft = PublicationDraft("Synthetic text", ShortVideo("mock-only.mp4"), ())
        with self.assertRaisesRegex(RuntimeError, "Post Creator: no publisher"):
            PostCreator().run(draft, HumanApproval(True, draft, "simulated-test-reviewer"))

    def test_post_creator_rejects_unapproved_direct_calls(self):
        draft = PublicationDraft("Synthetic text", ShortVideo("mock-only.mp4"), ())
        with self.assertRaises(PermissionError):
            PostCreator().run(draft, HumanApproval(False, draft, "simulated-test-reviewer"))


class PipelineContractTests(unittest.TestCase):
    def setUp(self):
        self.collector = create_autospec(NewsCollector, instance=True)
        self.evidence = create_autospec(EvidenceProvider, instance=True)
        self.text = create_autospec(TextSummarizer, instance=True)
        self.video = create_autospec(VideoSummarizer, instance=True)
        self.post = create_autospec(PostCreator, instance=True)
        self.pipeline = Pipeline(self.collector, self.evidence, self.text, self.video, self.post)
        self.raw = sample_posts()
        self.collector.run.return_value = self.raw
        self.evidence.run.return_value = mock_evidence()
        self.text.run.return_value = TextSummaryResult(
            voiceover_script="Synthetic test voiceover", news_brief="Synthetic test brief",
            social_post_text="Synthetic test social post",
        )
        self.video.run.return_value = ShortVideo("mock-only.mp4")
        self.post.run.return_value = PublishedXPost("mock-post-id", "https://example.test/post", ("mock-reply-id",))

    def test_complete_data_flow_stops_for_separate_review(self):
        trends = {"data": [{"trend_name": "Synthetic test topic"}], "vendor_extension": {"keep": True}}
        observed = datetime(2026, 11, 23, tzinfo=timezone.utc)
        history = [TrendSnapshot(observed, {"data": []})]
        review = self.pipeline.run_to_review(trends, observed_at=observed, history=history, topic=TOPIC, as_of=AS_OF)
        self.collector.run.assert_called_once_with(trends, observed_at=observed, history=history)
        self.evidence.run.assert_called_once_with(self.raw)
        self.text.run.assert_called_once_with(self.raw, topic=TOPIC, as_of=AS_OF, asset_root=None)
        self.video.run.assert_called_once_with("Synthetic test voiceover", self.raw)
        self.assertEqual(review.draft.social_post_text, "Synthetic test social post")
        self.assertEqual(review.draft.original_source_links, ("https://example.test/source",))
        self.assertEqual(review.draft.supporting_evidence_links, ("https://example.test/evidence",))
        self.assertEqual(review.evidence.verified_claims[0]["evidence_ids"], ["mock-evidence"])
        self.post.run.assert_not_called()
        approval = HumanApproval(True, review.draft, "simulated-test-reviewer")
        receipt = self.pipeline.publish(review, approval)
        self.post.run.assert_called_once_with(review.draft, approval)
        self.assertEqual(receipt.post_id, "mock-post-id")

    def test_branches_and_original_input_are_isolated(self):
        before = deepcopy(self.raw)
        def mutate_research_input(posts):
            posts["data"][0]["text"] = "Mutation made by a mock Agent"
            return mock_evidence()
        self.evidence.run.side_effect = mutate_research_input
        self.pipeline.run_from_posts(self.raw, topic=TOPIC, as_of=AS_OF)
        self.assertEqual(self.raw, before)
        self.assertEqual(self.text.run.call_args.args[0], before)
        self.assertEqual(self.video.run.call_args.args[1], before)

    def test_join_accepts_independently_computed_branches(self):
        self.pipeline.prepare_review(self.raw, text=self.text.run.return_value, evidence=mock_evidence())
        self.collector.run.assert_not_called()
        self.evidence.run.assert_not_called()
        self.text.run.assert_not_called()
        self.video.run.assert_called_once()
        self.post.run.assert_not_called()

    def test_unimplemented_social_post_is_not_replaced_with_voiceover(self):
        with self.assertRaisesRegex(NotImplementedError, "Social Post Text"):
            self.pipeline.prepare_review(
                self.raw, text=TextSummaryResult("Existing voiceover only"), evidence=mock_evidence(),
            )
        self.video.run.assert_not_called()
        self.post.run.assert_not_called()

    def test_missing_news_brief_does_not_block_other_complete_outputs(self):
        text = TextSummaryResult("Synthetic voiceover", social_post_text="Synthetic social text")
        review = self.pipeline.prepare_review(self.raw, text=text, evidence=mock_evidence())
        self.assertIsNone(review.text.news_brief)
        self.video.run.assert_called_once()

    def test_missing_negative_and_stale_approvals_never_reach_publisher(self):
        review = self.pipeline.prepare_review(self.raw, text=self.text.run.return_value, evidence=mock_evidence())
        decisions = [
            None,
            HumanApproval(False, review.draft, "simulated-test-reviewer"),
            HumanApproval(True, review.draft, " "),
            HumanApproval(True, replace(review.draft, social_post_text="Previously reviewed text"), "simulated-test-reviewer"),
        ]
        for decision in decisions:
            with self.subTest(decision=decision), self.assertRaises(PermissionError):
                self.pipeline.publish(review, decision)
        self.post.run.assert_not_called()

    def test_stub_research_failure_stops_before_paid_generation(self):
        self.pipeline.evidence_provider = EvidenceProvider()
        with self.assertRaises(NotImplementedError):
            self.pipeline.run_from_posts(self.raw, topic=TOPIC, as_of=AS_OF)
        self.text.run.assert_not_called()
        self.video.run.assert_not_called()
        self.post.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
