"""Trend Monitor: one polling cycle, meant to be run by a scheduler (e.g. hourly).

Each run: fetch Trends (or read a saved file) -> store a snapshot -> detect
spikes -> skip trends still in cooldown -> write an alert. Collection only
happens with --collect, within a rolling 24-hour post-read budget.

Manual mode (--keyword) skips Trends and spike detection and collects directly.

    python -m ai_power_social_news_platform.trend_monitor --env-file .env
    python -m ai_power_social_news_platform.trend_monitor --env-file .env --collect
    python -m ai_power_social_news_platform.trend_monitor --env-file .env --keyword "Seattle food festival"
    python -m ai_power_social_news_platform.trend_monitor --trends-file saved_trends.json   # no API call
"""

import argparse
import json
import re
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import XSettings
from .contracts import TrendSnapshot
from .news_collector import NewsCollector, SnapshotStore, SpikeConfig, SpikeDetector, XApiError, XClient
from .news_collector.spike_detector import TrendCandidate

US_WOEID = 23424977


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")[:40] or "trend"


def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def collect_within_budget(
    collector: NewsCollector, store: SnapshotStore, query: str, *, now: datetime,
    budget: int, out_dir: Path, label: str,
) -> Path | None:
    used = store.post_reads_since(now - timedelta(hours=24))
    if used + collector.max_results > budget:
        print(f"  Skipped collection for {label!r}: 24h post-read budget {used}/{budget} would be exceeded.")
        return None
    posts = collector.collect(query)
    store.record_post_reads(posts["collection"]["returned"], query, now)
    path = out_dir / "collected" / f"{stamp(now)}-{slug(label)}" / "posts.json"
    write_json(path, posts)
    print(f"  Collected {posts['collection']['kept']} posts -> {path}")
    return path


def run_cycle(args: argparse.Namespace, *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
              client: XClient | None = None) -> int:
    now = clock()
    needs_api = args.keyword or args.collect or not args.trends_file
    if client is None and needs_api:
        client = XClient(XSettings.from_env(args.env_file))
    config = SpikeConfig(window_hours=args.window_hours)
    collector = NewsCollector(client, SpikeDetector(config), max_results=args.max_results,
                              top_k=args.top_k, clock=clock)
    store = SnapshotStore(args.db)

    if args.keyword:
        print(f"Manual mode: collecting posts for {args.keyword!r} (no trend detection).")
        query = f"{args.keyword} {config.search_suffix}"
        collect_within_budget(collector, store, query, now=now, budget=args.daily_post_budget,
                              out_dir=args.output_dir, label=args.keyword)
        return 0

    if args.trends_file:
        trends = json.loads(Path(args.trends_file).read_text(encoding="utf-8-sig"))
    else:
        trends = client.get_trends(args.woeid, max_trends=50)
    if isinstance(trends, dict) and "data" not in trends:
        raise XApiError("Trends response has no data; nothing stored.")
    store.save_snapshot(args.woeid, TrendSnapshot(now, trends))
    history = store.history(args.woeid, since=now - timedelta(hours=config.window_hours))
    candidates = collector.detect(history)
    print(f"Snapshot stored ({len(history)} in the last {config.window_hours:g}h). Candidates: {len(candidates)}.")

    cooldown = timedelta(hours=args.cooldown_hours)
    for candidate in candidates:
        last = store.last_triggered(args.woeid, candidate.key)
        if last is not None and now - last < cooldown:
            print(f"- {candidate.trend_name}: in cooldown (last triggered {last.isoformat()}).")
            continue
        store.record_trigger(args.woeid, candidate, now)
        alert = args.output_dir / "trend_alerts" / f"{stamp(now)}-{slug(candidate.trend_name)}.json"
        write_json(alert, asdict(candidate))
        print(f"- ALERT {candidate.trend_name} | score {candidate.score} | {format_signals(candidate)}")
        print(f"  Alert saved -> {alert}")
        if args.collect:
            collect_within_budget(collector, store, candidate.query, now=now, budget=args.daily_post_budget,
                                  out_dir=args.output_dir, label=candidate.trend_name)
    return 0


def format_signals(candidate: TrendCandidate) -> str:
    s = candidate.signals
    growth = f"x{s['growth_ratio']}" if s["growth_ratio"] is not None else "n/a"
    return (f"rank #{candidate.rank} (+{s['rank_jump']}), tweets {candidate.tweet_count}, "
            f"growth {growth}, rising {s['rising_streak']} snapshots, new={s['new_entry']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AI Power Social News Platform - Trend Monitor (one cycle)")
    parser.add_argument("--env-file", type=Path, help="Local config file holding X_BEARER_TOKEN")
    parser.add_argument("--db", type=Path, default=Path("state/trends.sqlite3"), help="Snapshot database")
    parser.add_argument("--output-dir", type=Path, default=Path("outputs"), help="Where alerts and posts are written")
    parser.add_argument("--woeid", type=int, default=US_WOEID, help="Trends location (default: United States)")
    parser.add_argument("--trends-file", type=Path, help="Use a saved Trends JSON instead of calling the API")
    parser.add_argument("--keyword", help="Manual mode: collect posts for this keyword, skipping detection")
    parser.add_argument("--collect", action="store_true", help="Collect posts for new alerts (default: alert only)")
    parser.add_argument("--window-hours", type=float, default=6.0, help="Spike comparison window")
    parser.add_argument("--cooldown-hours", type=float, default=24.0, help="Do not re-alert a trend within this time")
    parser.add_argument("--max-results", type=int, default=50, help="Posts read per collection (10-100)")
    parser.add_argument("--top-k", type=int, default=20, help="Posts kept after engagement ranking")
    parser.add_argument("--daily-post-budget", type=int, default=500, help="Max post reads per rolling 24h")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run_cycle(args)
    except (ValueError, OSError, LookupError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
