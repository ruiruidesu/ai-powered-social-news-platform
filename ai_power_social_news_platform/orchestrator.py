"""Internal Orchestration Layer, separate from all five business Agents.

Current policy: explicit synchronous calls, copied branch inputs, an external
human-review boundary, and exceptions propagated without retries or recovery.

Extension boundaries (not implemented):
- conditional/event triggers: callers of run_to_review/run_from_posts;
- parallel work: the independent branches in run_from_posts;
- state/checkpoints: the input and returned ReviewPackage boundary;
- error policies: the individual Agent calls, before allowing dependent work.

No scheduler, state machine, async execution, or framework is introduced.
"""

from collections.abc import Sequence
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from .contracts import (
    CollectedPosts, EvidenceResult, HumanApproval, PublicationDraft, PublishedXPost,
    ReviewPackage, TextSummaryResult, TrendSnapshot, XTrendsJSON,
)
from .evidence_provider import EvidenceProvider
from .news_collector import NewsCollector
from .post_creator import PostCreator
from .review import require_approval
from .text_summarizer.adapter import TextSummarizer
from .video_summarizer import VideoSummarizer


class Orchestrator:
    """System control layer: compose Agents without implementing their work.

    Construction/imports never start tasks. run_to_review and run_from_posts
    stop at a ReviewPackage; only a separate publish call may proceed after
    human approval. Agents do not import or call this layer.
    """

    def __init__(
        self, news_collector: NewsCollector, evidence_provider: EvidenceProvider,
        text_summarizer: TextSummarizer, video_summarizer: VideoSummarizer,
        post_creator: PostCreator,
    ) -> None:
        self.news_collector = news_collector
        self.evidence_provider = evidence_provider
        self.text_summarizer = text_summarizer
        self.video_summarizer = video_summarizer
        self.post_creator = post_creator

    def run_to_review(
        self, trends: XTrendsJSON, *, observed_at: datetime, topic: str, as_of: str,
        history: Sequence[TrendSnapshot] = (), asset_root: Path | None = None,
    ) -> ReviewPackage:
        """Start from trends; future trigger policies belong at this boundary."""
        collected_posts = self.news_collector.run(
            deepcopy(trends), observed_at=observed_at, history=deepcopy(history),
        )
        return self.run_from_posts(collected_posts, topic=topic, as_of=as_of, asset_root=asset_root)

    def run_from_posts(
        self, collected_posts: CollectedPosts, *, topic: str, as_of: str,
        asset_root: Path | None = None,
    ) -> ReviewPackage:
        """Fan out raw inputs and join results; serial execution is only policy.

        Evidence and text have no data dependency on each other. Future
        concurrency can replace these calls without changing Agent contracts.
        Exceptions currently propagate, so failed work cannot reach publishing.
        """
        # Independent branches: both consume raw posts, neither consumes the
        # other's output. Execute synchronously for now. An unimplemented
        # Evidence Provider fails before a potentially billable LLM call.
        evidence = self.evidence_provider.run(deepcopy(collected_posts))
        text = self.text_summarizer.run(
            deepcopy(collected_posts), topic=topic, as_of=as_of, asset_root=asset_root,
        )
        return self.prepare_review(collected_posts, text=text, evidence=evidence)

    def prepare_review(
        self, collected_posts: CollectedPosts, *, text: TextSummaryResult,
        evidence: EvidenceResult,
    ) -> ReviewPackage:
        """Join separately produced branches; never approve or publish here."""
        if text.social_post_text is None:
            raise NotImplementedError("Orchestrator needs Social Post Text; that Text Summarizer capability is not implemented.")
        if not text.social_post_text.strip() or not text.voiceover_script.strip():
            raise ValueError("Social Post Text and Voiceover Script must not be blank.")
        video = self.video_summarizer.run(text.voiceover_script, deepcopy(collected_posts))
        draft = PublicationDraft(
            social_post_text=text.social_post_text,
            short_video=video,
            original_source_links=tuple(dict.fromkeys(source["url"] for source in evidence.original_sources)),
            supporting_evidence_links=tuple(dict.fromkeys(item["url"] for item in evidence.supporting_evidence)),
        )
        return ReviewPackage(draft=draft, text=deepcopy(text), evidence=deepcopy(evidence))

    def publish(self, review: ReviewPackage, approval: HumanApproval) -> PublishedXPost:
        """Separate, explicitly invoked step after external human review."""
        require_approval(review.draft, approval)
        return self.post_creator.run(review.draft, approval)
