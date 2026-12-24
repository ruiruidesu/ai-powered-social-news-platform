"""Publish an approved draft step by step, safely resumable after failures.

Steps: main post, then one reply per source link. Each step is recorded in a
JSON file before and after the irreversible click, so a rerun continues where
it stopped instead of starting over:

- pending -> work before the click (open page, type, upload) is retried freely;
- clicked -> Post was clicked but the result is unknown: never clicked again
  automatically; a person checks X and resolves it (resolve_posted/not_posted);
- done    -> the post URL was confirmed; skipped on reruns.

The browser itself is behind a small driver interface, so this logic is tested
without a browser and the Playwright driver can change with X's page layout.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from ..contracts import PublicationDraft, PublishedXPost


class DriverError(RuntimeError):
    """A browser step failed before anything was posted; safe to retry."""


class LoginRequired(RuntimeError):
    """The browser profile is not signed in to X."""


class PublishUncertain(RuntimeError):
    """Post was clicked but not confirmed; a person must check X before rerunning."""


class PostRefused(RuntimeError):
    """Post was clicked and X's own answer says it created nothing (e.g. a duplicate post)."""


class XDriver(Protocol):
    def ensure_logged_in(self) -> None: ...
    def prepare_post(self, text: str, media_path: str | None) -> None: ...
    def prepare_reply(self, post_url: str, text: str) -> None: ...
    def submit(self) -> None: ...
    def confirm_url(self, text: str, known_urls: tuple[str, ...] = ()) -> str | None: ...


URL_PATTERN = re.compile(r"https?://\S+")
STATUS_ID = re.compile(r"/status/(\d+)")


def x_weighted_length(text: str) -> int:
    """Approximate X's counting: URLs count 23, most CJK/emoji characters count 2."""
    text = unicodedata.normalize("NFC", text)
    total = 23 * len(URL_PATTERN.findall(text))
    for char in URL_PATTERN.sub("", text):
        point = ord(char)
        light = point <= 0x10FF or 0x2000 <= point <= 0x200D or 0x2010 <= point <= 0x201F or 0x2032 <= point <= 0x2037
        total += 1 if light else 2
    return total


def reply_texts(draft: PublicationDraft, max_replies: int = 3) -> list[str]:
    """One reply per source: original reporting first, then supporting evidence."""
    texts, seen = [], set()
    for label, links in (("Source", draft.original_source_links), ("Supporting evidence", draft.supporting_evidence_links)):
        for url in links:
            if url not in seen:
                seen.add(url)
                texts.append(f"{label}: {url}")
    return texts[:max_replies]


def file_sha256(path: str | None) -> str | None:
    if path is None:
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class Step:
    text: str
    status: str = "pending"  # pending | clicked | done
    url: str | None = None


@dataclass
class PublishRecord:
    fingerprint: str
    video_sha256: str | None
    main: Step
    replies: list[Step] = field(default_factory=list)
    updated_at: str = ""

    def steps(self) -> list[Step]:
        return [self.main, *self.replies]


