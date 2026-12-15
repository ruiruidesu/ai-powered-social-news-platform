"""Studio: the video step and publishing, in the person's own Edge window (CDP port 9333).

render  (story `rendering`): build the Dreamina form from the confirmed edit script and the picked
        assets, fill it, then wait. The person clicks Generate in Dreamina (that is where credits are
        spent, so it stays their click); the job follows the progress on the page, saves the finished
        video as a `video` artifact and moves the story to `rendered`. The job's `progress` says what
        it is waiting for, so the story page can show it. A script longer than one Dreamina video
        (30 s) is made in parts, cut between shots and never shortened: one form and one Generate per
        part, then the parts are joined. A finished part is kept for this visit to the step, so a retry
        after a failure doesn't make it again; "Make the video again" is a new visit and makes new parts.
publish (story `publishing`): post what the person approved (the X post and the video, checked
        byte for byte against the approval) with Post Creator, then one reply per supporting source.

Both drive one browser, so they run on one thread, one job at a time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from psycopg.types.json import Json

from ..asset_collector.gather import ASSET_ROOT
from ..contracts import HumanApproval, PublicationDraft, PublishedXPost, ShortVideo
from ..db import Database
from ..video_maker.dreamina import Cancelled, Generated, Plan, build_plans

log = logging.getLogger("newsdesk.studio")
ROOT = Path(__file__).resolve().parents[2]
RENDER_ROOT = ROOT / "state" / "renders"


class VideoMaker(Protocol):
    def __call__(self, plan: Plan, *, workdir: Path, out_dir: Path, report: Callable[..., None],
                 keep_going: Callable[[], bool]) -> Generated: ...


class Joiner(Protocol):
    def __call__(self, paths: list[Path], dest: Path) -> None: ...


class Publisher(Protocol):
    def __call__(self, draft: PublicationDraft, approval: HumanApproval) -> PublishedXPost: ...


@dataclass(frozen=True)
class StudioConfig:
    lease: str = "10 minutes"   # renewed every few seconds while the job waits on the person
    max_replies: int = 3


def draft_fingerprint(post_text: str, video_sha256: str | None, links: list[str]) -> str:
    """What the person approved, as one hash: the post text, the video bytes and the source replies."""
    body = json.dumps({"text": post_text, "video_sha256": video_sha256, "links": links}, sort_keys=True,
                      ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def supporting_links(checked: list[dict[str, Any]], limit: int = 3) -> list[dict[str, Any]]:
    """Evidence that supports a supported claim, one per page, for the source replies."""
    out, seen = [], set()
    for claim in checked:
        if claim.get("verdict") != "supported":
            continue
        for e in claim.get("evidence") or []:
            url = e.get("url")
            if e.get("stance") == "supports" and url and url not in seen:
                seen.add(url)
                out.append({"url": url, "evidence_id": e.get("id")})
    return out[:limit]


class Studio:
    def __init__(self, db: Database, *, make_video: VideoMaker | None = None, publish: Publisher | None = None,
                 join: Joiner | None = None,
                 config: StudioConfig = StudioConfig(), render_root: Path = RENDER_ROOT,
                 asset_root: Path = ASSET_ROOT, worker: str | None = None, code_version: str | None = None) -> None:
        self.db, self.make_video, self.publish, self.join, self.config = db, make_video, publish, join, config
        self.render_root, self.asset_root = render_root, asset_root
        self.worker = worker or f"studio@{socket.gethostname()}"
        self.code_version = code_version

    def run_once(self) -> int:
        done = 0
        for stage, work in (("render", self._render), ("publish", self._publish)):
            while True:
                with self.db.session() as s:
                    job = s.one("Q01_claim_next_job", worker=self.worker, lease=self.config.lease, stage=stage)
                if job is None:
                    break
                try:
                    work(job["id"], job["story_id"])
                except Exception as exc:   # report, never crash the loop
                    message = f"{type(exc).__name__}: {exc}"[:500]
                    log.warning("%s job %s failed: %s", stage, job["id"], message)
                    with self.db.session() as s:
                        s.all("Q26_fail_run", run_id=job["id"], error=message)
                done += 1
        return done

    # ----- shared --------------------------------------------------------------
    def _status(self, story_id: int) -> str:
        with self.db.session() as s:
            return s.one("Q55_story_status", story_id=story_id)["status"]

    def _finish_without_output(self, run_id: int, why: str) -> None:
        with self.db.session() as s:
            s.one("Q27_succeed_run", run_id=run_id, cost_usd=None, code_version=self.code_version)
        log.info("job %s ends without output: %s", run_id, why)

    # ----- the video step ------------------------------------------------------
    def _render(self, run_id: int, story_id: int) -> None:
        if self._status(story_id) != "rendering":
            return self._finish_without_output(run_id, "the story left the video step")
        if self.make_video is None:
            raise RuntimeError("no video maker configured")
        with self.db.session() as s:
            drafts = {d["kind"]: d for d in s.all("Q64_latest_drafts", story_id=story_id)}
            assets = s.all("Q73_story_assets", story_id=story_id)
            visit = s.one("Q93_entered_status", story_id=story_id, status="rendering")["event_id"]
        edit = drafts.get("edit_script")
        if edit is None:
            raise RuntimeError("the story has no edit script")
        plans = build_plans(edit["content"], assets, self.asset_root)
        if len(plans) > 1 and self.join is None:
            raise RuntimeError("the script needs several Dreamina videos and no joiner is configured")

        progress: dict[str, Any] = {"edit_script": edit["id"], "parts": len(plans), "parts_done": 0}

        def report(phase: str, **details: Any) -> None:
            if phase == "preparing":   # a new part: forget the last part's cost and references
                for key in ("cost", "references", "prompt", "percent", "workspace"):
                    progress.pop(key, None)
            progress.update({k: v for k, v in details.items() if v is not None})
            progress["phase"] = phase
            with self.db.session() as s:
                if s.one("Q85_run_progress", run_id=run_id, progress=Json(progress), lease=self.config.lease) is None:
                    raise Cancelled("the job lost its lease")
            log.info("render story %s: part %s/%s %s %s", story_id, progress.get("part", 1), len(plans), phase,
                     f"{details.get('percent')}%" if details.get("percent") is not None else "")

        def keep_going() -> bool:
            return self._status(story_id) == "rendering"

        out_dir = self.render_root / f"story-{story_id}"
        part_files: list[Path] = []
        try:
            for plan in plans:
                progress["part"] = plan.part
                # a part made from this exact form is kept, so a retry or a later part never pays twice
                key = hashlib.sha256(json.dumps([visit, plan.prompt_text(), plan.settings.__dict__]).encode()).hexdigest()[:16]
                kept = out_dir / "parts" / f"part{plan.part}-{key}.mp4"
                if not kept.is_file():
                    made = self.make_video(plan, workdir=out_dir / f"run-{run_id}-inputs" / f"part{plan.part}",
                                           out_dir=out_dir / "parts", report=report, keep_going=keep_going)
                    made.path.replace(kept)
                part_files.append(kept)
                progress["parts_done"] = plan.part
        except Cancelled as exc:
            return self._finish_without_output(run_id, str(exc))
        if len(part_files) == 1:
            final = out_dir / "joined.part.mp4"
            final.parent.mkdir(parents=True, exist_ok=True)
            final.write_bytes(part_files[0].read_bytes())
        else:
            report("joining")
            final = out_dir / "joined.part.mp4"
            self.join(part_files, final)
        digest = hashlib.sha256(final.read_bytes()).hexdigest()
        dest = out_dir / f"{digest[:20]}.mp4"
        final.replace(dest)
        video = Generated(dest, digest, _duration(dest), "", progress.get("workspace"))
        report("done", workspace=video.workspace)
        with self.db.session() as s:
            if s.one("Q55_story_status", story_id=story_id)["status"] != "rendering":
                s.one("Q27_succeed_run", run_id=run_id, cost_usd=None, code_version=self.code_version)
                return
            s.one("Q86_insert_file_artifact", story_id=story_id, kind="video", run_id=run_id,
                  path=str(video.path.relative_to(self.render_root.parent)).replace("\\", "/"),
                  sha256=video.sha256, duration_s=round(video.duration_s, 2) if video.duration_s else None)
            s.sql("SELECT set_story_status(%(id)s, 'rendered', 'renderer', %(note)s)", id=story_id,
                  note=f"Dreamina video {video.sha256[:12]}")
            s.one("Q27_succeed_run", run_id=run_id, cost_usd=None, code_version=self.code_version)

    # ----- publishing ----------------------------------------------------------
    def _publish(self, run_id: int, story_id: int) -> None:
        if self._status(story_id) != "publishing":
            return self._finish_without_output(run_id, "the story is no longer publishing")
        if self.publish is None:
            raise RuntimeError("no publisher configured")
        with self.db.session() as s:
            approval = s.one("Q90_latest_approval", story_id=story_id)
        if approval is None:
            raise RuntimeError("nothing was approved for publishing")
        arts = {a["kind"]: a for a in approval["artifacts"] or []}
        post, video = arts.get("social_post"), arts.get("video")
        if post is None or video is None:
            raise RuntimeError("the approval does not cover both the X post and the video")
        path = self.render_root.parent / video["file_path"]
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != approval["video_sha256"]:
            raise RuntimeError("the video file is missing or changed since it was approved; nothing was posted")
        with self.db.session() as s:
            checked = s.all("Q62_latest_verification", story_id=story_id)
        links = supporting_links(checked, self.config.max_replies)
        text = post["content"]["text"]
        if draft_fingerprint(text, approval["video_sha256"], [l["url"] for l in links]) != approval["draft_sha256"]:
            raise RuntimeError("the post or its sources changed since it was approved; nothing was posted")
        draft = PublicationDraft(social_post_text=text, short_video=ShortVideo(str(path)),
                                 original_source_links=(),
                                 supporting_evidence_links=tuple(l["url"] for l in links))
        # The person's recorded approval (who, and the exact draft hash checked above); never made up here.
        result = self.publish(draft, HumanApproval(True, draft, approval["reviewer"]))
        with self.db.session() as s:
            s.all("Q91_insert_publication", story_id=story_id, approval_id=approval["id"], position=0, text=text,
                  evidence_id=None, x_post_id=result.post_id, url=result.post_url)
            for i, (link, reply_id) in enumerate(zip(links, result.source_reply_ids), 1):
                s.all("Q91_insert_publication", story_id=story_id, approval_id=approval["id"], position=i,
                      text=f"Supporting evidence: {link['url']}", evidence_id=link["evidence_id"],
                      x_post_id=reply_id, url=None)
            s.sql("SELECT set_story_status(%(id)s, 'published', 'publisher', %(note)s)", id=story_id,
                  note=result.post_url)
            s.one("Q27_succeed_run", run_id=run_id, cost_usd=None, code_version=self.code_version)


def _duration(path: Path) -> float | None:
    """The video's length in seconds, read from the MP4 header (no ffprobe needed)."""
    import struct

    def mvhd(p: Path) -> float | None:
        data = p.read_bytes()
        i = data.find(b"mvhd", max(data.find(b"moov"), 0))
        if i < 0:
            return None
        version = data[i + 4]
        if version == 1:
            scale, length = struct.unpack(">IQ", data[i + 24:i + 36])
        else:
            scale, length = struct.unpack(">II", data[i + 16:i + 24])
        return round(length / scale, 2) if scale else None

    try:
        return mvhd(path)
    except (OSError, struct.error):
        return None
