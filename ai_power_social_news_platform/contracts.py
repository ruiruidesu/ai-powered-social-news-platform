"""Small shared data contracts used across the agents and workers.

X payloads stay raw dictionaries. TypedDict documents known keys without
rewriting data, dropping extension fields, or claiming to validate X's API.
"""

from dataclasses import dataclass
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


@dataclass(frozen=True)
class HumanApproval:
    """Explicit decision about one draft. Never constructed automatically.

    This record alone is not authentication; the studio rechecks the stored
    approval fingerprint and the video bytes before publishing.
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
