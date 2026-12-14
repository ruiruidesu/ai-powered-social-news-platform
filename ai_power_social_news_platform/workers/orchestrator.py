"""Orchestrator: moves stories along and queues work; never does the work itself.

One tick:
1. Expired leases (crashed workers) are failed and retried, or marked dead.
2. A Trends pull is queued when the last one is older than the interval
   (desk_settings.trends_interval_minutes if set in the frontend, else .env).
3. Stories in `collecting` get a collect job, `verifying` a verify job,
   `writing` a write job.
4. `collected` stories move to `awaiting_selection` (the person picks posts).
5. `verified` stories move on to `writing` only if nothing was refuted and at
   most half the claims lack evidence; otherwise they wait for the person.
6. `written` stories move to `in_review` (text only: there is no video step yet).
7. Stories whose job died move to `failed` for the person to decide.
"""

import logging
from datetime import datetime, timedelta, timezone

from ..db import Database
from ..evidence_provider.gemini_verifier import verification_passes

log = logging.getLogger("newsdesk.orchestrator")
ACTOR = "orchestrator"


def tick(db: Database, *, trends_interval: timedelta, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(timezone.utc)
    counts = {"reclaimed": 0, "trends_queued": 0, "jobs_queued": 0, "awaiting_selection": 0,
              "writing": 0, "in_review": 0, "failed": 0}
    with db.session() as s:
        counts["reclaimed"] = len(s.all("Q02_reclaim_expired_leases"))

    with db.session() as s:
        state = s.one("Q31_trends_state")
        # The interval chosen in the frontend wins; trends_interval (from .env) is the default.
        if state["trends_interval_minutes"] is not None:
            trends_interval = timedelta(minutes=state["trends_interval_minutes"])
        if not state["pending"] and (state["last_success"] is None or now - state["last_success"] >= trends_interval):
            s.sql("INSERT INTO stage_runs (stage) VALUES ('trends')")
            counts["trends_queued"] = 1

    for status, stage in (("collecting", "collect"), ("verifying", "verify"), ("writing", "write")):
        with db.session() as s:
            for row in s.all("Q28_stories_needing_stage", status=status, stage=stage):
                if s.one("Q29_enqueue", story_id=row["id"], stage=stage):
                    counts["jobs_queued"] += 1

    with db.session() as s:
        for row in s.sql("SELECT id FROM stories WHERE status = 'collected' ORDER BY id"):
            s.sql("SELECT set_story_status(%(id)s, 'awaiting_selection', %(by)s)", id=row["id"], by=ACTOR)
            counts["awaiting_selection"] += 1

    with db.session() as s:
        for row in s.all("Q63_verified_stories"):
            tally = (row["supported"], row["refuted"], row["not_enough_info"])
            if verification_passes(*tally):
                s.sql("SELECT set_story_status(%(id)s, 'writing', %(by)s, %(note)s)", id=row["id"], by=ACTOR,
                      note="verification passed: %s supported, %s refuted, %s not enough info" % tally)
                counts["writing"] += 1

    with db.session() as s:   # the person sent the drafts back: write again (their note goes to the writer)
        for row in s.sql("SELECT id FROM stories WHERE status = 'changes_requested' ORDER BY id"):
            s.sql("SELECT set_story_status(%(id)s, 'writing', %(by)s, %(note)s)", id=row["id"], by=ACTOR,
                  note="rewrite requested")
            counts["writing"] += 1

    with db.session() as s:
        for row in s.sql("SELECT id FROM stories WHERE status = 'written' ORDER BY id"):
            s.sql("SELECT set_story_status(%(id)s, 'in_review', %(by)s, %(note)s)", id=row["id"], by=ACTOR,
                  note="text only: no video step yet")
            counts["in_review"] += 1

    with db.session() as s:
        for row in s.all("Q30_stories_with_dead_runs"):
            s.sql("SELECT set_story_status(%(id)s, 'failed', %(by)s, %(note)s)", id=row["id"], by=ACTOR,
                  note=f"a {row['status']} job failed 4 times")
            counts["failed"] += 1

    if any(counts.values()):
        log.info("tick: %s", ", ".join(f"{k}={v}" for k, v in counts.items() if v))
    return counts
