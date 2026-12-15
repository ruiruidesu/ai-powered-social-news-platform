"""A single reusable generation step, with no orchestration framework."""

import re
from datetime import datetime, timezone
from pathlib import Path

from .context_loader import build_context
from .input_loader import prepare_news
from .llm_client import GeminiLLMClient
from .schemas import (
    EditShot, GeneratedContent, NewsInput, PreparedNews, RunMetadata, SummarizerResult, TimedShot, VisualAsset,
)

WORD = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")
# Videos run 30 to 60 seconds at about 3 spoken words a second, so 90 to 180 words.
WORDS_PER_SECOND = 3.0
WORD_TARGET = (90, 180)
X_POST_MAX_CHARS = 280


def validate_content(content: GeneratedContent, news: NewsInput) -> None:
    evidence = {record.id for record in [*news.facts, *news.posts]}
    evidence.update(url for fact in news.facts for url in fact.source_urls)
    evidence.update(post.source_url for post in news.posts if post.source_url)
    visuals = evidence | {asset.id for asset in news.visual_assets if asset.availability != "missing"}
    visuals.update(asset.url for asset in news.visual_assets if asset.url and asset.availability != "missing")
    if not content.story_angle.strip() or not content.voiceover_script.strip():
        raise ValueError("Story angle and voiceover must not be blank.")
    if re.search(r"https?://|(?m:^#{1,6}\s)|\[(?:F|P)\d+\]|\b\d{1,2}:\d{2}\b", content.voiceover_script):
        raise ValueError("Voiceover must contain spoken words only, without URLs, headings, citations or timestamps.")
    for row in content.claim_source_map:
        if not row.claim.strip() or not set(row.source_refs) <= evidence:
            raise ValueError("Claim/source map contains a blank claim or an unknown source reference.")
    for beat in content.visual_plan:
        if not beat.spoken_text.strip() or beat.spoken_text not in content.voiceover_script:
            raise ValueError("Each visual beat must quote an exact nonempty span of the voiceover.")
        if not beat.suggestion.strip() or not set(beat.source_refs) <= visuals:
            raise ValueError("Visual plan contains a blank suggestion or an unknown/unavailable source reference.")
    post = content.x_post
    if len(post.text) > X_POST_MAX_CHARS or not post.text.strip():
        raise ValueError(f"X post must be 1-{X_POST_MAX_CHARS} characters (got {len(post.text)}).")
    if re.search(r"https?://|www\.", post.text):
        raise ValueError("X post must not contain URLs.")
    if not set(post.source_refs) <= evidence:
        raise ValueError("X post cites an unknown source reference.")
    # Edit script shots must be the voiceover itself, cut into consecutive spans in order.
    assets = {a.id: a for a in news.visual_assets
              if a.picked and a.availability != "missing" and a.kind in ("image", "video")}
    position, script = 0, content.voiceover_script
    for shot in content.edit_script:
        found = script.find(shot.voiceover, position)
        if not shot.voiceover.strip() or found < 0 or script[position:found].strip():
            raise ValueError("Edit script shots must cover the voiceover in order with exact, consecutive spans.")
        if not shot.visual.strip() or not set(shot.source_refs) <= visuals:
            raise ValueError("Edit script contains a blank visual or an unknown/unavailable source reference.")
        check_shot_assets(shot, assets)
        position = found + len(shot.voiceover)
    if script[position:].strip():
        raise ValueError("Edit script shots stop before the end of the voiceover.")


def check_shot_assets(shot: EditShot, assets: dict[str, VisualAsset]) -> None:
    """With assets picked by the editor, every shot shows one (nothing generated), and a video shot names its seconds."""
    if not assets:
        return
    shown = [ref for ref in shot.source_refs if ref in assets]
    if not shown:
        raise ValueError("Every edit script shot must show one of the supplied visual assets.")
    videos = [ref for ref in shown if assets[ref].kind == "video"]
    clip = shot.clip
    if not videos:
        if clip is not None:
            raise ValueError("A shot's clip must name a video asset the shot shows.")
        return
    if clip is None or clip.asset not in videos:
        raise ValueError("A shot that shows a video must give the clip (which seconds of that video).")
    video = assets[clip.asset]
    length = video.duration_s or max((seg.end_s for seg in video.segments), default=None)
    if clip.start_s < 0 or clip.end_s - clip.start_s < 0.5 or (length is not None and clip.end_s > length + 0.5):
        raise ValueError(f"Clip {clip.asset} {clip.start_s}-{clip.end_s} s is outside the video or too short.")


def estimate_timeline(content: GeneratedContent) -> list[TimedShot]:
    """Shot timing estimated from word counts; the real audio decides the final cut."""
    shots, elapsed = [], 0.0
    for shot in content.edit_script:
        duration = len(WORD.findall(shot.voiceover)) / WORDS_PER_SECOND
        shots.append(TimedShot(**shot.model_dump(), start_s=round(elapsed, 1), end_s=round(elapsed + duration, 1)))
        elapsed += duration
    return shots


class TextSummarizerAgent:
    def __init__(self, llm_client: GeminiLLMClient, *, context_root: Path | None = None):
        self.llm_client = llm_client
        self.context_root = context_root

    def run(self, news_input: NewsInput | dict | PreparedNews) -> SummarizerResult:
        # Copy at the boundary so neither caller mutation nor consecutive runs share state.
        if isinstance(news_input, PreparedNews):
            prepared = PreparedNews.model_validate(news_input.model_dump(mode="json"))
        else:
            prepared = prepare_news(news_input)
        ids = {item.id for item in [*prepared.news.facts, *prepared.news.posts, *prepared.news.visual_assets]}
        if ids != set(prepared.provenance.source_index):
            raise ValueError("Prepared input has an inconsistent source index.")
        context = build_context(prepared.news, self.context_root)
        reply = self.llm_client.generate(context)
        content = GeneratedContent.model_validate(reply.content.model_dump(mode="json"))
        validate_content(content, prepared.news)
        words = WORD.findall(content.voiceover_script)
        return SummarizerResult(
            content=content, video_edit_script=estimate_timeline(content),
            input=prepared.news, provenance=prepared.provenance,
            metadata=RunMetadata(
                model=reply.model, response_id=reply.response_id,
                generated_at=datetime.now(timezone.utc), context_sha256=context.hashes,
                word_count=len(words), word_count_in_target=WORD_TARGET[0] <= len(words) <= WORD_TARGET[1],
            ),
        )
