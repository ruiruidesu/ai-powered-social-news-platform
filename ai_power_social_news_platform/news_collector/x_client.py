"""Minimal X API v2 read client (standard library only).

Returns raw JSON unchanged. Error messages carry the HTTP status only, never
the token or the server's response body.
"""

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from ..config import XSettings


API_BASE = "https://api.x.com/2"

# Fields requested from recent search, so posts arrive in the raw
# data/includes/meta shape the Text Summarizer already accepts.
SEARCH_FIELDS = {
    "tweet.fields": "created_at,lang,author_id,public_metrics,attachments,entities,conversation_id",
    "expansions": "author_id,attachments.media_keys",
    "user.fields": "username,name,verified,public_metrics",
    "media.fields": "type,url,preview_image_url,duration_ms,width,height",
}


class XApiError(RuntimeError):
    """X API request failed; status is kept, response body is not."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class XClient:
    """Read-only calls used by the News Collector: Trends and recent search."""

    def __init__(self, settings: XSettings, *, timeout: float = 30.0) -> None:
        self._settings = settings
        self.timeout = timeout

    def get_trends(self, woeid: int, *, max_trends: int = 50) -> dict[str, Any]:
        """GET /2/trends/by/woeid/{woeid}; billed per request."""
        if not 1 <= max_trends <= 50:
            raise ValueError("max_trends must be between 1 and 50.")
        return self._get(f"/trends/by/woeid/{int(woeid)}", {
            "max_trends": max_trends, "trend.fields": "trend_name,tweet_count",
        })

    def search_recent(self, query: str, *, max_results: int = 50) -> dict[str, Any]:
        """GET /2/tweets/search/recent, one page; billed per post read."""
        if not query.strip():
            raise ValueError("Search query must not be blank.")
        if not 10 <= max_results <= 100:
            raise ValueError("max_results must be between 10 and 100.")
        return self._get("/tweets/search/recent", {
            "query": query, "max_results": max_results, "sort_order": "relevancy", **SEARCH_FIELDS,
        })

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        request = Request(
            f"{API_BASE}{path}?{urlencode(params)}",
            headers={"Authorization": f"Bearer {self._settings.bearer_token}",
                     "User-Agent": "ai-power-social-news-platform"},
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            hint = {401: "token not accepted", 402: "insufficient credits", 403: "access not permitted",
                    429: "rate limited"}.get(exc.code, "request failed")
            raise XApiError(f"X API {path}: HTTP {exc.code} ({hint}).", exc.code) from None
        except (URLError, TimeoutError) as exc:
            raise XApiError(f"X API {path}: network error ({type(exc).__name__}).") from None
        if not isinstance(payload, dict):
            raise XApiError(f"X API {path}: unexpected response shape.")
        return payload
