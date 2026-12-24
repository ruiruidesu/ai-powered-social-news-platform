"""Studio: the video step and publishing, in the person's own Edge window (CDP port 9333).

render  (story `rendering`): build the Dreamina form from the confirmed edit script and the picked
        assets, fill it, then wait. The person clicks Generate in Dreamina (that is where credits are
        spent, so it stays their click); the job follows the progress on the page, saves the finished
        video as a `video` artifact and moves the story to `rendered`. The job's `progress` says what
        it is waiting for, so the story page can show it. A script longer than one Dreamina video
        (30 s) is made in parts, cut between shots and never shortened: one form and one Generate per
        part, then the parts are joined. A finished part is kept for this visit to the step, so a retry
        after a failure doesn't make it again; "Make the video again" is a new visit and makes new parts.
        Each part's Dreamina session is recorded (`progress.made`).
follow  (story `in_review`): if the person clicks Regenerate in one of those sessions (say with another
        model), the studio sees it, moves the story back to `rendering` itself, and that render job
        follows the new generation instead of filling a form; the other parts are reused as they are.
        A failed regeneration is waited past (they may click Regenerate again); "Use the previous
        video" goes back to final review with the video as it was.
publish (story `publishing`): post what the person approved (the X post and the video, checked
        byte for byte against the approval) with Post Creator, then one reply per supporting source.

Both drive the person's Edge, each in a tab of its own; they run on separate threads so a video job
waiting for Generate never holds up publishing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from psycopg.types.json import Json

from ..asset_collector.gather import ASSET_ROOT
from ..contracts import HumanApproval, PublicationDraft, PublishedXPost, ShortVideo
from ..db import Database
from ..telemetry import external_call, recording
from ..video_maker.dreamina import Cancelled, Generated, Plan, build_plans, narration_markers

log = logging.getLogger("newsdesk.studio")
ROOT = Path(__file__).resolve().parents[2]
RENDER_ROOT = ROOT / "state" / "renders"


class VideoMaker(Protocol):
    def __call__(self, plan: Plan, *, workdir: Path, out_dir: Path, report: Callable[..., None],
                 keep_going: Callable[[], bool], exclude: set[str]) -> Generated: ...


class Follower(Protocol):
    """Follow a generation the person started in a Dreamina session; save it when done."""
    def __call__(self, workspace: str, known: set[str], *, out_dir: Path, report: Callable[..., None],
                 keep_going: Callable[[], bool]) -> Generated: ...


class Watcher(Protocol):
    """Per part {workspace, markers, known}: a new generation in its session, or None."""
    def __call__(self, specs: list[dict[str, Any]]) -> list[dict[str, Any] | None]: ...


class Joiner(Protocol):
    def __call__(self, paths: list[Path], dest: Path) -> None: ...


class Publisher(Protocol):
    def __call__(self, draft: PublicationDraft, approval: HumanApproval) -> PublishedXPost: ...


@dataclass(frozen=True)
class StudioConfig:
    lease: str = "10 minutes"   # renewed every few seconds while the job waits on the person
    max_replies: int = 3


def _prompt_key(plan: Plan) -> str:
    return hashlib.sha256(json.dumps([plan.prompt_text(), plan.settings.__dict__]).encode()).hexdigest()[:16]


def _part_key(visit: int, plan: Plan) -> str:
    """A finished part is kept per visit to the video step and per form (prompt and settings)."""
    return hashlib.sha256(json.dumps([visit, plan.prompt_text(), plan.settings.__dict__]).encode()).hexdigest()[:16]


def _known(history: list[dict[str, Any]], skip_run: int | None = None) -> tuple[dict[str, set[str]], set[str]]:
    """From earlier render runs: per Dreamina session, the generations used or seen there; and the ones
    a run started following (whether or not it kept them), which are never followed again."""
    seen: dict[str, set[str]] = {}
    followed: set[str] = set()
    for run in history:
        progress = run.get("progress") or {}
        for m in progress.get("made") or []:
            if m.get("workspace"):
                seen.setdefault(m["workspace"], set()).update(m.get("seen") or [])
                if m.get("record"):
                    seen[m["workspace"]].add(m["record"])
        f = progress.get("following")
        if f and f.get("record") and run.get("id") != skip_run:
            followed.add(f["record"])
    return seen, followed


def draft_fingerprint(post_text: str, video_sha256: str | None, links: list[str]) -> str:
    """What the person approved, as one hash: the post text, the video bytes and the source replies."""
    body = json.dumps({"text": post_text, "video_sha256": video_sha256, "links": links}, sort_keys=True,
                      ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def supporting_links(checked: list[dict[str, Any]], limit: int = 3, *, field: str = "canonical_url") -> list[dict[str, Any]]:
    """Evidence that supports a supported claim, one per page, for the source replies. The page's own
    address (`canonical_url`): `url` may be the search tool's redirect link (vertexaisearch...)."""
    out, seen = [], set()
    for claim in checked:
        if claim.get("verdict") != "supported":
            continue
        for e in claim.get("evidence") or []:
            url = e.get(field) or e.get("url")
            if e.get("stance") == "supports" and url and url not in seen:
                seen.add(url)
                out.append({"url": url, "evidence_id": e.get("id")})
    return out[:limit]


