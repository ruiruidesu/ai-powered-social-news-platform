"""Writer worker: runs `verify`, `write` and `assets` jobs from the stage_runs queue.

verify: Gemini with Google Search extracts the claims in the picked posts,
        checks them on the web and gives verdicts; cited pages are fetched
        and hashed (see evidence_provider/gemini_verifier.py). The same call
        lists pages worth showing in the video (asset targets). The story moves
        to `verified` and waits there: the person picks the assets for the
        video, then starts writing.
assets: collects what is missing (post media, post and page screenshots, links
        in the posts, the verifier's list; see asset_collector/). Queued when the
        posts are confirmed, again after verification, and on request; runs on
        its own thread so it does not wait for verification.
write : only from the assets the person picked. The AI first watches each picked
        video it has not seen (asset_collector/video_review.py; stored with the
        file's hash), then the Text Summarizer turns the picked posts, plus the
        supported claims as facts when verification ran, into a voiceover, an X
        post and a video edit script: every shot shows a picked asset, and a
        video shot gives the seconds to use. The story moves to `written`. A
        rewrite the person asked for carries their note to the model.

The worker logs in as newsdesk_writer (news_verifier + news_writer). If the
person moved the story on while a job waited (skipped verification), the job
ends without output. Everything a job writes commits together with its success.
"""

import logging
import socket
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable, Protocol

from psycopg.types.json import Json

from ..asset_collector import ASSET_ROOT, AssetGatherer, post_link_targets, visual_assets
from ..asset_collector.gather import summary as asset_summary
from ..db import Database
from ..db.reviewer import RETRY_WRITING
from ..evidence_provider.gemini_verifier import (
    FetchedPage, SourcePost, VerifyReply, asset_targets, fetch_page, http_client, resolve_claims,
)
from ..telemetry import recording
from ..text_summarizer.input_loader import prepare_news
from ..text_summarizer.schemas import SummarizerResult

log = logging.getLogger("newsdesk.writer")
ACTOR = "writer"


class Verifier(Protocol):
    def check(self, topic: str, as_of: str, posts: list[SourcePost]) -> VerifyReply: ...


class Summarizer(Protocol):
    def run(self, news_input: Any) -> SummarizerResult: ...


class VideoReviewer(Protocol):
    def review(self, path: Path, mime: str, duration_s: float | None, context: str) -> Any: ...


@dataclass(frozen=True)
class WriterConfig:
    lease: str = "20 minutes"   # asset collection (up to ~6 min) plus a model call of a few minutes
    assets_lease: str = "15 minutes"


