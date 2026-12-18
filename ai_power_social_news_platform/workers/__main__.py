"""Run a worker loop.

    python -m ai_power_social_news_platform.workers orchestrator [--once]
    python -m ai_power_social_news_platform.workers collector [--once]
    python -m ai_power_social_news_platform.workers writer [--once]
    python -m ai_power_social_news_platform.workers studio [--once]
    python -m ai_power_social_news_platform.workers assets --story ID   (collect one story's assets now)

Settings come from .env (written by db.setup): DATABASE_URL_ORCHESTRATOR,
DATABASE_URL_COLLECTOR, DATABASE_URL_WRITER, X_BEARER_TOKEN, GEMINI_API_KEY and
GEMINI_MODEL (writer: verification and the Text Summarizer), and optionally TRENDS_INTERVAL_MINUTES
(default 30), TRENDS_WOEID (default 23424977, United States), DAILY_BUDGET_USD
(default 5: X API dollars in any 24 h, Trends and post reads together), FFMPEG (path to
ffmpeg.exe if it is not on PATH).

The studio is a process of its own: the video step (fills Dreamina in the Edge window from
open_x_browser.bat; the person clicks Generate) and publishing to X. It logs in as
DATABASE_URL_WRITER (that login also holds news_renderer and news_publisher). Keeping it apart from
the writer means restarting the writer never interrupts a video waiting on a Generate click.
"""

import argparse
import logging
import os
import subprocess
import threading
import time
from datetime import timedelta
from pathlib import Path

from ..config import Settings, XSettings, setting
from ..db import Database

ROOT = Path(__file__).resolve().parents[2]


def code_version() -> str | None:
    if os.environ.get("NEWSDESK_GIT_SHA"):   # set in the Docker image, which has no .git
        return os.environ["NEWSDESK_GIT_SHA"][:12]
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Social News Desk background worker")
    parser.add_argument("worker", choices=["orchestrator", "collector", "writer", "studio", "assets"])
    parser.add_argument("--story", type=int, help="assets: the story to collect for")
    parser.add_argument("--once", action="store_true", help="Run one pass and exit")
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--poll-seconds", type=float, default=10.0)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    for noisy in ("httpx", "httpx2", "google_genai"):  # one line per request; failures still show
        logging.getLogger(noisy).setLevel(logging.WARNING)
    env = args.env_file

    if args.worker == "orchestrator":
        from .orchestrator import tick

        db = Database(setting("DATABASE_URL_ORCHESTRATOR", env))
        interval = timedelta(minutes=float(setting("TRENDS_INTERVAL_MINUTES", env, "30")))
        step = lambda: tick(db, trends_interval=interval)  # noqa: E731
    elif args.worker == "assets":
        from ..asset_collector import AssetGatherer
        from .writer import Writer

        if args.story is None:
            parser.error("assets needs --story ID")
        db = Database(setting("DATABASE_URL_WRITER", env))
        try:
            print(Writer(db, None, None, assets=AssetGatherer()).gather_assets(args.story))  # type: ignore[arg-type]
        finally:
            db.close()
        return 0
    elif args.worker == "writer":
        from ..asset_collector import AssetGatherer
        from ..asset_collector.video_review import GeminiVideoReviewer
        from ..evidence_provider.gemini_verifier import GeminiVerifier
        from ..text_summarizer import GeminiLLMClient, TextSummarizerAgent
        from .writer import Writer

        db = Database(setting("DATABASE_URL_WRITER", env))
        gemini = Settings.from_env(env)
        writer = Writer(db, GeminiVerifier(gemini), TextSummarizerAgent(GeminiLLMClient(gemini)),
                        assets=AssetGatherer(), videos=GeminiVideoReviewer(gemini), code_version=code_version())
        # Assets jobs on a thread of their own, with their own gatherer and browser, so post media
        # shows up while verification is still running.
        collector_of_assets = Writer(db, None, None, assets=AssetGatherer(),  # type: ignore[arg-type]
                                     code_version=code_version())
        poll = args.poll_seconds

        def assets_loop() -> None:
            while True:
                try:
                    collector_of_assets.run_assets_once()
                except Exception as exc:   # e.g. the database restarting; try again next poll
                    logging.getLogger("newsdesk.writer").warning("assets loop: %s", exc)
                time.sleep(poll)

        threading.Thread(target=assets_loop, name="assets", daemon=True).start()
        step = writer.run_once
    elif args.worker == "studio":
        db = Database(setting("DATABASE_URL_WRITER", env))
        studio = make_studio(db, env)
        if args.once:
            step = studio.run_once
        else:
            # Video and publishing each on a thread of their own: a video job waits on the person's
            # Generate click for minutes or hours, and publishing must not wait behind it.
            for name, stages in (("studio-render", ("render",)), ("studio-publish", ("publish",))):
                threading.Thread(target=studio_loop(studio, stages, args.poll_seconds), name=name,
                                 daemon=True).start()
            step = lambda: None  # noqa: E731  (the threads do the work)
    else:
        from ..news_collector.x_client import XClient
        from .collector import Collector, CollectorConfig

        db = Database(setting("DATABASE_URL_COLLECTOR", env))
        config = CollectorConfig(woeid=int(setting("TRENDS_WOEID", env, "23424977")),
                                 daily_budget_usd=float(setting("DAILY_BUDGET_USD", env, "5")))
        collector = Collector(db, XClient(XSettings.from_env(env)), config, code_version=code_version())
        step = collector.run_once

    logging.getLogger("newsdesk").info("%s started", args.worker)
    try:
        while True:
            step()
            if args.once:
                return 0
            time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        return 0
    finally:
        db.close()


def make_studio(db: Database, env):
    """The Studio with its real tools: Dreamina in the person's Edge, ffmpeg, Post Creator."""
    from ..post_creator.agent import PostCreator
    from ..post_creator.publisher import XWebPublisher
    from ..post_creator.x_browser import PlaywrightXDriver
    from ..video_maker.dreamina import find_ffmpeg, follow_video, join_videos, make_video, regenerations
    from .studio import Studio

    def ffmpeg() -> str:
        return find_ffmpeg(setting("FFMPEG", env, None) or None)

    def make(plan, **kw):
        return make_video(plan, ffmpeg=ffmpeg(), **kw)

    def join(paths, dest):
        join_videos(ffmpeg(), paths, dest)

    def no_prompt(message: str) -> str:
        raise RuntimeError(f"the X window needs attention: {message.strip()}")

    def driver():
        return PlaywrightXDriver(ROOT / "state" / "x_browser_profile", cdp_url="http://127.0.0.1:9333",
                                 pause=no_prompt)

    publisher = XWebPublisher(driver, ROOT / "state" / "publish_log")
    return Studio(db, make_video=make, join=join, follow=follow_video, watch=regenerations,
                  publish=lambda draft, approval: PostCreator(publisher).run(draft, approval),
                  code_version=code_version())


def studio_loop(studio, stages: tuple[str, ...], poll: float):
    def run() -> None:
        while True:
            try:
                studio.run_once(stages)
            except Exception as exc:   # e.g. the database restarting; try again next poll
                logging.getLogger("newsdesk.studio").warning("studio loop: %s", exc)
            time.sleep(poll)
    return run


if __name__ == "__main__":
    raise SystemExit(main())
