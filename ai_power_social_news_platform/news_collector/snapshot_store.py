"""SQLite storage for Trends snapshots, triggers and post-read spending.

Raw Trends JSON is stored unchanged; per-trend rows are a queryable copy for
analysis and charts. All times are stored as timezone-aware UTC ISO strings.
"""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from ..contracts import TrendSnapshot, XTrendsJSON
from .spike_detector import TrendCandidate, parse_trends


SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY,
    woeid INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    raw_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS snapshots_by_time ON snapshots (woeid, observed_at);
CREATE TABLE IF NOT EXISTS trend_rows (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
    rank INTEGER NOT NULL,
    trend_name TEXT NOT NULL,
    trend_key TEXT NOT NULL,
    tweet_count INTEGER
);
CREATE TABLE IF NOT EXISTS triggers (
    id INTEGER PRIMARY KEY,
    woeid INTEGER NOT NULL,
    trend_key TEXT NOT NULL,
    trend_name TEXT NOT NULL,
    query TEXT NOT NULL,
    score REAL NOT NULL,
    signals_json TEXT NOT NULL,
    triggered_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS post_reads (
    read_at TEXT NOT NULL,
    count INTEGER NOT NULL,
    query TEXT NOT NULL
);
"""


def _utc(moment: datetime) -> str:
    if moment.tzinfo is None:
        raise ValueError("Datetimes must be timezone-aware.")
    # Fixed precision keeps string comparison in SQL equal to time order.
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


class SnapshotStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)

    def save_snapshot(self, woeid: int, snapshot: TrendSnapshot) -> int:
        with closing(self._connect()) as db, db:
            cursor = db.execute(
                "INSERT INTO snapshots (woeid, observed_at, raw_json) VALUES (?, ?, ?)",
                (woeid, _utc(snapshot.observed_at), json.dumps(snapshot.trends, ensure_ascii=False)),
            )
            snapshot_id = cursor.lastrowid
            db.executemany(
                "INSERT INTO trend_rows (snapshot_id, rank, trend_name, trend_key, tweet_count) VALUES (?, ?, ?, ?, ?)",
                [(snapshot_id, row.rank, row.trend_name, key, row.tweet_count)
                 for key, row in parse_trends(snapshot.trends).items()],
            )
        return snapshot_id

    def history(self, woeid: int, since: datetime) -> list[TrendSnapshot]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT observed_at, raw_json FROM snapshots WHERE woeid = ? AND observed_at >= ? ORDER BY observed_at",
                (woeid, _utc(since)),
            ).fetchall()
        return [TrendSnapshot(datetime.fromisoformat(at), _load(raw)) for at, raw in rows]

    def last_triggered(self, woeid: int, trend_key: str) -> datetime | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT MAX(triggered_at) FROM triggers WHERE woeid = ? AND trend_key = ?", (woeid, trend_key),
            ).fetchone()
        return datetime.fromisoformat(row[0]) if row and row[0] else None

    def record_trigger(self, woeid: int, candidate: TrendCandidate, at: datetime) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO triggers (woeid, trend_key, trend_name, query, score, signals_json, triggered_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (woeid, candidate.key, candidate.trend_name, candidate.query, candidate.score,
                 json.dumps(candidate.signals), _utc(at)),
            )

    def post_reads_since(self, since: datetime) -> int:
        with closing(self._connect()) as db:
            row = db.execute("SELECT COALESCE(SUM(count), 0) FROM post_reads WHERE read_at >= ?", (_utc(since),)).fetchone()
        return int(row[0])

    def record_post_reads(self, count: int, query: str, at: datetime) -> None:
        with closing(self._connect()) as db, db:
            db.execute("INSERT INTO post_reads (read_at, count, query) VALUES (?, ?, ?)", (_utc(at), count, query))


def _load(raw: str) -> XTrendsJSON:
    return json.loads(raw)
