"""The Monitoring page's numbers and a story's run history (read only).

What each number counts is described at its query (Q102-Q110).
"""

from statistics import median
from typing import Any

from .database import Database, NotFound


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


def _tokens(calls: list[dict[str, Any]]) -> int | None:
    """Input, output and thinking together; None when no call reported any."""
    counts = [c[k] for c in calls for k in ("input_tokens", "output_tokens", "thinking_tokens") if c[k] is not None]
    return sum(counts) if counts else None


def story_runs(db: Database, story_id: int) -> dict[str, Any]:
    """What happened to one story: its jobs in order, each with its attempts and their external calls,
    and the answers people look for when it failed."""
    with db.session() as s:
        if s.one("Q55_story_status", story_id=story_id) is None:
            raise NotFound(f"Story {story_id} not found.")
        runs = s.all("Q109_story_runs", story_id=story_id)
        calls = s.all("Q110_story_calls", story_id=story_id)
        since = s.one("Q108_metrics_recording_since")["since"]
    calls_of: dict[int, list[dict[str, Any]]] = {}
    for c in calls:
        calls_of.setdefault(c.pop("run_id"), []).append(c)

    # A job is the chain of attempts from attempt 1 on; asking for the step again starts a new job.
    jobs: list[dict[str, Any]] = []
    current: dict[str, dict[str, Any]] = {}
    for r in runs:
        job = current.get(r["stage"])
        if job is None or r["attempt"] == 1:
            job = current[r["stage"]] = {"stage": r["stage"], "outcome": r["status"], "attempts": []}
            jobs.append(job)
        if r["status"] == "dead":   # not an attempt: the row that says it gave up
            job["outcome"] = "gave_up"
            continue
        job["outcome"] = r["status"]
        made = calls_of.get(r["id"], [])
        ended, started = r["finished_at"], r["started_at"]
        job["attempts"].append({
            **r, "calls": made, "tokens": _tokens(made),
            "duration_s": (ended - started).total_seconds() if ended and started else None,
            # an attempt from before calls were recorded says nothing about its calls
            "calls_recorded": bool(made) or (since is not None and (ended is None or ended >= since))})
    for i, job in enumerate(jobs):
        ran = [a for a in job["attempts"] if a["status"] != "queued"]
        job["retried"] = len(ran) > 1
        job["succeeded_later"] = job["outcome"] == "gave_up" and any(
            j["stage"] == job["stage"] and j["outcome"] == "succeeded" for j in jobs[i + 1:])

    # What is wrong now: the newest job that gave up and was not made good later, or is between attempts.
    failure = None
    for job in reversed(jobs):
        failed = [a for a in job["attempts"] if a["status"] == "failed"]
        if failed and job["outcome"] != "succeeded" and not job["succeeded_later"]:
            last = failed[-1]
            failure = {"stage": job["stage"], "attempt": last["attempt"], "error": last["error"],
                       "gave_up": job["outcome"] == "gave_up"}
            break
    by_use: dict[str, list[dict[str, Any]]] = {}
    for c in calls:
        by_use.setdefault(c["operation"], []).append(c)
    tokens = [{"operation": op, "tokens": n, "calls": len(cs)} for op, cs in by_use.items()
              if (n := _tokens(cs)) is not None]
    return {"jobs": jobs, "failure": failure, "tokens": sorted(tokens, key=lambda t: -t["tokens"]),
            "recording_since": since}
