"""Control-layer checks using mocks only; no generation or publishing."""

from dataclasses import replace
from datetime import datetime, timezone
import unittest
from unittest.mock import create_autospec

from ai_power_social_news_platform.contracts import EvidenceResult, HumanApproval, ShortVideo, TextSummaryResult
from ai_power_social_news_platform.evidence_provider import EvidenceProvider
from ai_power_social_news_platform.news_collector import NewsCollector
from ai_power_social_news_platform.orchestrator import Orchestrator
from ai_power_social_news_platform.pipeline import Pipeline
from ai_power_social_news_platform.post_creator import PostCreator
from ai_power_social_news_platform.text_summarizer.adapter import TextSummarizer
from ai_power_social_news_platform.video_summarizer import VideoSummarizer


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.agents = [create_autospec(cls, instance=True) for cls in
                       (NewsCollector, EvidenceProvider, TextSummarizer, VideoSummarizer, PostCreator)]
        self.control = Orchestrator(*self.agents)
        self.raw = {"data": [{"id": "1", "text": "Synthetic test material"}]}
        self.agents[0].run.return_value = self.raw
        self.agents[1].run.return_value = EvidenceResult([], [], [])
        self.agents[2].run.return_value = TextSummaryResult("Mock voiceover", social_post_text="Mock social text")
        self.agents[3].run.return_value = ShortVideo("mock-only.mp4")

    def test_legacy_pipeline_is_same_control_class(self):
        self.assertIs(Pipeline, Orchestrator)

    def test_stage_failure_propagates_and_stops_dependent_calls(self):
        for failing_stage in range(4):
            with self.subTest(stage=failing_stage):
                self.setUp()
                failure = RuntimeError("Synthetic stage failure")
                self.agents[failing_stage].run.side_effect = failure
                with self.assertRaises(RuntimeError) as caught:
                    self.control.run_to_review({}, observed_at=datetime.now(timezone.utc), topic="Test", as_of="2026-11-23")
                self.assertIs(caught.exception, failure)
                for agent in self.agents[failing_stage + 1:]:
                    agent.run.assert_not_called()

    def test_publishing_failure_is_not_converted_into_success(self):
        review = self.control.run_from_posts(self.raw, topic="Test", as_of="2026-11-23")
        failure = RuntimeError("Synthetic publish failure")
        self.agents[4].run.side_effect = failure
        approval = HumanApproval(True, review.draft, "simulated-reviewer")
        with self.assertRaises(RuntimeError) as caught:
            self.control.publish(review, approval)
        self.assertIs(caught.exception, failure)
        self.agents[4].run.assert_called_once()

    def test_review_results_do_not_share_per_run_state(self):
        first = self.control.run_from_posts(self.raw, topic="First", as_of="2026-11-23")
        self.agents[2].run.return_value = replace(self.agents[2].run.return_value, social_post_text="Second mock social text")
        second = self.control.run_from_posts(self.raw, topic="Second", as_of="2026-11-23")
        self.assertEqual(first.draft.social_post_text, "Mock social text")
        self.assertEqual(second.draft.social_post_text, "Second mock social text")
        first.evidence.original_sources.append({"url": "https://example.test/first"})
        self.assertEqual(second.evidence.original_sources, [])
        self.agents[4].run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
