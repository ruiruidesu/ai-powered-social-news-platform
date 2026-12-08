"""Agent 04 — Video Summarizer: interface only."""

from ..contracts import CollectedPosts, ShortVideo


class VideoSummarizer:
    """Turn voiceover and raw post/media data into a final short video.

    TTS, browser/computer capture, media matching, synchronization, composition
    and optional subtitles are future internal steps. Their intermediates are
    not separate public outputs. No media tools or dependencies are selected.
    """

    def run(self, voiceover_script: str, collected_posts: CollectedPosts) -> ShortVideo:
        raise NotImplementedError("Video Summarizer: video generation is not implemented.")
