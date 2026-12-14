"""Start the API on this computer only (127.0.0.1)."""

import argparse
from pathlib import Path

import uvicorn

from ..config import setting
from .app import create_app

ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Social News Desk API")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    args = parser.parse_args(argv)
    app = create_app(database_url=setting("DATABASE_URL_API", args.env_file),
                     reviewer=setting("REVIEWER_NAME", args.env_file),
                     daily_budget_usd=float(setting("DAILY_BUDGET_USD", args.env_file, "5")))
    uvicorn.run(app, host="127.0.0.1", port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
