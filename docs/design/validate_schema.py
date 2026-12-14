"""Validate schema_v0.sql (v0.2) and access_patterns.sql against a real PostgreSQL.

Evidence that does not rely on reading the design: the database itself must
accept a full story lifecycle, answer every access pattern correctly, and
REFUSE every rule violation below. Also: concurrent claiming, lease recovery,
lossless raw storage, compliance purge, and dump/restore.

    PGHOST=127.0.0.1 PGUSER=postgres PGPASSWORD=... python validate_schema.py
Creates and drops databases news_design / news_restore. Never point it at real data.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import psycopg
from psycopg.types.json import Json

HERE = Path(__file__).parent
ADMIN = dict(host=os.environ.get("PGHOST", "127.0.0.1"), user=os.environ.get("PGUSER", "postgres"),
             password=os.environ.get("PGPASSWORD"), autocommit=True)
DB = "news_design"
SERVICE_PASSWORD = "local-test-only"
SERVICES = {"collector_svc": "news_collector", "verifier_svc": "news_verifier", "writer_svc": "news_writer",
            "renderer_svc": "news_renderer", "publisher_svc": "news_publisher",
            "orchestrator_svc": "news_orchestrator", "reviewer_svc": "news_reviewer"}
results: list[tuple[bool, str, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((bool(ok), name, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))


def sha(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def load_queries() -> dict[str, str]:
    text = (HERE / "access_patterns.sql").read_text()
    blocks = re.split(r"^-- name: (\w+)\s*$", text, flags=re.M)
    return {blocks[i]: blocks[i + 1].strip().rstrip(";") for i in range(1, len(blocks), 2)}


def conn(user: str | None = None, db: str = DB):
    if user is None:
        c = psycopg.connect(dbname=db, **ADMIN)
    else:
        c = psycopg.connect(dbname=db, host=ADMIN["host"], user=user, password=SERVICE_PASSWORD, autocommit=True)
    c.execute("SET search_path = news, public")
    return c


def expect_error(name: str, user: str | None, statements: list[tuple[str, dict]], needle: str) -> None:
    """Run statements in one transaction; PASS only if the database refuses with `needle`."""
    with conn(user) as c:
        try:
            with c.transaction():
                for sql, params in statements:
                    c.execute(sql, params)
            check(False, name, "accepted, should have been refused")
        except psycopg.Error as exc:
            message = str(exc).splitlines()[0]
            check(needle.lower() in message.lower(), name, message[:110])


def setup() -> None:
    with psycopg.connect(dbname="postgres", **ADMIN) as c:
        for db in (DB, "news_restore"):
            c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {DB}")
    with conn() as c:
        c.execute((HERE / "schema_v0.sql").read_text())
        for user, role in SERVICES.items():
            c.execute(f"DO $$ BEGIN CREATE ROLE {user} LOGIN PASSWORD '{SERVICE_PASSWORD}'; "
                      f"EXCEPTION WHEN duplicate_object THEN NULL; END $$")
            c.execute(f"GRANT {role} TO {user}")
            c.execute(f"GRANT CONNECT ON DATABASE {DB} TO {user}")
    check(True, "schema applies cleanly to an empty PostgreSQL database")


def lifecycle(q: dict[str, str]) -> dict:
    ids: dict = {}
    trends_text = '{"meta":{"location":{"woeid":23424977}},  "data":[{"tweet_count":41000,"trend_name":"Seattle Center"}]}'
    with conn("collector_svc") as c:
        snap = c.execute("INSERT INTO trend_snapshots (woeid, observed_at, raw, raw_sha256) "
                         "VALUES (23424977, now(), %s, %s) RETURNING id",
                         (trends_text, sha(trends_text))).fetchone()[0]
        c.execute("INSERT INTO trend_rows VALUES (%s, 1, 'seattle center', 'Seattle Center', 41000)", (snap,))
        trig = c.execute("INSERT INTO trend_triggers (woeid, trend_key, trend_name, score, signals, snapshot_id, triggered_at) "
                         "VALUES (23424977, 'seattle center', 'Seattle Center', 6.2, %s, %s, now()) RETURNING id",
                         (Json({"new_entry": True, "rising_streak": 2}), snap)).fetchone()[0]
        check(c.execute(q["Q04_cooldown_check"], {"woeid": 23424977, "trend_key": "seattle center"}).fetchone()[0] is not None,
              "Q04 cooldown sees the trigger")
    with conn("reviewer_svc") as c:  # semi-automatic: the person opens the story from the trends page
        check([r[0] for r in c.execute(q["Q21_trends_page"]).fetchall()] == [trig], "Q21 trends page lists the undecided spike")
        first = c.execute(q["Q03_open_or_join_story"], {"topic_key": "seattle center", "title": "Seattle Center"}).fetchone()
        again = c.execute(q["Q03_open_or_join_story"], {"topic_key": "seattle center", "title": "Seattle Center"}).fetchone()
        check(first[1] and not again[1] and first[0] == again[0], "Q03 opening the same topic twice joins the open story, no duplicate")
        ids["story"] = story = first[0]
        c.execute("INSERT INTO editorial_decisions (kind, story_id, trigger_id, shown, decided_by) VALUES ('open_story', %s, %s, %s, 'Rui')",
                  (story, trig, Json({"score": 6.2, "rank": 1})))
        check(c.execute(q["Q21_trends_page"]).fetchall() == [], "Q21 a decided spike leaves the trends page")

    with conn("orchestrator_svc") as c:
        c.execute("INSERT INTO stage_runs (story_id, stage) VALUES (%s, 'collect')", (story,))
    with conn("collector_svc") as c:
        job = c.execute(q["Q01_claim_next_job"], {"worker": "collector-1", "lease": "5 minutes", "stage": "collect"}).fetchone()
        check(job and job[1] == story, "Q01 a worker claims the queued job")
        posts = [{"id": "1001", "text": "Police respond near Seattle Center", "author_id": "77",
                  "created_at": "2026-12-08T20:30:00Z", "edit_history_tweet_ids": ["1001"],
                  "public_metrics": {"like_count": 900}},
                 {"id": "1002", "text": "Area around the festival closed", "author_id": "78",
                  "created_at": "2026-12-08T20:41:00Z", "edit_history_tweet_ids": ["1002"]},
                 {"id": "1003", "text": "I heard 5 or 6 shots", "author_id": "79",
                  "created_at": "2026-12-08T20:44:00Z", "edit_history_tweet_ids": ["1003"]},
                 {"id": "1004", "text": "follow me for more news!!", "author_id": "79",
                  "created_at": "2026-12-08T20:50:00Z", "edit_history_tweet_ids": ["1004"]}]
        response_text = json.dumps({"data": posts, "meta": {"result_count": 4, "newest_id": "1004"}}, indent=1)
        for u in ("77", "78", "79"):
            c.execute("INSERT INTO x_users (x_user_id, username, raw) VALUES (%s, %s, %s)", (u, f"user{u}", Json({"id": u})))
        inserted = [c.execute(q["Q05_upsert_post"], {"id": p["id"], "author_id": p["author_id"], "created_at": p["created_at"],
                                                     "initial_id": p["edit_history_tweet_ids"][0], "raw": Json(p),
                                                     "sha": sha(canonical(p))}).fetchone()[1] for p in posts]
        again = c.execute(q["Q05_upsert_post"], {"id": "1001", "author_id": "77", "created_at": posts[0]["created_at"],
                                                 "initial_id": "1001", "raw": Json(posts[0]), "sha": sha(canonical(posts[0]))}).fetchone()[1]
        check(all(inserted) and not again, "Q05 re-collecting a post is idempotent")
        coll = c.execute("INSERT INTO collections (story_id, stage_run_id, query, requested_at, returned, response, response_sha256) "
                         "VALUES (%s, %s, %s, now(), 4, %s, %s) RETURNING id",
                         (story, job[0], '"Seattle Center" -is:retweet lang:en', response_text, sha(response_text))).fetchone()[0]
        ids["collection_text"] = response_text
        for rank, p in enumerate(posts, 1):
            c.execute("INSERT INTO story_posts VALUES (%s, %s, %s, %s, %s)", (story, p["id"], coll, rank, 100 - rank))
        check(c.execute(q["Q06_post_reads_24h"]).fetchone()[0] == 4, "Q06 budget counts billed post reads")
        c.execute("UPDATE stage_runs SET status='succeeded', finished_at=now(), locked_by=NULL, lease_expires_at=NULL WHERE id=%s", (job[0],))
        c.execute("SELECT set_story_status(%s, 'collected', 'collector')", (story,))

    with conn("orchestrator_svc") as c:
        c.execute("SELECT set_story_status(%s, 'awaiting_selection', 'orchestrator')", (story,))
    with conn("reviewer_svc") as c:  # the person picks the posts
        page = c.execute(q["Q22_selection_page"], {"story_id": story}).fetchall()
        check(len(page) == 4 and page[0][4].startswith("Police") and page[0][6] == "user77",
              "Q22 selection page shows candidates with text, metrics and author")
        for post, choice, kind in (("1001", "selected", "select_post"), ("1002", "selected", "select_post"),
                                   ("1003", "selected", "select_post"), ("1004", "rejected", "reject_post")):
            c.execute("UPDATE story_posts SET selection=%s, selected_by='Rui', selected_at=now() WHERE story_id=%s AND x_post_id=%s",
                      (choice, story, post))
            c.execute("INSERT INTO editorial_decisions (kind, story_id, x_post_id, reason_tag, shown, decided_by) "
                      "VALUES (%s, %s, %s, %s, %s, 'Rui')", (kind, story, post, None if kind == "select_post" else "spam", Json({"rank": int(post) - 1000})))
        share = c.execute(q["Q24_decision_agreement"]).fetchone()[0]
        check(share == 1.0, "Q24 shadow-mode agreement: share of picks inside the system's top 5", str(share))
        c.execute("SELECT set_story_status(%s, 'verifying', 'Rui')", (story,))
    with conn("orchestrator_svc") as c:
        c.execute("INSERT INTO stage_runs (story_id, stage) VALUES (%s, 'verify')", (story,))
        check(any(r[0] == story and r[2] == "verifying" for r in c.execute(q["Q23_board"]).fetchall()),
              "Q23 pipeline board shows the story and its stage")
    with conn("verifier_svc") as c:
        run = c.execute(q["Q01_claim_next_job"], {"worker": "verifier-1", "lease": "5 minutes", "stage": "verify"}).fetchone()[0]
        check(len(c.execute(q["Q07_verify_input"], {"story_id": story}).fetchall()) == 3, "Q07 verifier reads only the 3 selected posts, not the rejected one")
        claim = {}
        for key, text, src in (("police", "Police responded near Seattle Center", "1001"),
                               ("closed", "The area around the festival was closed", "1002"),
                               ("shots", "Five or six shots were fired", "1003")):
            claim[key] = c.execute("INSERT INTO claims (story_id, text, stage_run_id) VALUES (%s, %s, %s) RETURNING id",
                                   (story, text, run)).fetchone()[0]
            c.execute("INSERT INTO claim_sources VALUES (%s, %s)", (claim[key], src))
        ev = {}
        for key, url, pub in (("spd", "https://spdblotter.seattle.gov/x", "Seattle Police"),
                              ("local", "https://news.example/closure", "Example Local News")):
            ev[key] = c.execute("INSERT INTO evidence (url, canonical_url, publisher, retrieved_at, content_sha256) "
                                "VALUES (%s, %s, %s, now(), %s) RETURNING id", (url, url, pub, sha(url))).fetchone()[0]
        with c.transaction():
            a1 = c.execute("INSERT INTO claim_assessments (claim_id, stage_run_id, verdict, rationale) "
                           "VALUES (%s, %s, 'supported', 'police blotter') RETURNING id", (claim["police"], run)).fetchone()[0]
            c.execute("INSERT INTO assessment_evidence VALUES (%s, %s, 'supports', 'Officers responded')", (a1, ev["spd"]))
        c.execute("INSERT INTO claim_assessments (claim_id, stage_run_id, verdict, rationale) "
                  "VALUES (%s, %s, 'not_enough_info', 'no independent source')", (claim["shots"], run))
        with c.transaction():
            a3 = c.execute("INSERT INTO claim_assessments (claim_id, stage_run_id, verdict, rationale) "
                           "VALUES (%s, %s, 'refuted', 'closure was a different block') RETURNING id", (claim["closed"], run)).fetchone()[0]
            c.execute("INSERT INTO assessment_evidence VALUES (%s, %s, 'refutes', NULL)", (a3, ev["local"]))
        gate = c.execute(q["Q09_story_gate"], {"story_id": story}).fetchone()
        check(tuple(gate) == (1, 1, 1), "Q09 gate counts supported / refuted / not enough info", str(tuple(gate)))
        c.execute("SELECT set_story_status(%s, 'verified', 'verifier')", (story,))
    ids.update(claim=claim, ev=ev, verify_run=run)

    with conn("orchestrator_svc") as c:
        c.execute("SELECT set_story_status(%s, 'writing', 'orchestrator')", (story,))
        c.execute("INSERT INTO stage_runs (story_id, stage) VALUES (%s, 'write')", (story,))
    with conn("writer_svc") as c:
        rows = c.execute(q["Q08_writer_input"], {"story_id": story}).fetchall()
        check({r[0] for r in rows} == {claim["police"]}, "Q08 writer sees only the supported claim (rule A)")
        wrun = c.execute(q["Q01_claim_next_job"], {"worker": "writer-1", "lease": "5 minutes", "stage": "write"}).fetchone()[0]
        art = c.execute("INSERT INTO artifacts (story_id, kind, stage_run_id, content) VALUES (%s, 'social_post', %s, %s) RETURNING id",
                        (story, wrun, Json({"text": "Seattle police responded near Seattle Center tonight."}))).fetchone()[0]
        c.execute("INSERT INTO artifact_claims VALUES (%s, %s)", (art, claim["police"]))
        c.execute("SELECT set_story_status(%s, 'written', 'writer')", (story,))
    ids["artifact"] = art
    with conn("orchestrator_svc") as c:
        c.execute("SELECT set_story_status(%s, 'in_review', 'orchestrator')", (story,))
        check(any(r[0] == story for r in c.execute(q["Q10_review_queue"]).fetchall()), "Q10 story appears in the review queue")
    with conn("reviewer_svc") as c:
        appr = c.execute("INSERT INTO approvals (story_id, decision, reviewer, draft_sha256) VALUES (%s, 'approved', 'Rui', %s) RETURNING id",
                         (story, sha("draft"))).fetchone()[0]
        c.execute("INSERT INTO approval_artifacts VALUES (%s, %s)", (appr, art))
        c.execute("SELECT set_story_status(%s, 'approved', 'Rui')", (story,))
    with conn("orchestrator_svc") as c:
        c.execute("SELECT set_story_status(%s, 'publishing', 'orchestrator')", (story,))
    with conn("publisher_svc") as c:
        c.execute("INSERT INTO publications (story_id, approval_id, position, text) VALUES (%s, %s, 0, 'main')", (story, appr))
        c.execute("INSERT INTO publications (story_id, approval_id, position, text, evidence_id) VALUES (%s, %s, 1, 'Source: spd', %s)",
                  (story, appr, ev["spd"]))
        c.execute("UPDATE publications SET status='clicked', clicked_at=now() WHERE approval_id=%s", (appr,))
        c.execute("UPDATE publications SET status='done', x_post_id=(9000+position)::text, url='https://x.com/i/status/'||(9000+position), "
                  "confirmed_at=now() WHERE approval_id=%s", (appr,))
        resume = c.execute(q["Q11_publish_resume"], {"approval_id": appr}).fetchall()
        check([r[1] for r in resume] == ["done", "done"], "Q11 publish record shows both steps done")
        c.execute("SELECT set_story_status(%s, 'published', 'publisher')", (story,))
    ids["approval"] = appr
    return ids


def reports(q: dict[str, str], ids: dict) -> None:
    with conn("orchestrator_svc") as c:
        lineage = c.execute(q["Q12_lineage"], {"x_post_id": "9000"}).fetchall()
        check(len(lineage) == 1 and lineage[0][5] == "1001" and lineage[0][4].startswith("https://spdblotter"),
              "Q12 a published post traces back to claim, evidence and source post")
        funnel = dict(c.execute(q["Q13_funnel"]).fetchall())
        check(funnel.get("published") == 1, "Q13 funnel counts the published story")
        rel = {r[0]: r[1:] for r in c.execute(q["Q14_stage_reliability"]).fetchall()}
        check(rel["collect"][0] == 1, "Q14 stage reliability counts runs")
        lat = c.execute(q["Q15_latency"]).fetchone()
        check(lat[0] == 1 and lat[1] is not None, "Q15 trigger-to-published latency computes")
        cost = c.execute(q["Q16_cost_per_published"]).fetchone()
        check(cost[1] == 4 and cost[2] == 1, "Q16 cost inputs: post reads and published count")
        top = c.execute(q["Q17_top_publishers"]).fetchall()
        check(top == [("Seattle Police", 1)], "Q17 only supporting citations of supported claims count", str(top))
        closed = c.execute("SELECT closed_at IS NOT NULL FROM stories WHERE id=%s", (ids["story"],)).fetchone()[0]
        check(closed, "published story is closed, so the topic can open a new story later")
        events = c.execute("SELECT count(*) FROM story_events WHERE story_id=%s", (ids["story"],)).fetchone()[0]
        check(events == 11, "every status change left an event", f"{events} events")

    with conn("verifier_svc") as c:  # re-verification appends; it never edits history
        with c.transaction():
            a = c.execute("INSERT INTO claim_assessments (claim_id, stage_run_id, verdict, rationale) "
                          "VALUES (%s, %s, 'refuted', 'police corrected the report') RETURNING id",
                          (ids["claim"]["police"], ids["verify_run"])).fetchone()[0]
            c.execute("INSERT INTO assessment_evidence VALUES (%s, %s, 'refutes', NULL)", (a, ids["ev"]["spd"]))
        now_rows = c.execute(q["Q08_writer_input"], {"story_id": ids["story"]}).fetchall()
        history = c.execute("SELECT count(*) FROM claim_assessments WHERE claim_id=%s", (ids["claim"]["police"],)).fetchone()[0]
        check(now_rows == [] and history == 2, "re-verification adds a row; writer input follows the newest verdict")


def violations(ids: dict) -> None:
    s, claim, ev = ids["story"], ids["claim"], ids["ev"]
    with conn() as c:
        other = c.execute("INSERT INTO stories (topic_key, title, origin, status) VALUES ('other', 'Other', 'manual', 'verifying') RETURNING id").fetchone()[0]
        bad_appr = c.execute("INSERT INTO approvals (story_id, decision, reviewer, draft_sha256) VALUES (%s, 'changes_requested', 'Rui', %s) RETURNING id",
                             (other, sha("x"))).fetchone()[0]
    with conn() as c:
        empty = c.execute("INSERT INTO stories (topic_key, title, origin, status) VALUES ('nothing-picked', 'N', 'manual', 'awaiting_selection') RETURNING id").fetchone()[0]
    expect_error("refuse verification before any post is selected", "reviewer_svc",
                 [("SELECT set_story_status(%(s)s, 'verifying', 'Rui')", {"s": empty})], "no selected posts")
    expect_error("refuse a selection decision that names no post", "reviewer_svc",
                 [("INSERT INTO editorial_decisions (kind, story_id, shown, decided_by) VALUES ('select_post', %(s)s, '{}', 'Rui')", {"s": s})],
                 "check constraint")
    expect_error("refuse the orchestrator skipping the person's selection", "orchestrator_svc",
                 [("SELECT set_story_status(%(s)s, 'verifying', 'orchestrator')", {"s": empty})], "may not move")
    expect_error("refuse an illegal transition (published -> writing)", "orchestrator_svc",
                 [("SELECT set_story_status(%(s)s, 'writing', 'orchestrator')", {"s": s})], "illegal transition")
    expect_error("refuse a transition by the wrong role (writer marks verified)", "writer_svc",
                 [("SELECT set_story_status(%(s)s, 'verified', 'writer')", {"s": other})], "may not move")
    expect_error("refuse a direct UPDATE of stories.status", "orchestrator_svc",
                 [("UPDATE stories SET status='published' WHERE id=%(s)s", {"s": other})], "permission denied")
    expect_error("refuse rewriting raw X content", "collector_svc",
                 [("UPDATE x_posts SET raw='{\"id\":\"1002\",\"text\":\"edited by us\"}' WHERE x_post_id='1002'", {})], "append-only")
    expect_error("refuse a duplicate X post", "collector_svc",
                 [("INSERT INTO x_posts (x_post_id, raw, raw_sha256) VALUES ('1002', '{}', %(h)s)", {"h": sha("x")})], "duplicate key")
    expect_error("refuse a second open story for the same topic", None,
                 [("INSERT INTO stories (topic_key, title, origin) VALUES ('other', 'Other again', 'manual')", {})], "duplicate key")
    expect_error("refuse two live runs of one stage for one story", None,
                 [("INSERT INTO stage_runs (story_id, stage) VALUES (%(s)s, 'verify')", {"s": other}),
                  ("INSERT INTO stage_runs (story_id, stage, attempt) VALUES (%(s)s, 'verify', 2)", {"s": other})], "duplicate key")
    expect_error("refuse a supported verdict that cites no evidence", "verifier_svc",
                 [("INSERT INTO claim_assessments (claim_id, stage_run_id, verdict, rationale) VALUES (%(c)s, %(r)s, 'supported', 'trust me')",
                   {"c": claim["shots"], "r": ids["verify_run"]})], "cites no evidence")
    expect_error("refuse an artifact stating an unsupported claim", "writer_svc",
                 [("INSERT INTO artifact_claims VALUES (%(a)s, %(c)s)", {"a": ids["artifact"], "c": claim["shots"]})], "not currently supported")
    expect_error("refuse publishing without an approving decision", "publisher_svc",
                 [("INSERT INTO publications (story_id, approval_id, position, text) VALUES (%(s)s, %(a)s, 0, 'x')",
                   {"s": other, "a": bad_appr})], "does not approve")
    expect_error("refuse a reply that names no evidence", "publisher_svc",
                 [("INSERT INTO publications (story_id, approval_id, position, text) VALUES (%(s)s, %(a)s, 2, 'Source?')",
                   {"s": s, "a": ids["approval"]})], "check constraint")
    expect_error("refuse 'done' without an X post id", "publisher_svc",
                 [("UPDATE publications SET x_post_id=NULL WHERE approval_id=%(a)s AND position=1", {"a": ids["approval"]})], "check constraint")
    expect_error("refuse cross-layer writes (writer inserts a claim)", "writer_svc",
                 [("INSERT INTO claims (story_id, text, stage_run_id) VALUES (%(s)s, 'made up claim', %(r)s)",
                   {"s": s, "r": ids["verify_run"]})], "permission denied")
    expect_error("refuse cross-layer writes (collector inserts an artifact)", "collector_svc",
                 [("INSERT INTO artifacts (story_id, kind, stage_run_id, content) VALUES (%(s)s, 'social_post', %(r)s, '{}')",
                   {"s": s, "r": ids["verify_run"]})], "permission denied")


def concurrency(q: dict[str, str]) -> None:
    with conn() as c:
        c.execute("""INSERT INTO stories (topic_key, title, origin)
                     SELECT 'load-' || g, 'Load ' || g, 'manual' FROM generate_series(1, 200) g""")
        c.execute("""INSERT INTO stage_runs (story_id, stage)
                     SELECT id, 'collect' FROM stories WHERE topic_key LIKE 'load-%'""")
    claimed: list[int] = []
    lock = threading.Lock()

    def worker(n: int) -> None:
        with conn("collector_svc") as c:
            while True:
                row = c.execute(q["Q01_claim_next_job"], {"worker": f"w{n}", "lease": "5 minutes", "stage": "collect"}).fetchone()
                if row is None:
                    return
                with lock:
                    claimed.append(row[0])

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check(len(claimed) == 200 and len(set(claimed)) == 200,
          "8 concurrent workers claim 200 jobs: each exactly once", f"{len(claimed)} claims, {len(set(claimed))} distinct")
    with conn() as c:
        c.execute("SET enable_seqscan = off")
        plan = "\n".join(r[0] for r in c.execute(
            "EXPLAIN SELECT id FROM stage_runs WHERE stage='collect' AND status='queued' AND run_after <= now() "
            "ORDER BY run_after, id LIMIT 1 FOR UPDATE SKIP LOCKED").fetchall())
        check("stage_runs_ready" in plan, "Q01 can use the partial index stage_runs_ready")


def recovery(q: dict[str, str]) -> None:
    with conn() as c:
        sid = c.execute("INSERT INTO stories (topic_key, title, origin) VALUES ('crash', 'Crash', 'manual') RETURNING id").fetchone()[0]
        c.execute("INSERT INTO stage_runs (story_id, stage) VALUES (%s, 'verify')", (sid,))
        statuses = []
        for attempt in range(1, 6):
            c.execute("UPDATE stage_runs SET run_after=now() WHERE story_id=%s AND status='queued'", (sid,))
            job = c.execute(q["Q01_claim_next_job"], {"worker": "doomed", "lease": "1 second", "stage": "verify"}).fetchone()
            if job is None:
                break
            c.execute("UPDATE stage_runs SET lease_expires_at = now() - interval '1 second' WHERE id=%s", (job[0],))
            out = [r for r in c.execute(q["Q02_reclaim_expired_leases"]).fetchall() if r[1] == sid]
            statuses.append(out[0][4])
        runs = c.execute("SELECT attempt, status FROM stage_runs WHERE story_id=%s ORDER BY attempt", (sid,)).fetchall()
    check(statuses == ["queued", "queued", "queued", "dead"] and runs[-1] == (5, "dead"),
          "a crashed worker's job is retried with backoff, then marked dead for a person", str(statuses))


def lossless_and_purge(q: dict[str, str], ids: dict) -> None:
    with conn() as c:
        text, digest = c.execute("SELECT response::text, response_sha256 FROM collections WHERE story_id=%s", (ids["story"],)).fetchone()
        as_jsonb = c.execute("SELECT response::jsonb::text FROM collections WHERE story_id=%s", (ids["story"],)).fetchone()[0]
        check(text == ids["collection_text"] and sha(text) == digest,
              "the verbatim response comes back byte-identical (SHA-256 matches)")
        check(as_jsonb != ids["collection_text"], "control: the same response through jsonb is NOT byte-identical")
        due = [r[0] for r in c.execute(q["Q18_compliance_due"]).fetchall()]
        check({"1001", "1002", "1003"} <= set(due), "Q18 never-checked posts are due for a compliance check")
    with conn("collector_svc") as c:
        purged = c.execute(q["Q19_purge_post"], {"x_post_id": "1001"}).fetchall()
    with conn() as c:
        post = c.execute("SELECT raw IS NULL, raw_sha256 IS NOT NULL, state FROM x_posts WHERE x_post_id='1001'").fetchone()
        resp = c.execute("SELECT response IS NULL, response_sha256 IS NOT NULL FROM collections WHERE story_id=%s", (ids["story"],)).fetchone()
        flagged = c.execute(q["Q20_published_with_purged_sources"]).fetchall()
        lineage = c.execute(q["Q12_lineage"], {"x_post_id": "9000"}).fetchall()
    check(purged and post == (True, True, "purged") and resp == (True, True),
          "Q19 purge removes the post content and its verbatim response, keeps ids and hashes")
    check(len(flagged) == 1 and flagged[0][2] == "1001", "Q20 flags the published story whose source was deleted on X")
    check(lineage and lineage[0][5] == "1001", "lineage still resolves by id after the purge")


def dump_restore() -> None:
    env = {**os.environ, "PGPASSWORD": ADMIN["password"] or ""}
    base = ["-h", ADMIN["host"], "-U", ADMIN["user"]]
    with psycopg.connect(dbname="postgres", **ADMIN) as c:
        c.execute("CREATE DATABASE news_restore")
    dump = subprocess.run(["pg_dump", *base, "-d", DB], capture_output=True, env=env, check=True).stdout
    subprocess.run(["psql", *base, "-q", "-v", "ON_ERROR_STOP=1", "-d", "news_restore"], input=dump,
                   capture_output=True, env=env, check=True)
    count = ("SELECT string_agg(t || '=' || n, ',' ORDER BY t) FROM (SELECT relname t, "
             "(xpath('/row/c/text()', query_to_xml('select count(*) as c from news.' || relname, false, true, '')))[1]::text n "
             "FROM pg_class WHERE relnamespace='news'::regnamespace AND relkind='r') x")
    with conn() as a, conn(db="news_restore") as b:
        ca, cb = a.execute(count).fetchone()[0], b.execute(count).fetchone()[0]
    check(ca == cb, "pg_dump then restore reproduces every table's row count", f"{ca.count(',') + 1} tables")


def main() -> int:
    q = load_queries()
    setup()
    ids = lifecycle(q)
    reports(q, ids)
    violations(ids)
    concurrency(q)
    recovery(q)
    lossless_and_purge(q, ids)
    dump_restore()
    failed = [r for r in results if not r[0]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