class Writer:
    def __init__(self, db: Database, verifier: Verifier, summarizer: Summarizer, config: WriterConfig = WriterConfig(),
                 *, fetch: Callable[[str], FetchedPage | None] | None = None, assets: AssetGatherer | None = None,
                 videos: VideoReviewer | None = None, worker: str | None = None,
                 code_version: str | None = None) -> None:
        self.db, self.verifier, self.summarizer, self.config = db, verifier, summarizer, config
        self.fetch = fetch
        self.assets = assets
        self.videos = videos
        self.worker = worker or f"writer@{socket.gethostname()}"
        self.code_version = code_version

    def run_once(self) -> int:
        done = 0
        for stage in ("verify", "write"):
            while True:
                with self.db.session() as s:
                    job = s.one("Q01_claim_next_job", worker=self.worker, lease=self.config.lease, stage=stage)
                if job is None:
                    break
                self._run(stage, job)
                done += 1
        return done

    def run_assets_once(self) -> int:
        """Run the queued assets jobs (the writer process does this on a thread of its own)."""
        done = 0
        while True:
            with self.db.session() as s:
                job = s.one("Q01_claim_next_job", worker=self.worker, lease=self.config.assets_lease, stage="assets")
            if job is None:
                return done
            try:
                with recording(self.db, job["id"]):
                    self.gather_assets(job["story_id"])
                with self.db.session() as s:
                    s.one("Q27_succeed_run", run_id=job["id"], cost_usd=None, code_version=self.code_version)
            except Exception as exc:
                log.warning("assets job %s failed: %s", job["id"], exc)
                with self.db.session() as s:
                    s.all("Q26_fail_run", run_id=job["id"], error=f"{type(exc).__name__}: {exc}"[:500])
            done += 1

    def _run(self, stage: str, job: dict[str, Any]) -> None:
        try:
            with recording(self.db, job["id"]):
                (self._verify if stage == "verify" else self._write)(job["id"], job["story_id"])
        except Exception as exc:  # report, never crash the loop
            message = f"{type(exc).__name__}: {exc}"[:500]
            log.warning("%s job %s failed: %s", stage, job["id"], message)
            with self.db.session() as s:
                s.all("Q26_fail_run", run_id=job["id"], error=message)

    # ----- shared --------------------------------------------------------------
    def _story(self, s, story_id: int) -> dict[str, Any]:
        story = s.one("Q55_story_status", story_id=story_id)
        if story is None:
            raise RuntimeError(f"story {story_id} not found")
        return story

    def _moved_on(self, s, run_id: int, story: dict[str, Any], expected: str) -> bool:
        """The person moved the story while the job waited: finish the job without output."""
        if story["status"] == expected:
            return False
        s.one("Q61_succeed_llm_run", run_id=run_id, cost_usd=None, model=None, code_version=self.code_version)
        log.info("story %s is %s now, not %s: job %s ends without output", story["id"], story["status"], expected, run_id)
        return True

    @staticmethod
    def _source_posts(rows: list[dict[str, Any]]) -> list[SourcePost]:
        posts = []
        for n, r in enumerate(rows, 1):
            post, author = r["post"], r["author"] or {}
            posts.append(SourcePost(
                ref=f"P{n}", x_post_id=r["x_post_id"], text=post.get("text", ""), username=author.get("username"),
                created_at=post.get("created_at"), metrics=post.get("public_metrics") or {},
                raw_sha256=r["raw_sha256"], first_seen_at=r["first_seen_at"]))
        return posts

    # ----- verify --------------------------------------------------------------
    def _verify(self, run_id: int, story_id: int) -> None:
        with self.db.session() as s:
            story = self._story(s, story_id)
            if self._moved_on(s, run_id, story, "verifying"):
                return
            rows = s.all("Q54_selected_posts_raw", story_id=story_id)
        if not rows:
            raise RuntimeError("no picked posts to verify")
        posts = self._source_posts(rows)
        reply = self.verifier.check(story["title"], date.today().isoformat(), posts)
        if self.fetch is not None:
            claims = resolve_claims(reply.output, posts, self.fetch, reply.search_results)
        else:
            with http_client() as client:
                claims = resolve_claims(reply.output, posts, lambda url: fetch_page(url, client), reply.search_results)
        if not claims:
            raise RuntimeError("the verifier returned no claim that a picked post makes")

        counts = {"supported": 0, "refuted": 0, "not_enough_info": 0}
        with self.db.session() as s:
            story = self._story(s, story_id)
            if self._moved_on(s, run_id, story, "verifying"):
                return
            for c in claims:
                claim_id = s.one("Q56_insert_claim", story_id=story_id, text=c.text, kind=c.kind, run_id=run_id)["id"]
                for x_post_id in c.x_post_ids:
                    s.all("Q57_insert_claim_source", claim_id=claim_id, x_post_id=x_post_id)
                assessment = s.one("Q59_insert_assessment", claim_id=claim_id, run_id=run_id,
                                   verdict=c.verdict, rationale=c.rationale[:2000])["id"]
                for e in c.evidence:
                    evidence_id = s.one("Q58_insert_evidence", url=e.url, canonical_url=e.canonical_url,
                                        publisher=e.publisher, published_at=e.published_at, retrieved_at=e.retrieved_at,
                                        sha=e.sha256, excerpt=e.quote, source_check=e.source_check)["id"]
                    s.all("Q60_insert_assessment_evidence", assessment_id=assessment, evidence_id=evidence_id,
                               stance=e.stance, quote=e.quote)
                counts[c.verdict] += 1
            for t in asset_targets(reply.output):   # pages worth showing, noted while searching
                s.all("Q78_insert_asset_target", story_id=story_id, origin="asset_plan", x_post_id=None, run_id=run_id,
                      **t)
            note = (f"{counts['supported']} supported, {counts['refuted']} refuted, "
                    f"{counts['not_enough_info']} not enough info"
                    + (f"; {len(reply.search_queries)} web searches" if reply.search_queries else ""))
            s.sql("SELECT set_story_status(%(id)s, 'verified', %(by)s, %(note)s)", id=story_id, by=ACTOR, note=note)
            s.one("Q61_succeed_llm_run", run_id=run_id, cost_usd=None, model=reply.model, code_version=self.code_version)
        log.info("verify: story %s: %s", story_id, note)

    # ----- assets --------------------------------------------------------------
    def gather_assets(self, story_id: int, rows: list[dict[str, Any]] | None = None,
                      checked: list[dict[str, Any]] | None = None) -> str:
        """Collect what is missing; best effort, never fails the job. Returns a one-line summary."""
        if self.assets is None:
            return "asset collection is off"
        try:
            with self.db.session() as s:
                rows = rows if rows is not None else s.all("Q54_selected_posts_raw", story_id=story_id)
                checked = checked if checked is not None else s.all("Q62_latest_verification", story_id=story_id)
                for t in post_link_targets(rows):
                    s.all("Q78_insert_asset_target", story_id=story_id, **t)
                targets = s.all("Q79_asset_targets", story_id=story_id)
                media = s.all("Q70_story_media", story_id=story_id)
                have = {r["source_key"] for r in s.all("Q71_asset_keys", story_id=story_id) if r["status"] == "ok"}
            def store(record) -> None:   # each asset shows up on the story page as soon as it is made
                with self.db.session() as s:
                    s.all("Q72_upsert_asset", **record.params(story_id, self.assets.created_by))

            records = self.assets.gather(story_id, rows, media, checked, have, targets, on_record=store)
            with self.db.session() as s:   # again, for any that could not be stored right away (a no-op otherwise)
                for r in records:
                    s.all("Q72_upsert_asset", **r.params(story_id, self.assets.created_by))
            line = asset_summary(records)
        except Exception as exc:  # assets help the edit; they never block the text
            line = f"asset collection failed: {type(exc).__name__}: {exc}"[:300]
            log.warning("assets: story %s: %s", story_id, line)
            return line
        log.info("assets: story %s: %s", story_id, line)
        return line

    # ----- videos --------------------------------------------------------------
    def review_videos(self, picked: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Have the AI watch each picked video it has not watched yet (or whose file changed)."""
        out = []
        for a in picked:
            review = a.get("review") or {}
            if (a["mime"] or "").startswith("video/") and review.get("sha256") != a["sha256"]:
                if self.videos is None:
                    raise RuntimeError("picked videos need the video review, which is not set up in this process")
                log.info("write: the AI watches A%s", a["id"])
                duration = a["duration_ms"] / 1000 if a.get("duration_ms") else None
                root = self.assets.store.root if self.assets is not None else ASSET_ROOT
                result = self.videos.review(root / a["path"], a["mime"], duration, a["description"])
                review = result.as_json(a["sha256"])
                with self.db.session() as s:
                    s.one("Q83_set_asset_review", asset_id=a["id"], review=Json(review))
                a = {**a, "review": review}
            out.append(a)
        return out

    # ----- write ---------------------------------------------------------------
    def _write(self, run_id: int, story_id: int) -> None:
        with self.db.session() as s:
            story = self._story(s, story_id)
            if self._moved_on(s, run_id, story, "writing"):
                return
            rows = s.all("Q54_selected_posts_raw", story_id=story_id)
            entry = s.one("Q68_writing_entry", story_id=story_id) or {}
            # Skipped: the person sent it to writing before verification finished (a retry after a
            # failed write keeps the verification). After a change request, the latest verification counts.
            skipped = (entry.get("from_status") in ("awaiting_selection", "verifying", "failed")
                       and entry.get("note") != RETRY_WRITING)
            checked = [] if skipped else s.all("Q62_latest_verification", story_id=story_id)
            change = s.one("Q76_change_request", story_id=story_id) if entry.get("from_status") == "changes_requested" else None
        if not rows:
            raise RuntimeError("no picked posts to write from")
        self.gather_assets(story_id, rows, checked)
        with self.db.session() as s:
            picked = s.all("Q84_selected_assets", story_id=story_id)
        if not picked:
            raise RuntimeError("no assets are picked for the video: pick them on the story page, then write again")
        picked = self.review_videos(picked)
        news, fact_claims = build_news_input(
            story["title"], date.today().isoformat(), rows, checked,
            skipped_by=(entry.get("actor") or "editor") if skipped or not checked else None,
            assets=visual_assets(picked), editor_note=(change or {}).get("note"))
        result = self.summarizer.run(news)
        content = result.content

        with self.db.session() as s:
            story = self._story(s, story_id)
            if self._moved_on(s, run_id, story, "writing"):
                return
            voiceover = s.one("Q65_insert_artifact", story_id=story_id, kind="voiceover_script", run_id=run_id,
                              content=Json(result.model_dump(mode="json")))["id"]
            social = s.one("Q65_insert_artifact", story_id=story_id, kind="social_post", run_id=run_id,
                           content=Json({**content.x_post.model_dump(mode="json"), "characters": len(content.x_post.text)}))["id"]
            s.one("Q65_insert_artifact", story_id=story_id, kind="edit_script", run_id=run_id,
                  content=Json({"aspect": "9:16", "words_per_second": 3.0, "timing": "estimated from word count",
                                "shots": [shot.model_dump(mode="json") for shot in result.video_edit_script]}))
            # Rule A: link the verified facts each artifact states (the database checks they are supported).
            voiced = {ref for row in content.claim_source_map for ref in row.source_refs}
            for artifact, refs in ((voiceover, voiced), (social, set(content.x_post.source_refs))):
                for ref in sorted(refs & fact_claims.keys()):
                    s.all("Q66_insert_artifact_claim", artifact_id=artifact, claim_id=fact_claims[ref])
            words = result.metadata.word_count
            s.sql("SELECT set_story_status(%(id)s, 'written', %(by)s, %(note)s)", id=story_id, by=ACTOR,
                  note=f"voiceover {words} words, X post {len(content.x_post.text)} chars, "
                       f"{len(result.video_edit_script)} shots")
            s.one("Q61_succeed_llm_run", run_id=run_id, cost_usd=None, model=result.metadata.model,
                  code_version=self.code_version)
        log.info("write: story %s: voiceover %s words, %s shots", story_id, words, len(result.video_edit_script))


def build_news_input(topic: str, as_of: str, rows: list[dict[str, Any]], checked: list[dict[str, Any]],
                     *, skipped_by: str | None, assets: list[dict[str, Any]] | None = None,
                     editor_note: str | None = None) -> tuple[dict[str, Any], dict[str, int]]:
    """The Text Summarizer's input: picked posts as X returned them, supported facts, and notes.

    Returns the standard NewsInput dict and the map from fact IDs (F1, ...) to claim ids.
    """
    users = {}
    for r in rows:
        if r["author"]:
            users[r["author"]["id"]] = r["author"]
    collection = {"data": [r["post"] for r in rows], "includes": {"users": list(users.values())},
                  "meta": {"source": f"Posts picked by the editor for the story “{topic}”."}}
    news = prepare_news(collection, topic=topic, as_of=as_of).news.model_dump(mode="json")

    facts, notes, fact_claims = [], [], {}
    for c in checked:
        urls = list(dict.fromkeys(e["canonical_url"] for e in c["evidence"]
                                  if e["source_check"] != "x_post" and e["stance"] == "supports"))
        if c["verdict"] == "supported" and c["kind"] == "factual" and urls:
            ref = f"F{len(facts) + 1}"
            facts.append({"id": ref, "text": c["text"], "source_urls": urls})
            fact_claims[ref] = c["id"]
        elif c["verdict"] == "refuted":
            notes.append(f"Contradicted online claim: {c['text']} Web check: {c['rationale']} You may mention it as "
                         f"something people claimed, but say it was contradicted; never state it as fact.")
        elif c["verdict"] == "not_enough_info":
            notes.append(f"Unconfirmed online view: {c['text']} It is part of the conversation: you may use it as what "
                         f"people are saying or suspecting, attributed to the posts (\"some users think...\"), "
                         f"never as established fact.")
    if skipped_by is not None:
        notes.append(f"Web verification was skipped by the editor ({skipped_by}); every claim comes from the posts "
                     f"and must be attributed to them.")
    elif checked:
        notes.append("Facts F1, F2, ... were verified on the web; cite them for factual statements.")
    if checked or skipped_by is not None:
        notes.append("What people online think, suspect or argue about is part of the story: use it when it makes the "
                     "story better, clearly framed as their view, not as fact.")
    if assets:
        notes.append("Visual assets A... are the real files the editor picked for this video (post videos and photos, "
                     "screenshots of posts and of source pages). Every shot shows one of them; nothing is generated. "
                     "For a video, pick the seconds from its segments.")
    if editor_note and editor_note.strip():
        notes.append(f"The editor asked for this rewrite: {editor_note.strip()}")
    news["facts"] = facts
    news["visual_assets"] = list(assets or [])
    news["source_notes"] = news["source_notes"] + notes
    return news, fact_claims
