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
        # Generated together with the voiceover, so this costs one full model call.
        return self.generate_voiceover(collected_posts, topic=topic, as_of=as_of).content.x_post.text

    def run(
        self, collected_posts: CollectedPosts, *, topic: str, as_of: str,
        asset_root: Path | None = None,
    ) -> TextSummaryResult:
        result = self.generate_voiceover(
            collected_posts, topic=topic, as_of=as_of, asset_root=asset_root,
        )
        # The X post is generated in the same call; the news brief is still not implemented.
        return TextSummaryResult(
            voiceover_script=result.content.voiceover_script,
            social_post_text=result.content.x_post.text,
            voiceover_details=result.model_dump(mode="json"),
        )
