"""Start the API.

    python -m ai_power_social_news_platform.api                    # this computer only (127.0.0.1)
    python -m ai_power_social_news_platform.api --host 0.0.0.0     # in a container: needs a login set

Anywhere other than 127.0.0.1 the API refuses to start without NEWSDESK_PASSWORD_HASH and
NEWSDESK_SESSION_SECRET (python -m ai_power_social_news_platform.api.auth set-password).
"""

import argparse
import sys
from pathlib import Path

import uvicorn

from ..config import setting
from .app import create_app
from .auth import auth_from_settings, require_auth_off_loopback

ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Social News Desk API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--behind-proxy", action="store_true",
                        help="Trust X-Forwarded-* headers from the reverse proxy (Caddy in docker compose)")
    args = parser.parse_args(argv)
    try:
        auth = auth_from_settings(setting("NEWSDESK_PASSWORD_HASH", args.env_file, ""),
                                  setting("NEWSDESK_SESSION_SECRET", args.env_file, ""))
        require_auth_off_loopback(args.host, auth)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    app = create_app(database_url=setting("DATABASE_URL_API", args.env_file),
                     reviewer=setting("REVIEWER_NAME", args.env_file),
                     daily_budget_usd=float(setting("DAILY_BUDGET_USD", args.env_file, "5")), auth=auth)
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=args.behind_proxy,
                forwarded_allow_ips="*" if args.behind_proxy else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
