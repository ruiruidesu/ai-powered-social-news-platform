"""Run a worker loop.

    python -m ai_power_social_news_platform.workers orchestrator [--once]
    python -m ai_power_social_news_platform.workers collector [--once]
    python -m ai_power_social_news_platform.workers writer [--once]
    python -m ai_power_social_news_platform.workers assets --story ID   (collect one story's assets now)

Settings come from .env (written by db.setup): DATABASE_URL_ORCHESTRATOR,
DATABASE_URL_COLLECTOR, DATABASE_URL_WRITER, X_BEARER_TOKEN, GEMINI_API_KEY and
GEMINI_MODEL (writer: verification and the Text Summarizer), and optionally TRENDS_INTERVAL_MINUTES
(default 30), TRENDS_WOEID (default 23424977, United States), DAILY_BUDGET_USD
(default 5: X API dollars in any 24 h, Trends and post reads together).
"""

import argparse
import logging
import subprocess
import time
from datetime import timedelta
from pathlib import Path

from ..config import Settings, XSettings, setting
from ..db import Database

ROOT = Path(__file__).resolve().parents[2]


def code_version() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                              text=True, timeout=5).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Social News Desk background worker")
    parser.add_argument("worker", choices=["orchestrator", "collector", "writer", "assets"])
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
        from ..evidence_provider.gemini_verifier import GeminiVerifier
        from ..text_summarizer import GeminiLLMClient, TextSummarizerAgent
        from .writer import Writer

        db = Database(setting("DATABASE_URL_WRITER", env))
        gemini = Settings.from_env(env)
        writer = Writer(db, GeminiVerifier(gemini), TextSummarizerAgent(GeminiLLMClient(gemini)),
                        assets=AssetGatherer(), code_version=code_version())
        step = writer.run_once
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


if __name__ == "__main__":
    raise SystemExit(main())
