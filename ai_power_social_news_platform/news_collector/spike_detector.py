"""Detect trends that surge and keep rising across stored Trends snapshots.

Pure computation: no network, database or clock. Given the same snapshots it
always returns the same candidates, so thresholds can be tuned offline.
"""

import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..contracts import TrendSnapshot


@dataclass(frozen=True)
class SpikeConfig:
    """Thresholds; every value can be tuned without code changes elsewhere."""

    window_hours: float = 6.0   # how far back to compare
    min_streak: int = 2         # consecutive snapshots in which the trend rose
    min_growth: float = 2.0     # tweet_count multiple since first seen in window
    min_rank_jump: int = 10     # places climbed since first seen in window
    max_candidates: int = 3
    search_suffix: str = "-is:retweet lang:en"


@dataclass(frozen=True)
class TrendRow:
    trend_name: str
    rank: int
    tweet_count: int | None


@dataclass(frozen=True)
class TrendCandidate:
    """A trend worth collecting posts for, with the signals that triggered it."""

    key: str                    # normalized name, used for de-duplication
    trend_name: str             # name as shown in the latest snapshot
    query: str                  # suggested X recent-search query
    score: float
    observed_at: datetime
    first_seen: datetime        # first sighting inside the window
    rank: int
    tweet_count: int | None
    signals: dict[str, Any] = field(default_factory=dict)


def normalize_trend_name(name: str) -> str:
    """'#Earthquake', ' earthquake ' and 'EARTHQUAKE' compare as the same trend."""
    text = unicodedata.normalize("NFKC", name).strip().lstrip("#")
    return re.sub(r"\s+", " ", text).casefold()


def parse_trends(payload: Any) -> dict[str, TrendRow]:
    """Map normalized name -> row; rank is the 1-based position in X's list."""
    items = payload.get("data", []) if isinstance(payload, dict) else payload
    rows: dict[str, TrendRow] = {}
    if not isinstance(items, list):
        return rows
    for position, item in enumerate(items, 1):
        name = item.get("trend_name") if isinstance(item, dict) else None
        if not isinstance(name, str) or not name.strip():
            continue
        count = item.get("tweet_count")
        count = count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None
        rows.setdefault(normalize_trend_name(name), TrendRow(name.strip(), position, count))
    return rows


def build_query(trend_name: str, suffix: str) -> str:
    name = trend_name.strip().replace('"', "")
    term = name if name.startswith("#") or " " not in name else f'"{name}"'
    return f"{term} {suffix}".strip()


class SpikeDetector:
    def __init__(self, config: SpikeConfig | None = None) -> None:
        self.config = config or SpikeConfig()

    def detect(self, history: Sequence[TrendSnapshot]) -> list[TrendCandidate]:
        if not history:
            return []
        cfg = self.config
        ordered = sorted(history, key=lambda snapshot: snapshot.observed_at)
        latest_at = ordered[-1].observed_at
        window = [s for s in ordered if s.observed_at >= latest_at - timedelta(hours=cfg.window_hours)]
        tables = [parse_trends(snapshot.trends) for snapshot in window]
        candidates = []
        for key, now in tables[-1].items():
            seen = [i for i, table in enumerate(tables) if key in table]
            first_index = seen[0]
            first = tables[first_index][key]
            streak = self._rising_streak(key, tables)
            new_entry = len(tables) > 1 and key not in tables[0]
            growth = (now.tweet_count / first.tweet_count
                      if now.tweet_count and first.tweet_count else None)
            rank_jump = first.rank - now.rank
            if streak < cfg.min_streak or not (
                new_entry or (growth is not None and growth >= cfg.min_growth)
                or rank_jump >= cfg.min_rank_jump
            ):
                continue
            score = (streak + (math.log2(growth) if growth and growth > 1 else 0.0)
                     + max(rank_jump, 0) / 10 + (1.0 if new_entry else 0.0))
            candidates.append(TrendCandidate(
                key=key, trend_name=now.trend_name, query=build_query(now.trend_name, cfg.search_suffix),
                score=round(score, 3), observed_at=latest_at, first_seen=window[first_index].observed_at,
                rank=now.rank, tweet_count=now.tweet_count,
                signals={"new_entry": new_entry, "rising_streak": streak,
                         "growth_ratio": round(growth, 3) if growth is not None else None,
                         "rank_jump": rank_jump, "snapshots_in_window": len(window)},
            ))
        candidates.sort(key=lambda c: (-c.score, c.rank))
        return candidates[: cfg.max_candidates]

    @staticmethod
    def _rising_streak(key: str, tables: list[dict[str, TrendRow]]) -> int:
        """Count consecutive latest intervals in which the trend rose.

        Appearing in the list counts as one rise and ends the streak (nothing
        earlier to compare). Without tweet counts, a better rank counts as a rise.
        """
        streak = 0
        for index in range(len(tables) - 1, 0, -1):
            current, previous = tables[index].get(key), tables[index - 1].get(key)
            if current is None:
                break
            if previous is None:
                streak += 1
                break
            if current.tweet_count is not None and previous.tweet_count is not None:
                rose = current.tweet_count > previous.tweet_count
            else:
                rose = current.rank < previous.rank
            if not rose:
                break
            streak += 1
        return streak
