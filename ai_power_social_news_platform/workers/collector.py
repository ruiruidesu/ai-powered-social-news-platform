"""Collector worker: runs `trends` and `collect` jobs from the stage_runs queue.

trends : pull X Trends, store the snapshot verbatim, detect spikes, record
         triggers (cooldown applied). The person decides what to open.
collect: for an opened story, sample the newest posts since shortly before the
         topic took off (recency, time window) with the posts they quote or
         reply to attached, store the response verbatim, keep the top posts
         by engagement velocity as candidates, mark the story collected.
expand : asked for by the person: search one protagonist's posts on the topic
         in the same window, add them, re-rank the story. Status is unchanged.

Every billed job checks the 24 h dollar budget first and records what it cost.

Everything a job writes commits in one transaction together with the job's
success, so a crash never leaves half a collection behind.
"""

import hashlib
import json
import logging
import re
import socket
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from psycopg.types.json import Json

from ..contracts import TrendSnapshot
from ..db import Database
from ..news_collector.agent import engagement_score
from ..news_collector.scoring import noise_flags, velocity_score
from ..news_collector.spike_detector import SpikeConfig, SpikeDetector, build_query, parse_trends
from ..telemetry import recording

log = logging.getLogger("newsdesk.collector")
ACTOR = "collector"


class XReader(Protocol):
    def get_trends_text(self, woeid: int, *, max_trends: int = 50) -> tuple[dict[str, Any], str]: ...
    def search_recent_text(self, query: str, *, max_results: int = 50, sort_order: str = "relevancy",
                           start_time: datetime | None = None, graph: bool = False) -> tuple[dict[str, Any], str]: ...


class BudgetExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class CollectorConfig:
    woeid: int = 23424977          # United States
    cooldown: timedelta = timedelta(hours=24)
    max_results: int = 100         # recency sample per story
    expand_results: int = 20       # per protagonist search
    top_k: int = 30                # candidates kept per collection
    story_read_cap: int = 150      # billed post reads per story, all searches together
    daily_budget_usd: float = 5.0  # X API spend in any 24 h, Trends included
    # X pay-per-use prices (third-party sources, Dec 2026; check the X console).
    # Users attached as authors are counted too, in case X bills them: better to stop early than overspend.
    post_read_usd: float = 0.005
    user_read_usd: float = 0.010
    window_lead: timedelta = timedelta(hours=12)   # search from this long before the topic first showed in Trends
    keyword_window: timedelta = timedelta(hours=24)  # stories opened by keyword: the last day
    spike: SpikeConfig = SpikeConfig()
    lease: str = "5 minutes"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class Collector:
    def __init__(self, db: Database, client: XReader, config: CollectorConfig = CollectorConfig(),
                 *, worker: str | None = None, code_version: str | None = None) -> None:
        self.db, self.client, self.config = db, client, config
        self.worker = worker or f"collector@{socket.gethostname()}"
        self.code_version = code_version

    def run_once(self) -> int:
        """Run every ready job once; return how many ran."""
        done = 0
        for stage in ("trends", "collect", "expand"):
            while True:
                with self.db.session() as s:
                    job = s.one("Q01_claim_next_job", worker=self.worker, lease=self.config.lease, stage=stage)
                if job is None:
                    break
                self._run(stage, job)
                done += 1
        return done

    def _run(self, stage: str, job: dict[str, Any]) -> None:
        try:
            with recording(self.db, job["id"]):
                if stage == "trends":
                    self._trends(job["id"])
                elif stage == "collect":
                    self._collect(job["id"], job["story_id"])
                else:
                    self._expand(job["id"], job["story_id"], job.get("params") or {})
        except Exception as exc:  # report, never crash the loop
            message = f"{type(exc).__name__}: {exc}"[:500]
            log.warning("%s job %s failed: %s", stage, job["id"], message)
            with self.db.session() as s:
                s.all("Q26_fail_run", run_id=job["id"], error=message)

    # ----- trends --------------------------------------------------------------
    def _trends(self, run_id: int) -> None:
        cfg = self.config
        payload, text = self.client.get_trends_text(cfg.woeid, max_trends=50)
        if "data" not in payload:
            raise RuntimeError("Trends response has no data")
        now = datetime.now(timezone.utc)
        with self.db.session() as s:
            snap = s.one("Q38_insert_snapshot", woeid=cfg.woeid, observed_at=now, raw=text, sha=sha(text))["id"]
            for key, row in parse_trends(payload).items():
                s.one("Q39_insert_trend_row", snapshot_id=snap, rank=row.rank, trend_key=key,
                      trend_name=row.trend_name, tweet_count=row.tweet_count)
            history = [TrendSnapshot(r["observed_at"], json.loads(r["raw"]))
                       for r in s.all("Q44_snapshot_history", woeid=cfg.woeid,
                                      since=now - timedelta(hours=cfg.spike.window_hours))]
            new = 0
            for c in SpikeDetector(cfg.spike).detect(history):
                last = s.one("Q04_cooldown_check", woeid=cfg.woeid, trend_key=c.key)["last_triggered"]
                if last is not None and now - last < cfg.cooldown:
                    continue
                s.one("Q40_insert_trigger", woeid=cfg.woeid, trend_key=c.key, trend_name=c.trend_name,
                      score=c.score, signals=Json(c.signals), snapshot_id=snap, at=now)
                new += 1
            s.one("Q27_succeed_run", run_id=run_id, cost_usd=0.01, code_version=self.code_version)
        log.info("trends: snapshot %s stored, %s new spike(s)", snap, new)

    # ----- collect / expand ----------------------------------------------------
    def _collect(self, run_id: int, story_id: int) -> None:
        cfg = self.config
        with self.db.session() as s:
            story = s.one("Q45_story_for_collect", story_id=story_id)
            self._check_budget(s, cfg.max_results)
        now = datetime.now(timezone.utc)
        query = build_query(story["trend_name"] or story["title"], cfg.spike.search_suffix)
        payload, text = self.client.search_recent_text(query, max_results=cfg.max_results, sort_order="recency",
                                                       start_time=self._window_start(story, now), graph=True)
        with self.db.session() as s:
            kept, total, cost = self._store(s, story_id, run_id, query, payload, text, now, source="search")
            s.sql("SELECT set_story_status(%(id)s, 'collected', %(by)s, %(note)s)", id=story_id, by=ACTOR,
                  note=f"{kept} of {total} posts kept")
            s.one("Q27_succeed_run", run_id=run_id, cost_usd=cost, code_version=self.code_version)
        log.info("collect: story %s, %s of %s posts kept, $%.3f", story_id, kept, total, cost)

    def _expand(self, run_id: int, story_id: int, params: dict[str, Any]) -> None:
        cfg = self.config
        handle = str(params.get("from") or "")
        if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
            raise ValueError(f"not an X username: {handle!r}")
        with self.db.session() as s:
            story = s.one("Q45_story_for_collect", story_id=story_id)
            self._check_budget(s, cfg.expand_results)
            reads = s.one("Q48_story_reads", story_id=story_id)["reads"]
        if reads + cfg.expand_results > cfg.story_read_cap:
            raise BudgetExceeded(f"story read cap reached ({reads}/{cfg.story_read_cap} posts)")
        now = datetime.now(timezone.utc)
        query = f"from:{handle} {build_query(story['trend_name'] or story['title'], '-is:retweet')}"
        payload, text = self.client.search_recent_text(query, max_results=cfg.expand_results, sort_order="recency",
                                                       start_time=self._window_start(story, now), graph=True)
        with self.db.session() as s:
            kept, total, cost = self._store(s, story_id, run_id, query, payload, text, now, source="protagonist")
            s.one("Q27_succeed_run", run_id=run_id, cost_usd=cost, code_version=self.code_version)
        log.info("expand: story %s from:%s, %s of %s posts kept, $%.3f", story_id, handle, kept, total, cost)

    def _check_budget(self, s: Any, posts: int) -> None:
        cfg = self.config
        spent = s.one("Q47_spend_24h")["usd"]
        if spent + posts * cfg.post_read_usd > cfg.daily_budget_usd:
            raise BudgetExceeded(f"24h budget would be exceeded (${spent:.2f} of ${cfg.daily_budget_usd:.2f} spent)")

    def _window_start(self, story: dict[str, Any], now: datetime) -> datetime:
        cfg = self.config
        start = (story["first_seen"] - cfg.window_lead if story.get("first_seen") is not None
                 else now - cfg.keyword_window)
        return max(start, now - timedelta(days=6, hours=23))  # recent search reaches back 7 days

    def _store(self, s: Any, story_id: int, run_id: int, query: str, payload: dict[str, Any], text: str,
               now: datetime, *, source: str) -> tuple[int, int, float]:
        """Store the response and the best candidates, re-rank the story. Returns (kept, total, cost)."""
        cfg = self.config
        includes = payload.get("includes") or {}
        found = [p for p in payload.get("data", []) if isinstance(p, dict) and str(p.get("id", "")).isdigit()]
        ids = {str(p["id"]) for p in found}
        referenced = [p for p in includes.get("tweets", [])
                      if isinstance(p, dict) and str(p.get("id", "")).isdigit() and str(p["id"]) not in ids]
        users = {str(u["id"]): u for u in includes.get("users", [])
                 if isinstance(u, dict) and str(u.get("id", "")).isdigit()}
        candidates = []
        for post, origin in [(p, source) for p in found] + [(p, "referenced") for p in referenced]:
            flags = noise_flags(post, users.get(str(post.get("author_id"))))
            candidates.append((velocity_score(post, now, flags), post, origin, flags))
        candidates.sort(key=lambda c: c[0], reverse=True)
        kept = candidates[: cfg.top_k]
        cost = round((len(found) + len(includes.get("tweets", []))) * cfg.post_read_usd
                     + len(users) * cfg.user_read_usd, 4)

        coll = s.one("Q42_insert_collection", story_id=story_id, run_id=run_id, query=query, requested_at=now,
                     returned=len(found), referenced=len(includes.get("tweets", [])), response=text, sha=sha(text))["id"]
        for user in users.values():
            s.all("Q41_insert_user", id=str(user["id"]), username=user.get("username"), raw=Json(user))
        for _, post, _, _ in kept:  # an author missing from includes still gets a (bare) row for the foreign key
            if str(post.get("author_id", "")).isdigit():
                s.all("Q41_insert_user", id=str(post["author_id"]), username=None, raw=None)
        for rank, (score, post, origin, flags) in enumerate(kept, 1):
            history = post.get("edit_history_tweet_ids") or [post["id"]]
            s.one("Q05_upsert_post", id=str(post["id"]), author_id=post.get("author_id"), created_at=post.get("created_at"),
                  initial_id=str(history[0]), raw=Json(post), sha=sha(canonical(post)))
            s.all("Q43_insert_story_post", story_id=story_id, x_post_id=str(post["id"]), collection_id=coll,
                  rank=rank, engagement=engagement_score(post), source=origin, score=score, flags=flags)
        self._rerank(s, story_id, now)
        return len(kept), len(found) + len(referenced), cost

    @staticmethod
    def _rerank(s: Any, story_id: int, now: datetime) -> None:
        rows = s.all("Q49_story_posts_raw", story_id=story_id)
        scored = sorted(((velocity_score(r["raw"], now, r["flags"]), r["x_post_id"]) for r in rows), reverse=True)
        for rank, (score, x_post_id) in enumerate(scored, 1):
            s.all("Q50_set_rank", story_id=story_id, x_post_id=x_post_id, rank=rank, score=score)
