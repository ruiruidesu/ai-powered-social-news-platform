"""Export a read-only snapshot of the desk for the online demo (the frontend's demo mode).

Every screen's data is read through the API's own routes, in process (no server needs to run, only
PostgreSQL), and written as JSON under ``frontend/public/demo/data/`` at the same path as the route:
``/api/stories/1/posts`` becomes ``demo/data/stories/1/posts.json``. Asset files and rendered videos are
re-encoded smaller with ffmpeg (images to WebP, videos to H.264) into ``demo/media/``, and the links in the
JSON are rewritten to them. Nothing is sent anywhere; the result is plain files the frontend serves.

    python -m ai_power_social_news_platform.demo_export --env-file .env

It also writes ``demo/data/replay.json``: the stories that got as far as a written script, each with the
trend it was opened from as the Today page showed it then, so the demo can replay them step by step.
Media already in ``demo/media/`` is reused, so a second export only re-encodes what is new.

Refuses to write a snapshot that contains a local Windows path or anything shaped like a key.
"""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import setting

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "frontend" / "public" / "demo"
PUBLIC_PREFIX = "/demo"

GLOBAL_ROUTES = ["health", "reasons", "summary", "trends", "trends/decided", "board", "published"]
STORY_ROUTES = ["", "/posts", "/protagonists", "/verification", "/drafts", "/assets", "/studio"]
FILE_LINK = re.compile(r"^/api/(assets/\d+/file|stories/\d+/video/\d+)$")
# Things that must never end up in a public snapshot.
LEAKS = [re.compile(p) for p in (r"[A-Za-z]:\\\\", r"\\\\Users\\\\", r"AIza[0-9A-Za-z_\-]{20,}",
                                    r"Bearer\s+[A-Za-z0-9%]{20,}", r"postgres(ql)?://")]


def _ffmpeg(ffmpeg: str, src: Path, dst: Path, video: bool, rendered: bool = False) -> None:
    if video:
        # Finished videos fit inside 720x720 (a 9:16 render becomes 405x720); source clips from X, which
        # can run for minutes, inside 480x480. Small, but enough to see what the edit script points at.
        box, crf, audio = (720, "30", "64k") if rendered else (480, "33", "48k")
        args = ["-vf", f"scale='if(gt(iw,ih),min({box},iw),-2)':'if(gt(iw,ih),-2,min({box},ih))'",
                "-c:v", "libx264", "-preset", "slow", "-crf", crf, "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", audio, "-ac", "1", "-movflags", "+faststart"]
    else:
        args = ["-vf", "scale='min(1000,iw)':-2", "-c:v", "libwebp", "-quality", "72"]
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), *args, str(dst)],
                   check=True)