class XWebPublisher:
    def __init__(
        self, driver_factory: Callable[[], AbstractContextManager[XDriver]], record_dir: str | Path, *,
        retries: int = 2, max_replies: int = 3, max_length: int = 280,
    ) -> None:
        self.driver_factory = driver_factory
        self.record_dir = Path(record_dir)
        self.retries = retries
        self.max_replies = max_replies
        self.max_length = max_length

    # ----- public entry points -------------------------------------------------
    def publish(self, draft: PublicationDraft) -> PublishedXPost:
        record = self._load_or_create(draft)
        uncertain = [step for step in record.steps() if step.status == "clicked"]
        if uncertain:
            raise PublishUncertain(self._uncertain_message(record, uncertain[0]))
        if all(step.status == "done" for step in record.steps()):
            return self._result(record)
        media = draft.short_video.file_path if draft.short_video else None
        with self.driver_factory() as driver:
            driver.ensure_logged_in()
            if record.main.status != "done":
                self._run_step(driver, record, record.main, lambda: driver.prepare_post(record.main.text, media))
            for reply in record.replies:
                if reply.status != "done":
                    self._run_step(driver, record, reply,
                                   lambda reply=reply: driver.prepare_reply(record.main.url, reply.text))
        return self._result(record)

    def rehearse(self, draft: PublicationDraft, hold: Callable[[], None]) -> None:
        """Demo mode: fill the post and upload media, never click Post, write no record."""
        self.check(draft)
        media = draft.short_video.file_path if draft.short_video else None
        with self.driver_factory() as driver:
            driver.ensure_logged_in()
            self._with_retries(lambda: driver.prepare_post(draft.social_post_text, media))
            hold()

    def check(self, draft: PublicationDraft) -> None:
        """Fail before opening a browser if X would refuse the content."""
        for text in [draft.social_post_text, *reply_texts(draft, self.max_replies)]:
            if not text.strip():
                raise ValueError("Post text must not be blank.")
            if x_weighted_length(text) > self.max_length:
                raise ValueError(f"Text is about {x_weighted_length(text)} characters by X's count; limit {self.max_length}.")
        if draft.short_video and not Path(draft.short_video.file_path).is_file():
            raise ValueError(f"Video file not found: {draft.short_video.file_path}")

    def resolve(self, draft: PublicationDraft, posted_url: str | None) -> None:
        """After checking X by hand: the uncertain step was posted (URL) or was not (None)."""
        record = self._load_or_create(draft)
        step = next((s for s in record.steps() if s.status == "clicked"), None)
        if step is None:
            raise ValueError("Nothing to resolve: no step is waiting for confirmation.")
        if posted_url is None:
            step.status = "pending"
        else:
            if not STATUS_ID.search(posted_url):
                raise ValueError("Expected a post URL containing /status/<id>.")
            step.status, step.url = "done", posted_url
        self._save(record)

    def record_path(self, draft: PublicationDraft) -> Path:
        return self.record_dir / f"{self._fingerprint(draft)[:16]}.json"

    # ----- internals -----------------------------------------------------------
    def _run_step(self, driver: XDriver, record: PublishRecord, step: Step, prepare: Callable[[], None]) -> None:
        self._with_retries(prepare)
        step.status = "clicked"  # saved BEFORE the irreversible click
        self._save(record)
        driver.submit()
        known = tuple(s.url for s in record.steps() if s.url)
        try:
            url = driver.confirm_url(step.text, known)
        except PostRefused:
            step.status = "pending"  # X said it created nothing, so a later run may try again
            self._save(record)
            raise
        if not url or not STATUS_ID.search(url) or url in known:
            raise PublishUncertain(self._uncertain_message(record, step))
        step.status, step.url = "done", url
        self._save(record)

    def _with_retries(self, action: Callable[[], None]) -> None:
        for attempt in range(self.retries + 1):
            try:
                action()
                return
            except DriverError:
                if attempt == self.retries:
                    raise

    def _fingerprint(self, draft: PublicationDraft) -> str:
        payload = {"text": draft.social_post_text,
                   "video": draft.short_video.file_path if draft.short_video else None,
                   "replies": reply_texts(draft, self.max_replies)}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()

    def _load_or_create(self, draft: PublicationDraft) -> PublishRecord:
        self.check(draft)
        video_hash = file_sha256(draft.short_video.file_path if draft.short_video else None)
        path = self.record_path(draft)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            record = PublishRecord(
                fingerprint=data["fingerprint"], video_sha256=data["video_sha256"],
                main=Step(**data["main"]), replies=[Step(**r) for r in data["replies"]],
                updated_at=data.get("updated_at", ""),
            )
            if record.video_sha256 != video_hash:
                raise ValueError("The video file changed since publishing started; review it again.")
            return record
        return PublishRecord(
            fingerprint=self._fingerprint(draft), video_sha256=video_hash,
            main=Step(draft.social_post_text), replies=[Step(t) for t in reply_texts(draft, self.max_replies)],
        )

    def _save(self, record: PublishRecord) -> None:
        record.updated_at = datetime.now(timezone.utc).isoformat()
        self.record_dir.mkdir(parents=True, exist_ok=True)
        path = self.record_dir / f"{record.fingerprint[:16]}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(record), ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)

    def _uncertain_message(self, record: PublishRecord, step: Step) -> str:
        which = "the main post" if step is record.main else f"reply {record.replies.index(step) + 1}"
        return (f"Post Creator clicked Post for {which} but could not confirm it. Check your X profile, then "
                f"rerun with --resolve-posted <post URL> if it is there, or --resolve-not-posted if it is not. "
                f"It will not be clicked again automatically.")

    @staticmethod
    def _result(record: PublishRecord) -> PublishedXPost:
        def post_id(url: str | None) -> str:
            match = STATUS_ID.search(url or "")
            if not match:
                raise PublishUncertain("A completed step has no valid post URL.")
            return match.group(1)
        return PublishedXPost(post_id=post_id(record.main.url), post_url=record.main.url,
                              source_reply_ids=tuple(post_id(step.url) for step in record.replies))
