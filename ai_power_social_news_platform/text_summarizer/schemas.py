"""Current module contracts; no dependencies on other business modules."""

from datetime import date, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


Text = Annotated[str, Field(min_length=1)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]


def check_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc or any(c.isspace() for c in value):
        raise ValueError("Source URLs must be absolute HTTP(S) URLs.")
    return value


class Fact(Contract):
    id: Identifier
    text: Text
    source_urls: list[str] = Field(min_length=1)

    @field_validator("source_urls")
    @classmethod
    def valid_urls(cls, values: list[str]) -> list[str]:
        return [check_url(value) for value in values]


class Post(Contract):
    id: Identifier
    text: Text
    original_id: str | None = None
    author: str | None = None
    created_at: str | None = None
    lang: str | None = None
    source_url: str | None = None
    url_origin: Literal["provided", "constructed", "missing"] = "missing"
    metadata: dict[str, JsonValue] = Field(default_factory=dict)

    @field_validator("source_url")
    @classmethod
    def valid_url(cls, value: str | None) -> str | None:
        return check_url(value) if value is not None else None


class VideoSegment(Contract):
    """A stretch of a video and what is on screen (and said) in it, as the AI saw it."""
    start_s: float = Field(ge=0)
    end_s: float = Field(gt=0)
    shows: Text
    speech: str | None = None


class VisualAsset(Contract):
    id: Identifier
    kind: Literal["image", "video", "source"]
    source_refs: list[Identifier] = Field(default_factory=list)
    local_path: str | None = None
    url: str | None = None
    description: str | None = None
    availability: Literal["available", "missing", "unverified"] = "unverified"
    # Picked by the editor for this video: then every shot shows a picked asset and a video shot gives its clip.
    picked: bool = False
    duration_s: float | None = Field(default=None, gt=0)    # videos
    segments: list[VideoSegment] = Field(default_factory=list)   # videos the AI watched

    @field_validator("url")
    @classmethod
    def valid_url(cls, value: str | None) -> str | None:
        return check_url(value) if value is not None else None


class NewsInput(Contract):
    topic: Text
    as_of: str
    facts: list[Fact] = Field(default_factory=list)
    posts: list[Post] = Field(default_factory=list)
    visual_assets: list[VisualAsset] = Field(default_factory=list)
    source_notes: list[str] = Field(default_factory=list)

    @field_validator("as_of")
    @classmethod
    def valid_as_of(cls, value: str) -> str:
        if len(value) == 10:
            date.fromisoformat(value)
        else:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                raise ValueError("as_of must be an ISO date or timezone-aware datetime.")
        return value

    @model_validator(mode="after")
    def valid_news(self) -> "NewsInput":
        if not self.topic.strip() or not (self.facts or self.posts):
            raise ValueError("A nonempty topic and at least one fact or post are required.")
        records = [*self.facts, *self.posts, *self.visual_assets]
        ids = [record.id for record in records]
        if len(ids) != len(set(ids)):
            raise ValueError("Fact, post and asset IDs must be globally unique within one input.")
        if any(not item.text.strip() for item in [*self.facts, *self.posts]):
            raise ValueError("Fact and post text must not be blank.")
        evidence_ids = {item.id for item in [*self.facts, *self.posts]}
        for asset in self.visual_assets:
            if not set(asset.source_refs) <= evidence_ids:
                raise ValueError("Visual asset references must point to input facts or posts.")
        return self


class SourceRecord(Contract):
    raw_pointer: str
    original_id: str | None = None
    urls: list[str] = Field(default_factory=list)


class Provenance(Contract):
    input_sha256: str
    raw_input: dict[str, JsonValue]
    source_index: dict[str, SourceRecord]
    input_file: str | None = None
    file_sha256: str | None = None


class PreparedNews(Contract):
    news: NewsInput
    provenance: Provenance


class ClaimSource(Contract):
    claim: Text
    source_refs: list[Text] = Field(min_length=1)


class VisualBeat(Contract):
    spoken_text: Text
    suggestion: Text
    source_refs: list[Text]


class XPost(Contract):
    text: Text
    source_refs: list[Text] = Field(min_length=1)


class Clip(Contract):
    """The seconds of a video asset a shot uses."""
    asset: Text
    start_s: float
    end_s: float


class EditShot(Contract):
    voiceover: Text
    visual: Text
    on_screen_text: str
    transition: Text
    source_refs: list[Text]
    clip: Clip | None = None


class GeneratedContent(Contract):
    story_angle: Text
    voiceover_script: Text
    claim_source_map: list[ClaimSource] = Field(min_length=1)
    visual_plan: list[VisualBeat] = Field(min_length=4, max_length=6)
    x_post: XPost
    edit_script: list[EditShot] = Field(min_length=4, max_length=12)


class TimedShot(EditShot):
    # Estimated from word count, not measured: real timing comes from the recorded or synthesized audio.
    start_s: float
    end_s: float


class RunMetadata(Contract):
    model: str
    response_id: str
    generated_at: datetime
    context_sha256: dict[str, str]
    word_count: int
    word_count_in_target: bool
    # Not a duration guarantee: only actual speech can establish that.
    audio_duration_verified: bool = False
    requires_human_review: bool = True


class SummarizerResult(Contract):
    content: GeneratedContent
    video_edit_script: list[TimedShot]
    input: NewsInput
    provenance: Provenance
    metadata: RunMetadata
