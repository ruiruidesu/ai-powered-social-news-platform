"""HTTP API for the Social News Desk frontend (reviewer database role only).

    python -m ai_power_social_news_platform.api      # http://127.0.0.1:8000
"""

from .app import create_app

__all__ = ["create_app"]
