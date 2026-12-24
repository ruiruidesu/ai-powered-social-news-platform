"""The Monitoring page's numbers (read only). What each one counts is described at its query (Q102-Q108)."""

from statistics import median
from typing import Any

from .database import Database


def _rate(part: int, whole: int) -> float | None:
    """None when there is nothing to divide by: "no data" is not 0%."""
    return round(part / whole, 4) if whole else None


def metrics(db: Database, days: int) -> dict[str, Any]:
    with db.session() as s:
        stages = s.all("Q102_metrics_stages", days=days)
        queue = s.all("Q103_metrics_queue")
        stories = s.one("Q104_metrics_stories", days=days)
        published = s.all("Q105_metrics_end_to_end", days=days)
        tools = s.all("Q106_metrics_tools", days=days)
        tokens = s.all("Q107_metrics_tokens", days=days)
        since = s.one("Q108_metrics_recording_since")["since"]
    for r in stages:
        r["failed_rate"] = _rate(r["failed_attempts"], r["attempts"])
        r["retry_rate"] = _rate(r["jobs_retried"], r["jobs"])
    for r in tools:
        r["failure_rate"] = _rate(r["failures"], r["calls"])
    jobs, succeeded, retried = (sum(r[k] for r in stages) for k in ("jobs", "jobs_succeeded", "jobs_retried"))
    # A story the person dropped is a decision, not a failure, so it is in neither side of the rate.
    stories["success_rate"] = _rate(stories["published"], stories["published"] + stories["failed"])
    return {
        "days": days,
        "stages": sorted(stages, key=lambda r: (r["median_s"] is None, -(r["median_s"] or 0), r["stage"])),
        "jobs": {"finished": jobs, "succeeded": succeeded, "retried": retried,
                 "success_rate": _rate(succeeded, jobs), "retry_rate": _rate(retried, jobs)},
        "queue": sorted(queue, key=lambda r: r["stage"]),
        "stories": stories,
        "end_to_end": {"median_s": median(r["total_s"] for r in published) if published else None,
                       "median_person_s": median(r["person_s"] for r in published) if published else None,
                       "stories": published},
        "tools": sorted(tools, key=lambda r: (-r["failure_rate"], r["tool"])),
        "tokens": sorted(tokens, key=lambda r: -((r["input_tokens"] or 0) + (r["output_tokens"] or 0)
                                                 + (r["thinking_tokens"] or 0))),
        "x_usd": round(sum(r["x_usd"] for r in stages), 4),
        "recording_since": since,
    }