class Exporter:
    def __init__(self, client: Any, out: Path, ffmpeg: str, db: Any = None):
        self.client, self.out, self.ffmpeg, self.db = client, out, ffmpeg, db
        self.media: dict[str, str | None] = {}

    def get(self, route: str) -> Any:
        res = self.client.get(f"/api/{route}")
        if res.status_code == 404:
            return None
        res.raise_for_status()
        return res.json()

    def save(self, route: str, data: Any) -> None:
        data = self.relink(data)
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        for leak in LEAKS:
            if leak.search(text):
                raise SystemExit(f"Refusing to write {route}: it contains something that looks private "
                                 f"({leak.pattern}).")
        path = self.out / "data" / f"{route}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def relink(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {k: self.relink(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.relink(v) for v in value]
        if isinstance(value, str) and FILE_LINK.match(value):
            return self.file(value)
        return value

    def file(self, link: str) -> str | None:
        if link in self.media:
            return self.media[link]
        res = self.client.get(link)
        if res.status_code != 200:
            print(f"  missing on disk, left out: {link}")
            self.media[link] = None
            return None
        mime = res.headers.get("content-type", "")
        video = mime.startswith("video/")
        if not (video or mime.startswith("image/")):
            print(f"  not an image or video ({mime}), left out: {link}")
            self.media[link] = None
            return None
        name = link.removeprefix("/api/").replace("/", "-") + (".mp4" if video else ".webp")
        dst = self.out / "media" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.is_file():   # files never change once stored (assets are kept by their sha256)
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / "source"
                src.write_bytes(res.content)
                _ffmpeg(self.ffmpeg, src, dst, video, rendered=link.startswith("/api/stories/"))
            print(f"  {link}: {len(res.content) // 1024} KB -> {dst.stat().st_size // 1024} KB")
        self.media[link] = f"{PUBLIC_PREFIX}/media/{name}"
        return self.media[link]

    def run(self) -> None:
        for route in GLOBAL_ROUTES:
            self.save(route, self.get(route))
        board = self.get("board") or []
        story_ids = sorted({row["id"] for row in board})
        for sid in story_ids:
            print(f"story {sid}")
            for suffix in STORY_ROUTES:
                data = self.get(f"stories/{sid}{suffix}")
                if data is not None:
                    self.save(f"stories/{sid}{suffix}", data)
        self.save("replay", {"stories": self.replay_stories(story_ids)})
        meta = {"exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "stories": story_ids}
        self.save("meta", meta)
        used = {Path(url).name for url in self.media.values() if url}
        for old in (self.out / "media").glob("*") if (self.out / "media").is_dir() else []:
            if old.name not in used:
                old.unlink()   # left from an earlier snapshot

    def replay_stories(self, story_ids: list[int]) -> list[dict[str, Any]]:
        """Stories that reached a written script, with the trend each was opened from (None without a db)."""
        ready = []
        for sid in story_ids:
            drafts = self.get(f"stories/{sid}/drafts") or {}
            if (drafts.get("artifacts") or {}).get("voiceover_script"):
                studio = self.get(f"stories/{sid}/studio") or {}
                ready.append({"id": sid, "title": (self.get(f"stories/{sid}") or {}).get("title"),
                              "video": bool(studio.get("video")), "trend": None})
        if self.db is None or not ready:
            return ready
        with self.db.session() as s:
            triggers = {t["story_id"]: t for t in s.all("Q98_demo_story_triggers", story_ids=[r["id"] for r in ready])}
            for r in ready:
                t = triggers.get(r["id"])
                if t is None:
                    continue
                history = s.all("Q99_demo_trend_history", key=t["trend_key"], until=t["decided_at"])
                r["trend"] = {"id": t["id"], "trend_name": t["trend_name"], "score": t["score"], "signals": t["signals"],
                              "triggered_at": t["triggered_at"], "story_id": None,
                              "history": [{"at": h["observed_at"], "tweet_count": h["tweet_count"], "rank": h["rank"]}
                                          for h in history]}
        # Timestamps as ISO text, like the API sends them.
        return json.loads(json.dumps(ready, default=lambda o: o.isoformat() if hasattr(o, "isoformat") else str(o)))


def main(argv: list[str] | None = None) -> int:
    from fastapi.testclient import TestClient

    from .api.app import create_app
    from .db import Database

    parser = argparse.ArgumentParser(description="Export a read-only snapshot for the online demo.")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--ffmpeg", default=None, help="ffmpeg executable (default: FFMPEG setting, then PATH)")
    args = parser.parse_args(argv)
    ffmpeg = args.ffmpeg or setting("FFMPEG", args.env_file, "") or shutil.which("ffmpeg")
    if not ffmpeg:
        parser.error("ffmpeg not found: pass --ffmpeg or set FFMPEG in .env")
    if args.out.exists():
        # Fresh data each time, so nothing stale is left behind; but only ever replace an old snapshot.
        if any(args.out.iterdir()) and not (args.out / "data" / "meta.json").is_file():
            parser.error(f"{args.out} is not empty and is not an earlier snapshot; pick another --out")
        shutil.rmtree(args.out / "data", ignore_errors=True)
    app = create_app(database_url=setting("DATABASE_URL_API", args.env_file),
                     reviewer=setting("REVIEWER_NAME", args.env_file))
    db = Database(setting("DATABASE_URL_API", args.env_file))
    try:
        with TestClient(app) as client:
            Exporter(client, args.out, ffmpeg, db).run()
    finally:
        db.close()
    size = sum(p.stat().st_size for p in args.out.rglob("*") if p.is_file())
    print(f"Snapshot written to {args.out} ({size / 1_048_576:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
