"""Orchestrator: moves stories along and queues work; never does the work itself.

One tick:
1. Expired leases (crashed workers) are failed and retried, or marked dead.
2. A Trends pull is queued when the last one is older than the interval
   (desk_settings.trends_interval_minutes if set in the frontend, else .env), unless the person
   paused it in the frontend (desk_settings.trends_paused).
3. Stories in `collecting` get a collect job, `verifying` a verify job,
   `writing` a write job. A story gets an assets job when its picked posts
   are confirmed and again when a verification finishes.
4. `collected` stories move to `awaiting_selection` (the person picks posts).
5. `verified` stories wait for the person: they pick the assets for the video
   (and read the verdicts), then start writing.
6. `written` stories wait for the person to confirm the script (start creation)
   or ask for a rewrite; `changes_requested` moves back to `writing`.
7. `rendering` gets a render job (the studio fills Dreamina and waits for the person's
   Generate); `rendered` moves to `in_review`, where the person watches the video.
   `approved` moves to `publishing`, which gets a publish job.
8. Stories whose job died move to `failed` for the person to decide.
"""

import logging
from datetime import datetime, timedelta, timezone

from ..db import Database

log = logging.getLogger("newsdesk.orchestrator")
ACTOR = "orchestrator"


def tick(db: Database, *, trends_interval: timedelta, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    counts = {"reclaimed": 0, "trends_queued": 0, "jobs_queued": 0, "awaiting_selection": 0,
              "writing": 0, "failed": 0}
    with db.session() as s:
        counts["reclaimed"] = len(s.all("Q02_reclaim_expired_leases"))

    with db.session() as s:
        state = s.one("Q31_trends_state")
        # The interval chosen in the frontend wins; trends_interval (from .env) is the default.
        if state["trends_interval_minutes"] is not None:
            trends_interval = timedelta(minutes=state["trends_interval_minutes"])
        # Paused in the frontend: no scheduled pull (Refresh now still queues one; the collector runs it).
        if (not state["trends_paused"] and not state["pending"]
                and (state["last_success"] is None or now - state["last_success"] >= trends_interval)):
            s.sql("INSERT INTO stage_runs (stage) VALUES ('trends')")
            counts["trends_queued"] = 1

    # Moves that need no one come first, so the job for the new status is queued in the same tick.
    for src, dst in (("rendered", "in_review"), ("approved", "publishing")):
        with db.session() as s:
            for row in s.sql("SELECT id FROM stories WHERE status = %(src)s ORDER BY id", src=src):
                s.sql("SELECT set_story_status(%(id)s, %(to)s, %(by)s)", id=row["id"], to=dst, by=ACTOR)
                counts[dst] = counts.get(dst, 0) + 1

    for status, stage in (("collecting", "collect"), ("verifying", "verify"), ("writing", "write"),
                          ("rendering", "render"), ("publishing", "publish")):
        with db.session() as s:
            for row in s.all("Q28_stories_needing_stage", status=status, stage=stage):
                if s.one("Q29_enqueue", story_id=row["id"], stage=stage):
                    counts["jobs_queued"] += 1

    with db.session() as s:
        for row in s.all("Q77_stories_needing_assets"):
            if s.one("Q29_enqueue", story_id=row["id"], stage="assets"):
                counts["jobs_queued"] += 1

    with db.session() as s:
        for row in s.sql("SELECT id FROM stories WHERE status = 'collected' ORDER BY id"):
            s.sql("SELECT set_story_status(%(id)s, 'awaiting_selection', %(by)s)", id=row["id"], by=ACTOR)
            counts["awaiting_selection"] += 1

    with db.session() as s:   # the person sent the drafts back: write again (their note goes to the writer)
        for row in s.sql("SELECT id FROM stories WHERE status = 'changes_requested' ORDER BY id"):
            s.sql("SELECT set_story_status(%(id)s, 'writing', %(by)s, %(note)s)", id=row["id"], by=ACTOR,
                  note="rewrite requested")
            counts["writing"] += 1

    # `written` waits for the editor to confirm the script (reviewer.start_creation); nothing to do here.


    with db.session() as s:
        for row in s.all("Q30_stories_with_dead_runs"):
            s.sql("SELECT set_story_status(%(id)s, 'failed', %(by)s, %(note)s)", id=row["id"], by=ACTOR,
                  note=f"a {row['status']} job failed 4 times")
            counts["failed"] += 1

    if any(counts.values()):
        log.info("tick: %s", ", ".join(f"{k}={v}" for k, v in counts.items() if v))
    return counts
