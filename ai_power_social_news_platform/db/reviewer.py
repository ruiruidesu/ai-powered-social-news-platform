"""What the person does in the frontend, as database operations (reviewer role).

Every human decision also writes an editorial_decisions row with what was
shown at that moment, so later automation can be measured against it.
"""

import json
import re
from datetime import datetime, timezone
from typing import Any

from psycopg.types.json import Json

from ..evidence_provider.gemini_verifier import verification_passes
from ..news_collector.scoring import find_protagonists
from ..news_collector.spike_detector import normalize_trend_name
from .database import Conflict, Database, NotFound

SELECT_REASONS = ("on_scene", "local_outlet", "official_source", "eyewitness", "other")
SKIP_REASONS = ("venting", "duplicate", "nothing_new", "suspicious_media", "off_topic", "other")
IGNORE_REASONS = ("not_news", "entertainment", "unclear", "duplicate", "other")
TRENDS_INTERVALS = (15, 30, 60)  # minutes; matches the CHECK on desk_settings
HANDLE = re.compile(r"[A-Za-z0-9_]{1,15}")
RETRY_WRITING = "writing retried"  # the writer keeps the verified facts when it sees this note


class ReviewerStore:
    def __init__(self, db: Database, reviewer: str, *, daily_budget_usd: float = 5.0,
                 story_read_cap: int = 150, expand_results: int = 20) -> None:
        if not reviewer.strip():
            raise ValueError("Reviewer name is required.")
        self.db = db
        self.reviewer = reviewer
        # Shown in the frontend and checked before queueing; the collector enforces them again.
        self.daily_budget_usd = daily_budget_usd
        self.story_read_cap = story_read_cap
        self.expand_results = expand_results

    # ----- Today ---------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        with self.db.session() as s:
            row = s.one("Q33_summary")
            row.update(s.one("Q31_trends_state"))
        row["daily_budget_usd"] = self.daily_budget_usd
        return row

    def trends(self) -> list[dict[str, Any]]:
        with self.db.session() as s:
            rows = s.all("Q21_trends_page")
            history = s.all("Q25_trend_history", keys=[normalize_trend_name(r["trend_name"]) for r in rows]) if rows else []
        series: dict[str, list[dict[str, Any]]] = {}
        for h in history:
            series.setdefault(h["trend_key"], []).append(
                {"at": h["observed_at"], "tweet_count": h["tweet_count"], "rank": h["rank"]})
        for r in rows:
            r["history"] = series.get(normalize_trend_name(r["trend_name"]), [])
        return rows

    def decided_trends(self) -> list[dict[str, Any]]:
        with self.db.session() as s:
            return s.all("Q34_decided_trends")

    def open_trend(self, trigger_id: int) -> int:
        with self.db.session() as s:
            trigger = s.one("Q37_trigger", trigger_id=trigger_id)
            if trigger is None:
                raise NotFound(f"Trend {trigger_id} not found.")
            story = s.one("Q03_open_or_join_story", topic_key=trigger["trend_key"],
                          title=trigger["trend_name"], origin="trend")
            self._decide(s, "open_story", story_id=story["id"], trigger_id=trigger_id,
                         shown={"score": trigger["score"], "signals": trigger["signals"]})
            return story["id"]

    def ignore_trend(self, trigger_id: int, reason: str, note: str | None = None) -> None:
        if reason not in IGNORE_REASONS:
            raise Conflict(f"Unknown reason {reason!r}.")
        with self.db.session() as s:
            trigger = s.one("Q37_trigger", trigger_id=trigger_id)
            if trigger is None:
                raise NotFound(f"Trend {trigger_id} not found.")
            self._decide(s, "ignore_trend", trigger_id=trigger_id, reason_tag=reason, note=note,
                         shown={"score": trigger["score"], "signals": trigger["signals"]})

    def open_keyword(self, keyword: str) -> int:
        keyword = " ".join(keyword.split())
        if not 2 <= len(keyword) <= 80:
            raise Conflict("Keyword must be 2 to 80 characters.")
        with self.db.session() as s:
            story = s.one("Q03_open_or_join_story", topic_key=normalize_trend_name(keyword),
                          title=keyword, origin="manual")
            self._decide(s, "open_story", story_id=story["id"], shown={"keyword": keyword})
            return story["id"]

    def request_trends_refresh(self) -> bool:
        """Queue a Trends pull unless one is already waiting. True if queued now."""
        with self.db.session() as s:
            if s.one("Q31_trends_state")["pending"]:
                return False
            s.sql("INSERT INTO stage_runs (stage) VALUES ('trends')")
            return True

    def set_trends_interval(self, minutes: int) -> int:
        """How often Trends are pulled; the orchestrator reads it on its next tick."""
        if minutes not in TRENDS_INTERVALS:
            raise Conflict(f"Interval must be one of {', '.join(map(str, TRENDS_INTERVALS))} minutes.")
        with self.db.session() as s:
            return s.one("Q46_set_trends_interval", minutes=minutes, by=self.reviewer)["trends_interval_minutes"]

    # ----- Pick posts ----------------------------------------------------------
    def story(self, story_id: int) -> dict[str, Any]:
        with self.db.session() as s:
            row = s.one("Q32_story_detail", story_id=story_id)
        if row is None:
            raise NotFound(f"Story {story_id} not found.")
        row["read_cap"] = self.story_read_cap
        return row

    def protagonists(self, story_id: int) -> dict[str, Any]:
        """Names counted across everything collected for the story, and the searches asked for so far."""
        story = self.story(story_id)
        with self.db.session() as s:
            responses = [json.loads(r["response"]) for r in s.all("Q52_story_collections", story_id=story_id)]
            expands = s.all("Q53_story_expands", story_id=story_id)
        posts, users = [], []
        for r in responses:
            includes = r.get("includes") or {}
            posts += [p for p in r.get("data", []) + includes.get("tweets", []) if isinstance(p, dict)]
            users += [u for u in includes.get("users", []) if isinstance(u, dict)]
        latest: dict[str, dict[str, Any]] = {}
        for e in expands:  # the newest run per handle tells the state
            latest[(e["handle"] or "").lower()] = e
        found = []
        for p in find_protagonists(posts, users, story["title"]):
            run = latest.get((p.handle or "").lower())
            found.append({"name": p.name, "posts": p.posts, "handle": p.handle, "handle_source": p.handle_source,
                          "search": run["status"] if run else None, "error": run["error"] if run else None})
        return {"candidates": found, "reads": story["reads"], "read_cap": self.story_read_cap,
                "cost_reads": self.expand_results}

    def search_protagonist(self, story_id: int, handle: str) -> bool:
        """Queue a search of one protagonist's posts. True if queued now, False if one is already running."""
        if not HANDLE.fullmatch(handle):
            raise Conflict("That is not an X username (letters, digits and _, at most 15).")
        story = self.story(story_id)
        if story["status"] != "awaiting_selection":
            raise Conflict(f"Protagonists can only be searched while picking posts (now {story['status']}).")
        if story["reads"] + self.expand_results > self.story_read_cap:
            raise Conflict(f"This story has used {story['reads']} of its {self.story_read_cap} post reads.")
        with self.db.session() as s:
            return s.one("Q51_enqueue_expand", story_id=story_id, params=Json({"from": handle})) is not None

    def posts(self, story_id: int) -> list[dict[str, Any]]:
        self.story(story_id)
        with self.db.session() as s:
            return s.all("Q22_selection_page", story_id=story_id)

    def set_selection(self, story_id: int, x_post_id: str, selection: str,
                      reason: str | None = None, note: str | None = None) -> None:
        kinds = {"selected": "select_post", "rejected": "reject_post", "pending": "reset_post"}
        if selection not in kinds:
            raise Conflict(f"Unknown selection {selection!r}.")
        allowed = {"selected": SELECT_REASONS, "rejected": SKIP_REASONS, "pending": ()}[selection]
        if reason is not None and reason not in allowed:
            raise Conflict(f"Reason {reason!r} does not fit {selection!r}.")
        with self.db.session() as s:
            status = s.sql("SELECT status FROM stories WHERE id = %(id)s", id=story_id)
            if not status:
                raise NotFound(f"Story {story_id} not found.")
            if status[0]["status"] != "awaiting_selection":
                raise Conflict(f"Posts can only be picked while the story is awaiting selection (now {status[0]['status']}).")
            row = s.one("Q35_set_selection", story_id=story_id, x_post_id=x_post_id, selection=selection, by=self.reviewer)
            if row is None:
                raise NotFound(f"Post {x_post_id} is not a candidate of story {story_id}.")
            self._decide(s, kinds[selection], story_id=story_id, x_post_id=x_post_id, reason_tag=reason,
                         note=note, shown={k: row[k] for k in ("rank", "engagement", "score", "flags", "source")})

    def submit_selection(self, story_id: int, note: str | None = None) -> None:
        with self.db.session() as s:
            s.sql("SELECT set_story_status(%(id)s, 'verifying', %(by)s, %(note)s)",
                  id=story_id, by=self.reviewer, note=note)

    def abandon(self, story_id: int, reason: str | None = None) -> None:
        with self.db.session() as s:
            s.sql("SELECT set_story_status(%(id)s, 'abandoned', %(by)s, %(note)s)",
                  id=story_id, by=self.reviewer, note=reason)
            self._decide(s, "abandon", story_id=story_id, note=reason, shown={})

    # ----- Verify and write ----------------------------------------------------
    def verification(self, story_id: int) -> dict[str, Any]:
        """The newest verify run and the claims it checked, with verdicts and evidence."""
        self.story(story_id)
        with self.db.session() as s:
            run = s.one("Q67_latest_run", story_id=story_id, stage="verify")
            claims = s.all("Q62_latest_verification", story_id=story_id)
        tally = {v: sum(c["verdict"] == v for c in claims) for v in ("supported", "refuted", "not_enough_info")}
        return {"run": run, "claims": claims, "counts": tally,
                "passes": verification_passes(tally["supported"], tally["refuted"], tally["not_enough_info"])}

    def drafts(self, story_id: int) -> dict[str, Any]:
        """The newest write run and its artifacts by kind."""
        self.story(story_id)
        with self.db.session() as s:
            run = s.one("Q67_latest_run", story_id=story_id, stage="write")
            rows = s.all("Q64_latest_drafts", story_id=story_id)
            entry = s.one("Q68_writing_entry", story_id=story_id) or {}
            checked = sum(s.one("Q69_verification_counts", story_id=story_id).values())
        skipped = (entry.get("from_status") in ("awaiting_selection", "verifying", "failed")
                   and entry.get("note") != RETRY_WRITING) or not checked   # the writer's rule
        return {"run": run, "artifacts": {r["kind"]: r["content"] for r in rows},
                "created_at": rows[0]["created_at"] if rows else None, "model": rows[0]["model"] if rows else None,
                "verification_skipped": bool(entry) and skipped}

    def skip_verification(self, story_id: int, note: str | None = None) -> None:
        """Send the picked posts straight to the writer, without (or instead of) web verification."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status not in ("awaiting_selection", "verifying", "failed"):
                raise Conflict(f"Verification can only be skipped before or during it, or after it failed (now {status}).")
            s.sql("SELECT set_story_status(%(id)s, 'writing', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=note or "verification skipped")
            self._decide(s, "skip_verification", story_id=story_id, note=note, shown={"status": status})

    def continue_writing(self, story_id: int, note: str | None = None) -> None:
        """After reading the verdicts of a stopped story: write anyway, from the supported facts."""
        counts = self.verification(story_id)["counts"]
        with self.db.session() as s:
            s.sql("SELECT set_story_status(%(id)s, 'writing', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=note or "continued after reading the verdicts")
            self._decide(s, "continue_writing", story_id=story_id, note=note, shown=counts)

    def retry_writing(self, story_id: int) -> None:
        """After the write job died: write again from the same input (verified facts kept)."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status != "failed":
                raise Conflict(f"Only a failed story can be retried (now {status}).")
            s.sql("SELECT set_story_status(%(id)s, 'writing', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=RETRY_WRITING)
            self._decide(s, "continue_writing", story_id=story_id, note=RETRY_WRITING, shown={"status": status})

    def retry_verification(self, story_id: int) -> None:
        with self.db.session() as s:
            status = self._status(s, story_id)
            s.sql("SELECT set_story_status(%(id)s, 'verifying', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note="verification retried")
            self._decide(s, "retry_verification", story_id=story_id, shown={"status": status})

    def request_changes(self, story_id: int, note: str | None = None) -> None:
        """Send the drafts back for a rewrite; the note goes to the writer model."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status != "in_review":
                raise Conflict(f"Only drafts waiting for review can be sent back (now {status}).")
            s.sql("SELECT set_story_status(%(id)s, 'changes_requested', %(by)s, %(note)s)", id=story_id,
                  by=self.reviewer, note=note or "rewrite requested")
            self._decide(s, "request_changes", story_id=story_id, note=note, shown={"status": status})

    # ----- Assets --------------------------------------------------------------
    def assets(self, story_id: int) -> list[dict[str, Any]]:
        self.story(story_id)
        with self.db.session() as s:
            rows = s.all("Q73_story_assets", story_id=story_id)
        return [{**r, "file_url": f"/api/assets/{r['id']}/file" if r["status"] == "ok" else None} for r in rows]

    def asset(self, asset_id: int) -> dict[str, Any]:
        with self.db.session() as s:
            row = s.one("Q74_asset", asset_id=asset_id)
        if row is None or row["status"] != "ok":
            raise NotFound(f"Asset {asset_id} not found.")
        return row

    def add_upload(self, story_id: int, *, filename: str, mime: str, path: str, sha256: str, size: int) -> int | None:
        """Record a file the person uploaded. Returns its id, or None if this story already has the same file."""
        self.story(story_id)
        name = re.sub(r"[\x00-\x1f]", "", filename).strip()[:200] or "upload"
        with self.db.session() as s:
            row = s.one("Q75_insert_upload", story_id=story_id, attribution=f"uploaded by {self.reviewer}",
                        description=f"Uploaded file “{name}”", path=path, mime=mime, bytes=size, sha256=sha256,
                        created_by=self.reviewer)
        return row["id"] if row else None

    # ----- Pipeline ------------------------------------------------------------
    def board(self) -> list[dict[str, Any]]:
        with self.db.session() as s:
            return s.all("Q23_board")

    # ----- helpers -------------------------------------------------------------
    @staticmethod
    def _status(s, story_id: int) -> str:
        rows = s.sql("SELECT status::text AS status FROM stories WHERE id = %(id)s", id=story_id)
        if not rows:
            raise NotFound(f"Story {story_id} not found.")
        return rows[0]["status"]

    def _decide(self, s, kind: str, *, story_id: int | None = None, trigger_id: int | None = None,
                x_post_id: str | None = None, reason_tag: str | None = None, note: str | None = None,
                shown: dict[str, Any]) -> None:
        shown = {**shown, "at": datetime.now(timezone.utc).isoformat()}
        s.one("Q36_insert_decision", kind=kind, story_id=story_id, trigger_id=trigger_id, x_post_id=x_post_id,
              reason_tag=reason_tag, note=note, shown=Json(shown, dumps=_dumps), by=self.reviewer)


def _dumps(value: Any) -> str:
    import json
    return json.dumps(value, default=str)
