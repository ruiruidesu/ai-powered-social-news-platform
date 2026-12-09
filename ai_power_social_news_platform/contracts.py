"""Small shared contracts for the five Agents; no business implementations.

X payloads stay raw dictionaries. TypedDict documents known keys without
rewriting data, dropping extension fields, or claiming to validate X's API.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, NotRequired, TypeAlias, TypedDict


JSONRecord: TypeAlias = dict[str, Any]
XTrendsJSON: TypeAlias = JSONRecord | list[JSONRecord]


class CollectedPosts(TypedDict):
    """Raw X post response; IDs may be null in manually prepared samples."""

    data: list[JSONRecord]
    includes: NotRequired[JSONRecord]
    meta: NotRequired[JSONRecord]


@dataclass(frozen=True)
class TrendSnapshot:
    """Observation time is separate from the unmodified trends payload."""

    observed_at: datetime
    trends: XTrendsJSON


class VerifiedClaim(TypedDict):
    id: str
    text: str
    evidence_ids: list[str]
    post_ids: NotRequired[list[str]]


class SupportingEvidence(TypedDict):
    id: str
    url: str
    excerpt: NotRequired[str]


class OriginalSource(TypedDict):
    url: str
    publisher: NotRequired[str]
    published_at: NotRequired[str]
    earliest_traceable: NotRequired[bool]


@dataclass
class EvidenceResult:
    """Only a future implementation can populate these research results."""

    verified_claims: list[VerifiedClaim]
    supporting_evidence: list[SupportingEvidence]
    original_sources: list[OriginalSource]


@dataclass
class TextSummaryResult:
    """None explicitly means the requested text capability is not implemented."""

    voiceover_script: str
    news_brief: str | None = None
    social_post_text: str | None = None
    # Preserve the full existing result without coupling other Agents to its model.
    voiceover_details: JSONRecord = field(default_factory=dict)


@dataclass(frozen=True)
class ShortVideo:
    """Reference to the final video only, not audio/screenshots/subtitles."""

    file_path: str


@dataclass(frozen=True)
class PublicationDraft:
    """The exact audience-facing content and source replies to be reviewed."""

    social_post_text: str
    short_video: ShortVideo | None  # None: text-only post (allowed for testing before video exists)
    original_source_links: tuple[str, ...]
    supporting_evidence_links: tuple[str, ...] = ()


@dataclass
class ReviewPackage:
    """Input to an external human-review step, not a sixth Agent."""

    draft: PublicationDraft
    text: TextSummaryResult
    evidence: EvidenceResult


@dataclass(frozen=True)
class HumanApproval:
    """Explicit decision about one draft. Never constructed by the pipeline.

    A future review UI must establish reviewer identity. This record alone is
    not authentication, and media bytes must be rechecked before real publishing.
    """

    approved: bool
    reviewed_draft: PublicationDraft
    reviewer: str


@dataclass(frozen=True)
class PublishedXPost:
    """Actual API receipt; placeholders must not fabricate a success result."""

    post_id: str
    post_url: str
    source_reply_ids: tuple[str, ...] = ()
