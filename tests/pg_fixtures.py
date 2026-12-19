"""Shared fixtures for tests that need a real PostgreSQL database.

These tests run only when NEWSDESK_TEST_ENV points at an .env written by
`python -m ai_power_social_news_platform.db.setup --database newsdesk_test --env-file <path>`
and NEWSDESK_TEST_ADMIN_URL is a superuser URL for the same database (used only
to wipe the tables between tests). Otherwise they are skipped.
"""

import json
import os
import unittest

ENV_FILE = os.environ.get("NEWSDESK_TEST_ENV")
ADMIN_URL = os.environ.get("NEWSDESK_TEST_ADMIN_URL")
requires_pg = unittest.skipUnless(ENV_FILE and ADMIN_URL, "set NEWSDESK_TEST_ENV and NEWSDESK_TEST_ADMIN_URL")


def env() -> dict[str, str]:
    from ai_power_social_news_platform.config import read_env_file

    return read_env_file(ENV_FILE)


def wipe() -> None:
    import psycopg

    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'news'"
            " AND tablename NOT IN ('story_transitions', 'desk_settings')")]
        conn.execute("TRUNCATE " + ", ".join(f"news.{t}" for t in tables) + " RESTART IDENTITY CASCADE")
        conn.execute("UPDATE news.desk_settings SET trends_interval_minutes = NULL, trends_paused = false, updated_by = NULL, updated_at = NULL")


FILLER = [{"trend_name": f"Filler {i}", "tweet_count": 50000} for i in range(5)]
SPIKE_SNAPSHOTS = [
    {"data": FILLER},
    {"data": FILLER + [{"trend_name": "Seattle Center", "tweet_count": 8000}]},
    {"data": [{"trend_name": "Seattle Center", "tweet_count": 41000}] + FILLER},
]
POSTS = {
    "data": [
        {"id": "9001", "text": "Police respond near Seattle Center", "author_id": "501",
         "created_at": "2026-12-10T08:00:00.000Z", "edit_history_tweet_ids": ["9001"],
         "public_metrics": {"like_count": 900, "retweet_count": 300, "reply_count": 40, "quote_count": 5},
         "attachments": {"media_keys": ["3_1"]}},
        {"id": "9002", "text": "Area closed", "author_id": "502", "created_at": "2026-12-10T08:05:00.000Z",
         "edit_history_tweet_ids": ["9002"],
         "public_metrics": {"like_count": 50, "retweet_count": 1, "reply_count": 2, "quote_count": 0}},
    ],
    "includes": {"users": [{"id": "501", "username": "SeattlePulse", "name": "Seattle Pulse", "verified": False}]},
    "meta": {"result_count": 2},
}

PROTAGONIST_POSTS = {
    "data": [
        {"id": "9100", "text": "Crews are working a fire near Seattle Center. Avoid the area.", "author_id": "600",
         "created_at": "2099-01-01T00:00:00.000Z", "edit_history_tweet_ids": ["9100"],
         "public_metrics": {"like_count": 5000, "retweet_count": 2000, "reply_count": 300, "quote_count": 100}},
    ],
    "includes": {"users": [{"id": "600", "username": "SeattlePD", "name": "Seattle Police", "verified": True}]},
    "meta": {"result_count": 1},
}


class FakeX:
    """Stands in for XClient: replays trend snapshots and returns canned posts."""

    def __init__(self, snapshots=SPIKE_SNAPSHOTS, posts=POSTS) -> None:
        self.snapshots, self.posts = snapshots, posts
        self.trend_calls, self.queries, self.calls = 0, [], []
        self.by_query: dict = {}  # first word of a query -> canned response (e.g. "from:OpenAI")

    def get_trends_text(self, woeid, *, max_trends=50):
        payload = self.snapshots[min(self.trend_calls, len(self.snapshots) - 1)]
        self.trend_calls += 1
        return payload, json.dumps(payload, indent=2)  # indented on purpose: stored text must stay exact

    def search_recent_text(self, query, *, max_results=50, sort_order="relevancy", start_time=None, graph=False):
        self.queries.append(query)
        self.calls.append({"query": query, "max_results": max_results, "sort_order": sort_order,
                           "start_time": start_time, "graph": graph})
        payload = self.by_query.get(query.split(" ")[0], self.posts)
        return payload, json.dumps(payload)
