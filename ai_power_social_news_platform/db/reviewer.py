"""What the person does in the frontend, as database operations (reviewer role).

Every human decision also writes an editorial_decisions row with what was
shown at that moment, so later automation can be measured against it.
"""

import hashlib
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

    def set_trends_paused(self, paused: bool) -> bool:
        """Stop or restart the automatic Trends pull; the orchestrator reads it on its next tick."""
        with self.db.session() as s:
            return s.one("Q100_set_trends_paused", paused=bool(paused), by=self.reviewer)["trends_paused"]

    def set_trends_interval(self, minutes: int) -> int:
        """How often Trends are pulled (and resume if paused); the orchestrator reads it on its next tick."""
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
            picks = self._picks(s, story_id)
            s.sql("SELECT set_story_status(%(id)s, 'writing', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=note or "verification skipped")
            self._decide(s, "skip_verification", story_id=story_id, note=note, shown={"status": status, "assets": picks})

    def continue_writing(self, story_id: int, note: str | None = None) -> None:
        """After reading the verdicts of a stopped story: write anyway, from the supported facts."""
        counts = self.verification(story_id)["counts"]
        with self.db.session() as s:
            picks = self._picks(s, story_id)
            s.sql("SELECT set_story_status(%(id)s, 'writing', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=note or "continued after reading the verdicts")
            self._decide(s, "continue_writing", story_id=story_id, note=note, shown={**counts, "assets": picks})

    def retry_writing(self, story_id: int) -> None:
        """After the write job died: write again from the same input (verified facts kept)."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status != "failed":
                raise Conflict(f"Only a failed story can be retried (now {status}).")
            self._picks(s, story_id)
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
            if status not in ("written", "in_review"):
                raise Conflict(f"Only finished drafts can be sent back for a rewrite (now {status}).")
            picks = self._picks(s, story_id)
            s.sql("SELECT set_story_status(%(id)s, 'changes_requested', %(by)s, %(note)s)", id=story_id,
                  by=self.reviewer, note=note or "rewrite requested")
            self._decide(s, "request_changes", story_id=story_id, note=note, shown={"status": status, "assets": picks})

    def start_creation(self, story_id: int, note: str | None = None) -> None:
        """The editor confirms the script: creation (the video step) starts from these drafts."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status != "written":
                raise Conflict(f"Creation starts from a finished script (now {status}).")
            drafts = s.all("Q64_latest_drafts", story_id=story_id)
            if not drafts:
                raise Conflict("There are no drafts to create from yet.")
            # What was confirmed, exactly: the artifacts and a hash of each.
            shown = {"artifacts": {d["kind"]: {"id": d["id"], "sha256": hashlib.sha256(
                json.dumps(d["content"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()} for d in drafts},
                     "write_run": drafts[0]["run_id"]}
            s.sql("SELECT set_story_status(%(id)s, 'rendering', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=note or "script confirmed: start creation")
            self._decide(s, "start_creation", story_id=story_id, note=note, shown=shown)

    def back_to_script(self, story_id: int) -> None:
        """Leave the video step and return to the confirmed-script gate (to rewrite or confirm again)."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status != "rendering":
                raise Conflict(f"Only a story in the video step can go back to its script (now {status}).")
            s.sql("SELECT set_story_status(%(id)s, 'written', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note="back to the script")
            self._decide(s, "back_to_script", story_id=story_id, shown={"status": status})

    # ----- The video and publishing --------------------------------------------
    def studio(self, story_id: int) -> dict[str, Any]:
        """The video step and publishing: the render job's progress, the video, what was posted."""
        self.story(story_id)
        with self.db.session() as s:
            render = s.one("Q67_latest_run", story_id=story_id, stage="render")
            publish = s.one("Q67_latest_run", story_id=story_id, stage="publish")
            video = s.one("Q87_latest_video", story_id=story_id)
            posted = s.all("Q92_story_publications", story_id=story_id)
        if video:
            video = {**video, "file_url": f"/api/stories/{story_id}/video/{video['id']}"}
        return {"render": render, "publish": publish, "video": video, "publications": posted}

    def video_file(self, story_id: int, artifact_id: int) -> str:
        with self.db.session() as s:
            video = s.one("Q87_latest_video", story_id=story_id)
        if video is None or video["id"] != artifact_id:
            raise NotFound("No such video.")
        return video["file_path"]

    def approve_publish(self, story_id: int, note: str | None = None) -> None:
        """The person watched the video and approves posting it, with the X post and its source replies."""
        from ..workers.studio import draft_fingerprint, supporting_links

        with self.db.session() as s:
            status = self._status(s, story_id)
            if status != "in_review":
                raise Conflict(f"Only a finished video in final review can be published (now {status}).")
            video = s.one("Q87_latest_video", story_id=story_id)
            drafts = {d["kind"]: d for d in s.all("Q64_latest_drafts", story_id=story_id)}
            post = drafts.get("social_post")
            if video is None or post is None:
                raise Conflict("There is no video or X post to publish.")
            links = supporting_links(s.all("Q62_latest_verification", story_id=story_id))
            draft_sha = draft_fingerprint(post["content"]["text"], video["file_sha256"], [l["url"] for l in links])
            approval = s.one("Q88_insert_approval", story_id=story_id, reviewer=self.reviewer, draft_sha256=draft_sha,
                             video_sha256=video["file_sha256"], note=note)["id"]
            for artifact in (post["id"], video["id"]):
                s.all("Q89_insert_approval_artifact", approval_id=approval, artifact_id=artifact)
            s.sql("SELECT set_story_status(%(id)s, 'approved', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=note or "approved for publishing")
            self._decide(s, "approve", story_id=story_id, note=note, shown={
                "approval_id": approval, "post": post["content"]["text"], "video": video["id"],
                "video_sha256": video["file_sha256"], "replies": [l["url"] for l in links]})

    def render_again(self, story_id: int, note: str | None = None) -> None:
        """Back to the video step from final review: the form is filled again for a new Generate."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status != "in_review":
                raise Conflict(f"Only a video in final review can be made again (now {status}).")
            s.sql("SELECT set_story_status(%(id)s, 'rendering', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=note or "make the video again")
            self._decide(s, "render_again", story_id=story_id, note=note, shown={"status": status})

    def keep_previous_video(self, story_id: int, note: str | None = None) -> None:
        """Back to final review from the video step with the video as it was (a regeneration in Dreamina
        failed or isn't wanted, or the new form isn't needed after all)."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status != "rendering":
                raise Conflict(f"Only a story in the video step can go back to its previous video (now {status}).")
            video = s.one("Q87_latest_video", story_id=story_id)
            if video is None:
                raise Conflict("There is no previous video to go back to.")
            s.sql("SELECT set_story_status(%(id)s, 'in_review', %(by)s, %(note)s)", id=story_id, by=self.reviewer,
                  note=note or "use the previous video")
            self._decide(s, "keep_previous_video", story_id=story_id, note=note,
                         shown={"status": status, "video_sha256": video["file_sha256"]})

    # ----- Assets --------------------------------------------------------------
    def assets(self, story_id: int) -> list[dict[str, Any]]:
        self.story(story_id)
        with self.db.session() as s:
            rows = s.all("Q73_story_assets", story_id=story_id)
        return [{**r, "file_url": f"/api/assets/{r['id']}/file" if r["status"] == "ok" else None} for r in rows]

    def asset_area(self, story_id: int) -> dict[str, Any]:
        """The asset area: the assets, the pages listed for screenshots, and whether a pass is running."""
        items = self.assets(story_id)
        with self.db.session() as s:
            targets = s.all("Q79_asset_targets", story_id=story_id)
            run = s.one("Q80_assets_run", story_id=story_id)
            checked = s.all("Q62_latest_verification", story_id=story_id)
        backs: dict[int, list[dict[str, Any]]] = {}   # evidence id -> the claims it was cited for
        for c in checked:
            for e in c["evidence"]:
                if e.get("id") is not None and e.get("stance") != "context":
                    backs.setdefault(e["id"], []).append({"text": c["text"], "verdict": c["verdict"],
                                                         "stance": e.get("stance")})
        for item in items:
            item["claims"] = backs.get(item["evidence_id"], []) if item["evidence_id"] else []
        return {"items": items, "targets": targets, "run": run,
                "collecting": run is not None and run["status"] in ("queued", "running"),
                "picked": sum(1 for i in items if i["selected"] and i["status"] == "ok")}

    def asset(self, asset_id: int) -> dict[str, Any]:
        with self.db.session() as s:
            row = s.one("Q74_asset", asset_id=asset_id)
        if row is None or row["status"] != "ok":
            raise NotFound(f"Asset {asset_id} not found.")
        return row

    def select_asset(self, story_id: int, asset_id: int, selected: bool) -> None:
        """Pick an asset for the video, or take it out again."""
        with self.db.session() as s:
            row = s.one("Q74_asset", asset_id=asset_id)
            if row is None or row["story_id"] != story_id:
                raise NotFound(f"Asset {asset_id} not found in story {story_id}.")
            if s.one("Q81_select_asset", story_id=story_id, asset_id=asset_id, selected=selected,
                     by=self.reviewer) is None:
                raise Conflict("Only a collected asset can be picked.")
            self._decide(s, "select_asset" if selected else "unselect_asset", story_id=story_id,
                         shown={"asset_id": asset_id, "kind": row["kind"], "description": row["description"]})

    def page_group(self, story_id: int, asset_id: int) -> list[dict[str, Any]]:
        """A failed asset and the story's other failed assets of the same page (screenshot and quotes)."""
        target = self.upload_target(story_id, asset_id)
        if not target["source_url"]:
            raise Conflict("This asset has no page address to open.")
        with self.db.session() as s:
            rows = s.all("Q73_story_assets", story_id=story_id)
        return [r for r in rows if r["status"] == "failed" and r["source_url"] == target["source_url"]
                and (r["id"] == asset_id or r["kind"] in ("page_shot", "page_quote"))]

    def fill_failed(self, story_id: int, asset_id: int, *, path: str, mime: str, sha256: str, size: int,
                    width: int | None, height: int | None, how: str) -> int:
        """The editor's own capture or upload becomes the asset the robot could not make."""
        target = self.upload_target(story_id, asset_id)
        with self.db.session() as s:
            row = s.one("Q82_fill_failed_asset", story_id=story_id, asset_id=asset_id, path=path, mime=mime,
                        bytes=size, sha256=sha256, width=width, height=height, by=self.reviewer,
                        description=f"{target['description']} ({how} by {self.reviewer})")
        if row is None:
            raise Conflict(f"Asset {asset_id} was filled already.")
        return row["id"]

    def record_capture(self, story_id: int, url: str, filled: list[int], missing: list[int]) -> None:
        with self.db.session() as s:
            self._decide(s, "capture_page", story_id=story_id,
                         shown={"url": url, "filled": filled, "quotes_not_found": missing})

    def collect_assets(self, story_id: int) -> bool:
        """Queue an assets pass now. False if one is already queued or running."""
        with self.db.session() as s:
            status = self._status(s, story_id)
            if status in ("collecting", "collected", "awaiting_selection", "abandoned", "published"):
                raise Conflict(f"Assets are collected once the picked posts are confirmed (now {status}).")
            return s.one("Q29_enqueue", story_id=story_id, stage="assets") is not None

    def upload_target(self, story_id: int, asset_id: int) -> dict[str, Any]:
        """The failed asset an upload stands in for (e.g. a page that showed the browser a bot check)."""
        with self.db.session() as s:
            row = s.one("Q74_asset", asset_id=asset_id)
        if row is None or row["story_id"] != story_id:
            raise NotFound(f"Asset {asset_id} not found in story {story_id}.")
        if row["status"] != "failed":
            raise Conflict(f"Asset {asset_id} was collected already; upload it as a new file instead.")
        return row

    def add_upload(self, story_id: int, *, filename: str, mime: str, path: str, sha256: str, size: int,
                   for_asset: int | None = None) -> int | None:
        """Record a file the person uploaded. Returns its id, or None if this story already has the same file.
        for_asset: the failed asset it stands in for; the upload takes over its source and description."""
        self.story(story_id)
        name = re.sub(r"[\x00-\x1f]", "", filename).strip()[:200] or "upload"
        if for_asset is not None:   # fills the failed asset in place: same source, same description
            return self.fill_failed(story_id, for_asset, path=path, mime=mime, sha256=sha256, size=size,
                                    width=None, height=None, how="uploaded")
        description, attribution, source = f"Uploaded file “{name}”", f"uploaded by {self.reviewer}", None
        with self.db.session() as s:
            row = s.one("Q75_insert_upload", story_id=story_id, attribution=attribution, description=description,
                        source_url=source, path=path, mime=mime, bytes=size, sha256=sha256, created_by=self.reviewer)
        return row["id"] if row else None

    # ----- Pipeline ------------------------------------------------------------
    def published(self) -> list[dict[str, Any]]:
        with self.db.session() as s:
            rows = s.all("Q94_published")
        for r in rows:
            r["video_url"] = f"/api/stories/{r['id']}/video/{r['video_id']}" if r["video_id"] else None
        return rows

    def board(self) -> list[dict[str, Any]]:
        with self.db.session() as s:
            return s.all("Q23_board")

    # ----- helpers -------------------------------------------------------------
    @staticmethod
    def _picks(s, story_id: int) -> list[int]:
        """The assets picked for the video; writing needs at least one."""
        ids = [r["id"] for r in s.all("Q84_selected_assets", story_id=story_id)]
        if not ids:
            raise Conflict("Pick the assets for the video first (at least one), then start writing.")
        return ids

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
