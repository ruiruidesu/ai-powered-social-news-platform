"""Agent 01 — News Collector: detect surging trends and collect raw X posts."""

from collections.abc import Callable, Sequence
from copy import deepcopy
from datetime import datetime, timezone

from ..contracts import CollectedPosts, JSONRecord, TrendSnapshot, XTrendsJSON
from .spike_detector import SpikeDetector, TrendCandidate
from .x_client import XClient


# Reposts and quotes spread a story further than likes, so they weigh more.
ENGAGEMENT_WEIGHTS = {"like_count": 1.0, "reply_count": 1.0, "retweet_count": 2.0, "quote_count": 2.0}


class NoSpikeDetected(LookupError):
    """No trend in the supplied snapshots meets the spike thresholds."""


def engagement_score(post: JSONRecord) -> float:
    metrics = post.get("public_metrics") or {}
    return sum(weight * float(metrics.get(name) or 0) for name, weight in ENGAGEMENT_WEIGHTS.items())


def rank_posts(raw: JSONRecord, *, top_k: int, query: str, collected_at: datetime) -> CollectedPosts:
    """Keep the top_k posts by engagement in the raw data/includes/meta shape.

    Post objects are not rewritten. includes.users/media are narrowed to the
    kept posts; X's own meta is kept and a readable meta.source is added.
    """
    posts = [post for post in raw.get("data", []) if isinstance(post, dict)]
    kept = sorted(posts, key=engagement_score, reverse=True)[:top_k]
    authors = {str(post.get("author_id")) for post in kept}
    media_keys = {key for post in kept for key in (post.get("attachments") or {}).get("media_keys", [])}
    includes = deepcopy(raw.get("includes") or {})
    if "users" in includes:
        includes["users"] = [user for user in includes["users"] if str(user.get("id")) in authors]
    if "media" in includes:
        includes["media"] = [item for item in includes["media"] if item.get("media_key") in media_keys]
    meta = deepcopy(raw.get("meta") or {})
    meta.setdefault("source", f"X API recent search, query: {query}, collected {collected_at.isoformat()}")
    result: CollectedPosts = {"data": deepcopy(kept), "includes": includes, "meta": meta}
    result["collection"] = {  # type: ignore[typeddict-unknown-key]  # extension field, kept with the raw data
        "query": query, "collected_at": collected_at.isoformat(), "returned": len(posts),
        "kept": len(kept), "ranking": "weighted public_metrics", "weights": ENGAGEMENT_WEIGHTS,
    }
    return result


class NewsCollector:
    """Find events behind rising trends and return valuable raw X posts.

    detect(): pure spike detection over stored Trends snapshots (no cost).
    collect(): one recent-search call for a trend or a manually chosen keyword.
    run(): the Orchestrator contract, detect then collect the top candidate.
    Scheduling, snapshot storage and spending caps live in trend_monitor.py.
    """

    def __init__(
        self, client: XClient | None = None, detector: SpikeDetector | None = None, *,
        max_results: int = 50, top_k: int = 20,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.client = client
        self.detector = detector or SpikeDetector()
        self.max_results = max_results
        self.top_k = top_k
        self.clock = clock

    def detect(self, history: Sequence[TrendSnapshot]) -> list[TrendCandidate]:
        return self.detector.detect(history)

    def collect(self, query: str) -> CollectedPosts:
        if self.client is None:
            raise RuntimeError("News Collector: no X client configured; cannot search posts.")
        raw = self.client.search_recent(query, max_results=self.max_results)
        if not raw.get("data"):
            raise LookupError(f"News Collector: recent search returned no posts for {query!r}.")
        return rank_posts(raw, top_k=self.top_k, query=query, collected_at=self.clock())

    def run(
        self, trends: XTrendsJSON, *, observed_at: datetime,
        history: Sequence[TrendSnapshot] = (),
    ) -> CollectedPosts:
        candidates = self.detect([*history, TrendSnapshot(observed_at, trends)])
        if not candidates:
            raise NoSpikeDetected("News Collector: no surging trend in the supplied snapshots.")
        return self.collect(candidates[0].query)
