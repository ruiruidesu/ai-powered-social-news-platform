"""Agent 03 — Text Summarizer: adapt the existing implementation unchanged."""

from pathlib import Path

from ..contracts import CollectedPosts, TextSummaryResult
from .agent import TextSummarizerAgent
from .input_loader import prepare_news
from .schemas import SummarizerResult


class TextSummarizer:
    """Expose the system contract while keeping the standalone Agent intact."""

    def __init__(self, voiceover_agent: TextSummarizerAgent) -> None:
        self.voiceover_agent = voiceover_agent

    def generate_voiceover(
        self, collected_posts: CollectedPosts, *, topic: str, as_of: str,
        asset_root: Path | None = None,
    ) -> SummarizerResult:
        # topic/as_of are invocation metadata, never injected into raw X JSON.
        prepared = prepare_news(collected_posts, topic=topic, as_of=as_of, asset_root=asset_root)
        return self.voiceover_agent.run(prepared)

    def generate_news_brief(
        self, collected_posts: CollectedPosts, *, topic: str, as_of: str,
    ) -> str:
        raise NotImplementedError("Text Summarizer: News Brief generation is not implemented.")

    def generate_social_post_text(
        self, collected_posts: CollectedPosts, *, topic: str, as_of: str,
    ) -> str:
        raise NotImplementedError("Text Summarizer: Social Post Text generation is not implemented.")

    def run(
        self, collected_posts: CollectedPosts, *, topic: str, as_of: str,
        asset_root: Path | None = None,
    ) -> TextSummaryResult:
        result = self.generate_voiceover(
            collected_posts, topic=topic, as_of=as_of, asset_root=asset_root,
        )
        # Do not invent a brief or relabel the voiceover as a social post.
        return TextSummaryResult(
            voiceover_script=result.content.voiceover_script,
            voiceover_details=result.model_dump(mode="json"),
        )