class Studio:
    def __init__(self, db: Database, *, make_video: VideoMaker | None = None, publish: Publisher | None = None,
                 join: Joiner | None = None, follow: Follower | None = None, watch: Watcher | None = None,
                 config: StudioConfig = StudioConfig(), render_root: Path = RENDER_ROOT,
                 asset_root: Path = ASSET_ROOT, worker: str | None = None, code_version: str | None = None,
                 watch_every_s: float = 15.0) -> None:
        self.db, self.make_video, self.publish, self.join, self.config = db, make_video, publish, join, config
        self.follow, self.watch, self.watch_every_s = follow, watch, watch_every_s
        self.render_root, self.asset_root = render_root, asset_root
        self.worker = worker or f"studio@{socket.gethostname()}"
        self.code_version = code_version
        self._watched_at = 0.0
        self._plans_cache: dict[int, list[Plan]] = {}
        self._acted: set[str] = set()   # generations already followed (a run records them too, once it starts)

    def run_once(self, stages: tuple[str, ...] = ("render", "publish")) -> int:
        """Run the queued jobs of these stages. The studio process runs "render" and "publish" on
        threads of their own: a video job can wait hours for a Generate click and must not hold up publishing."""
        done = 0
        work_of = {"render": self._render, "publish": self._publish}
        for stage, work in ((st, work_of[st]) for st in stages):
            while True:
                with self.db.session() as s:
                    job = s.one("Q01_claim_next_job", worker=self.worker, lease=self.config.lease, stage=stage)
                if job is None:
                    break
                try:
                    with recording(self.db, job["id"]):
                        work(job["id"], job["story_id"])
                except Exception as exc:   # report, never crash the loop
                    message = f"{type(exc).__name__}: {exc}"[:500]
                    log.warning("%s job %s failed: %s", stage, job["id"], message)
                    with self.db.session() as s:
                        s.all("Q26_fail_run", run_id=job["id"], error=message)
                done += 1
        if "render" in stages and self.watch is not None and time.monotonic() - self._watched_at >= self.watch_every_s:
            self._watched_at = time.monotonic()
            done += self.watch_once()
        return done

    # ----- regenerations the person starts in Dreamina ---------------------------
    def _plans(self, story_id: int) -> list[Plan]:
        with self.db.session() as s:
            drafts = {d["kind"]: d for d in s.all("Q64_latest_drafts", story_id=story_id)}
            assets = s.all("Q73_story_assets", story_id=story_id)
        edit = drafts.get("edit_script")
        if edit is None:
            return []
        if edit["id"] not in self._plans_cache:
            self._plans_cache[edit["id"]] = build_plans(edit["content"], assets, self.asset_root)
        return self._plans_cache[edit["id"]]

    def _watch_specs(self, story_id: int, video_progress: dict[str, Any] | None,
                     history: list[dict[str, Any]], skip_run: int | None = None) -> list[dict[str, Any]]:
        """What to look for, per part of the video in final review: its Dreamina session and the
        generations already known there. A video from before sessions were recorded is found by its
        narration lines."""
        seen, followed = _known(history, skip_run)
        made = (video_progress or {}).get("made")
        if made:
            return [{"story": story_id, "part": m["part"], "workspace": m["workspace"], "markers": (),
                     "known": seen.get(m["workspace"], set()) | followed} for m in made if m.get("workspace")]
        return [{"story": story_id, "part": p.part, "workspace": None, "markers": narration_markers(p),
                 "known": set(followed)} for p in self._plans(story_id)]

    def watch_once(self) -> int:
        """Stories in final review whose video the person is making again in Dreamina (Regenerate in one
        of its sessions): back to the video step, where the render job follows that generation."""
        if self.watch is None:
            return 0
        with self.db.session() as s:
            rows = s.all("Q95_review_videos")
        specs = [spec for r in rows for spec in self._watch_specs(r["story_id"], r["progress"], r["history"] or [])]
        if not specs:
            return 0
        moved: set[int] = set()
        for spec, hit in zip(specs, self.watch(specs)):
            if hit is None or spec["story"] in moved or hit["key"] in self._acted:
                continue
            with self.db.session() as s:
                if s.one("Q55_story_status", story_id=spec["story"])["status"] != "in_review":
                    continue
                s.sql("SELECT set_story_status(%(id)s, 'rendering', 'renderer', %(note)s)", id=spec["story"],
                      note=f"regenerated in Dreamina (part {spec['part']}); following it")
            moved.add(spec["story"])
            self._acted.add(hit["key"])
            log.info("story %s: part %s regenerated in Dreamina; following it", spec["story"], spec["part"])
        return len(moved)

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
            entered = s.one("Q93_entered_status", story_id=story_id, status="rendering")
            visits = [r["id"] for r in s.all("Q97_rendering_visits", story_id=story_id)]
            history = s.all("Q96_render_history", story_id=story_id)
            previous = s.one("Q87_latest_video", story_id=story_id)
        visit = entered["event_id"]
        edit = drafts.get("edit_script")
        if edit is None:
            raise RuntimeError("the story has no edit script")
        plans = build_plans(edit["content"], assets, self.asset_root)
        if len(plans) > 1 and self.join is None:
            raise RuntimeError("the script needs several Dreamina videos and no joiner is configured")
        out_dir = self.render_root / f"story-{story_id}"
        seen, followed = _known(history, skip_run=run_id)
        exclude = set().union(*seen.values(), followed)   # never take an earlier video for a new one
        # Back from final review because the person clicked Regenerate in Dreamina: follow that, keep the rest.
        follow_visit = previous is not None and entered["from_status"] == "in_review" and entered["actor"] == "renderer"
        reuse = self._previous_parts(previous, plans, visits, out_dir) if follow_visit else {}
        specs = {sp["part"]: sp for sp in self._watch_specs(story_id, previous and previous["progress"], history,
                                                             skip_run=run_id)} if follow_visit else {}

        progress: dict[str, Any] = {"edit_script": edit["id"], "parts": len(plans), "parts_done": 0, "made": [],
                                    "waited_s": 0.0}   # seconds spent waiting for the person's Generate click
        last_report = time.monotonic()
        if follow_visit:
            progress["follow"] = True

        def report(phase: str, **details: Any) -> None:
            nonlocal last_report
            now = time.monotonic()
            if progress.get("phase") == "ready":
                progress["waited_s"] = round(progress["waited_s"] + now - last_report, 2)
            last_report = now
            if phase == "preparing":   # a new part: forget the last part's cost and references
                for key in ("cost", "references", "prompt", "percent", "workspace"):
                    progress.pop(key, None)
            if phase != "generating":
                progress.pop("percent", None)
            progress.update({k: v for k, v in details.items() if v is not None})
            progress["phase"] = phase
            with self.db.session() as s:
                if s.one("Q85_run_progress", run_id=run_id, progress=Json(progress), lease=self.config.lease) is None:
                    raise Cancelled("the job lost its lease")
            log.info("render story %s: part %s/%s %s %s", story_id, progress.get("part", 1), len(plans), phase,
                     f"{details.get('percent')}%" if details.get("percent") is not None else "")

        def keep_going() -> bool:
            return self._status(story_id) == "rendering"

        def entry(plan: Plan, made: Generated, path: Path) -> dict[str, Any]:
            return {"part": plan.part, "workspace": made.workspace, "record": made.record, "seen": list(made.seen),
                    "file": self._rel(path), "prompt": _prompt_key(plan), "planned_s": plan.settings.duration_s,
                    "duration_s": _duration(path) or made.duration_s}

        part_files: list[Path] = []
        try:
            for plan in plans:
                progress["part"] = plan.part
                kept = out_dir / "parts" / f"part{plan.part}-{_part_key(visit, plan)}.mp4"
                sidecar = kept.with_suffix(".json")
                prev = reuse.get(plan.part)
                if kept.is_file():                  # made earlier in this visit: never pay twice
                    made_entry = json.loads(sidecar.read_text()) if sidecar.is_file() else {"part": plan.part}
                    path = kept
                elif prev is not None:
                    spec = specs.get(plan.part)
                    hit = self.watch([spec])[0] if spec and self.watch and self.follow else None
                    if hit is None:                 # not regenerated: the part as it was
                        made_entry, path = prev, self.render_root.parent / prev["file"]
                    else:
                        progress["following"] = {"part": plan.part, "workspace": hit["workspace"], "record": hit["key"]}
                        report("following", workspace=hit["workspace"])
                        with external_call("Dreamina", "follow", ignore=(Cancelled,)):
                            made = self.follow(hit["workspace"], spec["known"], out_dir=out_dir / "parts",
                                               report=report, keep_going=keep_going)
                        kept.parent.mkdir(parents=True, exist_ok=True)
                        made.path.replace(kept)
                        made_entry, path = entry(plan, made, kept), kept
                        sidecar.write_text(json.dumps(made_entry))
                elif (started := self._started_earlier(history, plan)) and self.follow:
                    # an earlier attempt saw this part generating (or done) in Dreamina and then failed,
                    # e.g. while saving: take that generation, never fill a new form for it
                    with external_call("Dreamina", "follow", ignore=(Cancelled,)):
                        made = self.follow(started, exclude, out_dir=out_dir / "parts", report=report,
                                           keep_going=keep_going)
                    kept.parent.mkdir(parents=True, exist_ok=True)
                    made.path.replace(kept)
                    made_entry, path = entry(plan, made, kept), kept
                    sidecar.write_text(json.dumps(made_entry))
                else:
                    with external_call("Dreamina", "make video", ignore=(Cancelled,)):
                        made = self.make_video(plan, workdir=out_dir / f"run-{run_id}-inputs" / f"part{plan.part}",
                                               out_dir=out_dir / "parts", report=report, keep_going=keep_going,
                                               exclude=exclude)
                    kept.parent.mkdir(parents=True, exist_ok=True)
                    made.path.replace(kept)
                    made_entry, path = entry(plan, made, kept), kept
                    sidecar.write_text(json.dumps(made_entry))
                part_files.append(path)
                progress["made"].append(made_entry)
                progress["parts_done"] = plan.part
        except Cancelled as exc:
            return self._finish_without_output(run_id, str(exc))
        final = out_dir / "joined.part.mp4"
        final.parent.mkdir(parents=True, exist_ok=True)
        if len(part_files) == 1:
            shutil.copyfile(part_files[0], final)
        else:
            report("joining")
            self.join(part_files, final)
        digest = hashlib.sha256(final.read_bytes()).hexdigest()
        dest = out_dir / f"{digest[:20]}.mp4"
        final.replace(dest)
        lengths = [m.get("duration_s") for m in progress["made"]]
        length = _duration(dest) or (sum(lengths) if lengths and all(lengths) else None)   # else what Dreamina said
        video = Generated(dest, digest, length, "", None)
        report("done")
        with self.db.session() as s:
            if s.one("Q55_story_status", story_id=story_id)["status"] != "rendering":
                s.one("Q27_succeed_run", run_id=run_id, cost_usd=None, code_version=self.code_version)
                return
            s.one("Q86_insert_file_artifact", story_id=story_id, kind="video", run_id=run_id,
                  path=self._rel(video.path), sha256=video.sha256,
                  duration_s=round(video.duration_s, 2) if video.duration_s else None)
            s.sql("SELECT set_story_status(%(id)s, 'rendered', 'renderer', %(note)s)", id=story_id,
                  note=f"Dreamina video {video.sha256[:12]}")
            s.one("Q27_succeed_run", run_id=run_id, cost_usd=None, code_version=self.code_version)

    @staticmethod
    def _started_earlier(history: list[dict[str, Any]], plan: Plan) -> str | None:
        """The Dreamina session where an earlier attempt saw this very form generating or saving."""
        for run in reversed(history):
            p = run.get("progress") or {}
            if (p.get("part", 1) == plan.part and p.get("workspace") and p.get("prompt") == plan.prompt_text()
                    and p.get("phase") in ("generating", "saving")):
                return p["workspace"]
        return None

    def _rel(self, path: Path) -> str:
        return str(path.relative_to(self.render_root.parent)).replace("\\", "/")

    def _previous_parts(self, previous: dict[str, Any], plans: list[Plan], visits: list[int],
                        out_dir: Path) -> dict[int, dict[str, Any]]:
        """The parts of the video in final review, for reuse, if the script is still the same. A video
        from before parts were recorded: its part files are found by the visit that kept them."""
        made = {m["part"]: m for m in (previous.get("progress") or {}).get("made") or []}
        out: dict[int, dict[str, Any]] = {}
        for plan in plans:
            m = made.get(plan.part)
            if m is not None:
                if m.get("prompt") == _prompt_key(plan) and m.get("file") and (self.render_root.parent / m["file"]).is_file():
                    out[plan.part] = m
                continue
            for visit in visits:                  # newest first
                f = out_dir / "parts" / f"part{plan.part}-{_part_key(visit, plan)}.mp4"
                if f.is_file():
                    out[plan.part] = {"part": plan.part, "file": self._rel(f), "prompt": _prompt_key(plan),
                                      "planned_s": plan.settings.duration_s, "duration_s": _duration(f)}
                    break
        return out if len(out) == len(plans) else {}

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
        text = post["content"]["text"]
        # exactly what was approved: the pages' own addresses, or, for an approval made before those
        # were used, the links as they were then
        for field in ("canonical_url", "url"):
            links = supporting_links(checked, self.config.max_replies, field=field)
            if draft_fingerprint(text, approval["video_sha256"], [l["url"] for l in links]) == approval["draft_sha256"]:
                break
        else:
            raise RuntimeError("the post or its sources changed since it was approved; nothing was posted")
        draft = PublicationDraft(social_post_text=text, short_video=ShortVideo(str(path)),
                                 original_source_links=(),
                                 supporting_evidence_links=tuple(l["url"] for l in links))
        # The person's recorded approval (who, and the exact draft hash checked above); never made up here.
        with external_call("X website", "publish"):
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
