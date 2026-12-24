-- Named queries used by the API and the workers. Each block starts with "-- name:".
-- Q01-Q24 are the access patterns validated in docs/design/; later ones were added for phase 1.
-- Parameters use psycopg named style %(name)s. Executed by validate_schema.py.
SET search_path = news, public;

-- name: Q01_claim_next_job
-- Orchestrator / worker: take the oldest ready job of one stage; concurrent
-- workers never get the same row (SKIP LOCKED) and never wait on each other.
UPDATE stage_runs r
   SET status = 'running', locked_by = %(worker)s, started_at = now(),
       lease_expires_at = now() + %(lease)s::interval
 WHERE r.id = (SELECT id FROM stage_runs
                WHERE stage = %(stage)s AND status = 'queued' AND run_after <= now()
                ORDER BY run_after, id
                LIMIT 1 FOR UPDATE SKIP LOCKED)
RETURNING r.id, r.story_id, r.attempt, r.params;

-- name: Q02_reclaim_expired_leases
-- A worker that crashed stops renewing its lease; its job is retried with
-- backoff, or marked dead after the 5th attempt (a person decides).
WITH expired AS (
  UPDATE stage_runs SET status = 'failed', finished_at = now(),
         error = 'lease expired (worker ' || locked_by || ')', locked_by = NULL, lease_expires_at = NULL
   WHERE status = 'running' AND lease_expires_at < now()
  RETURNING story_id, stage, attempt, params)
INSERT INTO stage_runs (story_id, stage, attempt, run_after, status, finished_at, error, params)
SELECT story_id, stage, attempt + 1,
       -- a dead run is dated now: a future date would block the person's retry (Q28 counts runs since then)
       CASE WHEN attempt + 1 > 4 THEN now() ELSE now() + (interval '1 minute' * power(4, attempt)) END,
       CASE WHEN attempt + 1 > 4 THEN 'dead'::run_status ELSE 'queued' END,
       CASE WHEN attempt + 1 > 4 THEN now() END,
       CASE WHEN attempt + 1 > 4 THEN 'gave up after 4 attempts' END, params
  FROM expired
RETURNING id, story_id, stage, attempt, status;

-- name: Q03_open_or_join_story
-- Dedup: a trigger joins the open story for its topic, or opens one.
INSERT INTO stories (topic_key, title, origin)
VALUES (%(topic_key)s, %(title)s, %(origin)s)
ON CONFLICT (topic_key) WHERE closed_at IS NULL
DO UPDATE SET updated_at = now()
RETURNING id, (xmax = 0) AS created;

-- name: Q04_cooldown_check
SELECT max(triggered_at) AS last_triggered
  FROM trend_triggers WHERE woeid = %(woeid)s AND trend_key = %(trend_key)s;

-- name: Q05_upsert_post
-- Idempotent: a post seen again only moves last_seen_at; its raw never changes.
INSERT INTO x_posts (x_post_id, author_id, created_at, initial_post_id, raw, raw_sha256)
VALUES (%(id)s, %(author_id)s, %(created_at)s, %(initial_id)s, %(raw)s, %(sha)s)
ON CONFLICT (x_post_id) DO UPDATE SET last_seen_at = now()
RETURNING x_post_id, (xmax = 0) AS inserted;

-- name: Q06_post_reads_24h
-- Budget guard before any billed search.
SELECT coalesce(sum(returned), 0) AS reads FROM collections
 WHERE requested_at > now() - interval '24 hours';

-- name: Q07_verify_input
-- 02 reads only the posts the person selected, best first.
SELECT p.x_post_id, p.raw, sp.rank
  FROM story_posts sp JOIN x_posts p USING (x_post_id)
 WHERE sp.story_id = %(story_id)s AND sp.selection = 'selected' AND p.purged_at IS NULL
 ORDER BY sp.rank;

-- name: Q08_writer_input
-- 03 reads only claims whose CURRENT verdict is supported, with their evidence.
SELECT c.id AS claim_id, c.text, e.id AS evidence_id, e.url, e.publisher, ae.stance, ae.quote
  FROM claims c
  JOIN current_claim_verdicts v ON v.claim_id = c.id AND v.verdict = 'supported'
  JOIN assessment_evidence ae ON ae.assessment_id = v.assessment_id
  JOIN evidence e ON e.id = ae.evidence_id
 WHERE c.story_id = %(story_id)s
 ORDER BY c.id, e.id;

-- name: Q09_story_gate
-- Rule A: verified when at least one claim is supported; else rejected.
SELECT count(*) FILTER (WHERE v.verdict = 'supported')        AS supported,
       count(*) FILTER (WHERE v.verdict = 'refuted')          AS refuted,
       count(*) FILTER (WHERE v.verdict = 'not_enough_info')  AS not_enough_info
  FROM claims c JOIN current_claim_verdicts v ON v.claim_id = c.id
 WHERE c.story_id = %(story_id)s;

-- name: Q10_review_queue
SELECT s.id, s.title, s.updated_at, count(a.id) AS artifacts
  FROM stories s LEFT JOIN artifacts a ON a.story_id = s.id
 WHERE s.status = 'in_review'
 GROUP BY s.id ORDER BY s.updated_at;

-- name: Q11_publish_resume
-- Post Creator resumes from the record: never re-click a 'clicked' step.
SELECT position, status, x_post_id FROM publications
 WHERE approval_id = %(approval_id)s ORDER BY position;

-- name: Q12_lineage
-- Trace one published post back to every raw X post behind it.
SELECT pub.url AS published, ac.claim_id, c.text AS claim, v.verdict,
       e.url AS evidence_url, cs.x_post_id AS source_post
  FROM publications pub
  JOIN approval_artifacts aa ON aa.approval_id = pub.approval_id
  JOIN artifact_claims ac    ON ac.artifact_id = aa.artifact_id
  JOIN claims c              ON c.id = ac.claim_id
  JOIN current_claim_verdicts v ON v.claim_id = c.id
  LEFT JOIN assessment_evidence ae ON ae.assessment_id = v.assessment_id
  LEFT JOIN evidence e       ON e.id = ae.evidence_id
  JOIN claim_sources cs      ON cs.claim_id = c.id
 WHERE pub.x_post_id = %(x_post_id)s
 ORDER BY ac.claim_id, e.url, cs.x_post_id;

-- name: Q13_funnel
-- Evaluation: how far stories get.
SELECT to_status, count(DISTINCT story_id) AS stories
  FROM story_events GROUP BY to_status ORDER BY stories DESC;

-- name: Q14_stage_reliability
SELECT stage,
       count(*) FILTER (WHERE status = 'succeeded') AS succeeded,
       count(*) FILTER (WHERE status = 'failed')    AS failed,
       count(*) FILTER (WHERE status = 'dead')      AS dead,
       count(*) FILTER (WHERE attempt > 1)          AS retries
  FROM stage_runs GROUP BY stage ORDER BY stage;

-- name: Q15_latency
-- Trigger to published, per story, and percentiles across stories.
WITH t AS (
  SELECT s.id,
         min(e.at) FILTER (WHERE e.to_status = 'published') - s.opened_at AS to_publish
    FROM stories s JOIN story_events e ON e.story_id = s.id
   GROUP BY s.id, s.opened_at)
SELECT count(to_publish) AS published,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM to_publish)) / 60 AS p50_min,
       percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM to_publish)) / 60 AS p90_min
  FROM t WHERE to_publish IS NOT NULL;

-- name: Q16_cost_per_published
SELECT (SELECT coalesce(sum(cost_usd), 0) FROM stage_runs) AS model_and_api_usd,
       (SELECT coalesce(sum(returned), 0) FROM collections) AS post_reads,
       (SELECT count(*) FROM stories WHERE status = 'published') AS published;

-- name: Q17_top_publishers
SELECT e.publisher, count(*) AS supporting_citations
  FROM current_claim_verdicts v
  JOIN assessment_evidence ae ON ae.assessment_id = v.assessment_id AND ae.stance = 'supports'
  JOIN evidence e ON e.id = ae.evidence_id
 WHERE v.verdict = 'supported'
 GROUP BY e.publisher ORDER BY supporting_citations DESC, e.publisher;

-- name: Q18_compliance_due
-- Posts to re-check against X (deleted / withheld / protected), oldest check first.
SELECT x_post_id FROM x_posts
 WHERE purged_at IS NULL
   AND (state_checked_at IS NULL OR state_checked_at < now() - interval '24 hours')
 ORDER BY state_checked_at NULLS FIRST LIMIT 100;

-- name: Q19_purge_post
-- X says gone: drop the content within 24 hours, keep id and hash for lineage.
WITH gone AS (
  UPDATE x_posts SET state = 'purged', raw = NULL, purged_at = now(), state_checked_at = now()
   WHERE x_post_id = %(x_post_id)s AND purged_at IS NULL
  RETURNING x_post_id)
UPDATE collections c SET response = NULL, response_purged_at = now()
  FROM story_posts sp, gone
 WHERE sp.x_post_id = gone.x_post_id AND c.id = sp.collection_id AND c.response IS NOT NULL
RETURNING c.id AS purged_collection;

-- name: Q20_published_with_purged_sources
-- After a purge: which published stories cite a post that no longer exists on X.
SELECT DISTINCT pub.story_id, pub.url, cs.x_post_id
  FROM publications pub
  JOIN approval_artifacts aa ON aa.approval_id = pub.approval_id
  JOIN artifact_claims ac ON ac.artifact_id = aa.artifact_id
  JOIN claim_sources cs ON cs.claim_id = ac.claim_id
  JOIN x_posts p ON p.x_post_id = cs.x_post_id
 WHERE pub.status = 'done' AND pub.position = 0 AND p.purged_at IS NOT NULL;

-- name: Q21_trends_page
-- Frontend "today's trends": spikes from the last 24h not yet decided on.
SELECT t.id, t.trend_name, t.score, t.signals, t.triggered_at, t.story_id
  FROM trend_triggers t
 WHERE t.triggered_at > now() - interval '24 hours'
   AND NOT EXISTS (SELECT 1 FROM editorial_decisions d WHERE d.trigger_id = t.id)
 ORDER BY t.score DESC, t.triggered_at DESC;

-- name: Q22_selection_page
-- Frontend "pick posts": candidates with metrics, author and the current choice.
SELECT sp.x_post_id, sp.rank, sp.engagement, sp.score, sp.flags, sp.source, sp.selection,
       p.raw->>'text' AS text, p.raw->'public_metrics' AS metrics, p.created_at,
       u.username, u.raw->>'name' AS display_name, coalesce((u.raw->>'verified')::boolean, false) AS verified,
       (p.raw->'attachments'->'media_keys') IS NOT NULL AS has_media,
       d.reason_tag
  FROM story_posts sp JOIN x_posts p USING (x_post_id) LEFT JOIN x_users u ON u.x_user_id = p.author_id
  LEFT JOIN LATERAL (SELECT reason_tag FROM editorial_decisions
                      WHERE story_id = sp.story_id AND x_post_id = sp.x_post_id
                      ORDER BY id DESC LIMIT 1) d ON true
 WHERE sp.story_id = %(story_id)s AND p.purged_at IS NULL
 ORDER BY sp.rank;

-- name: Q23_board
-- Frontend pipeline board: every open story, its status, and its live job.
-- A job that gave up ends in a `dead` row that only says so; what went wrong is on the attempt before it.
SELECT s.id, s.title, s.status, s.updated_at, r.stage, r.status AS run_status, r.attempt,
       CASE WHEN r.status = 'dead' THEN coalesce((SELECT f.error FROM stage_runs f
              WHERE f.story_id = s.id AND f.stage = r.stage AND f.status = 'failed' ORDER BY f.id DESC LIMIT 1), r.error)
            ELSE r.error END AS error
  FROM stories s
  LEFT JOIN LATERAL (SELECT stage, status, attempt, error FROM stage_runs
                      WHERE story_id = s.id ORDER BY id DESC LIMIT 1) r ON true
 WHERE s.closed_at IS NULL OR s.closed_at > now() - interval '7 days'
 ORDER BY s.updated_at DESC;

-- name: Q24_decision_agreement
-- Shadow mode: how often the system's top-ranked posts match what the person selected.
SELECT count(*) FILTER (WHERE sp.rank <= 5 AND sp.selection = 'selected')::float
       / nullif(count(*) FILTER (WHERE sp.selection = 'selected'), 0) AS share_of_picks_in_top5
  FROM story_posts sp;

-- ------------------------------------------------------------ phase 1 additions

-- name: Q25_trend_history
-- Tweet counts per trend over the last 6 hours, for the sparkline.
SELECT r.trend_key, s.observed_at, r.tweet_count, r.rank
  FROM trend_rows r JOIN trend_snapshots s ON s.id = r.snapshot_id
 WHERE s.observed_at > now() - interval '6 hours' AND r.trend_key = ANY(%(keys)s)
 ORDER BY r.trend_key, s.observed_at;

-- name: Q26_fail_run
-- A worker reports failure: retry with backoff, or dead after the 4th attempt.
WITH failed AS (
  UPDATE stage_runs SET status = 'failed', finished_at = now(), error = %(error)s,
         locked_by = NULL, lease_expires_at = NULL
   WHERE id = %(run_id)s AND status = 'running'
  RETURNING story_id, stage, attempt, params)
INSERT INTO stage_runs (story_id, stage, attempt, run_after, status, finished_at, error, params)
SELECT story_id, stage, attempt + 1,
       -- a dead run is dated now: a future date would block the person's retry (Q28 counts runs since then)
       CASE WHEN attempt + 1 > 4 THEN now() ELSE now() + (interval '1 minute' * power(4, attempt)) END,
       CASE WHEN attempt + 1 > 4 THEN 'dead'::run_status ELSE 'queued' END,
       CASE WHEN attempt + 1 > 4 THEN now() END,
       CASE WHEN attempt + 1 > 4 THEN 'gave up after 4 attempts' END, params
  FROM failed
RETURNING id, status;

-- name: Q27_succeed_run
UPDATE stage_runs SET status = 'succeeded', finished_at = now(), locked_by = NULL,
       lease_expires_at = NULL, cost_usd = %(cost_usd)s, code_version = %(code_version)s
 WHERE id = %(run_id)s AND status = 'running'
RETURNING id;

-- name: Q28_stories_needing_stage
-- Stories in a status whose stage has no live, succeeded or dead run since the story
-- last entered that status (a story can come back: retry after failing, rewrite).
SELECT s.id FROM stories s
 WHERE s.status = %(status)s
   AND NOT EXISTS (SELECT 1 FROM stage_runs r WHERE r.story_id = s.id AND r.stage = %(stage)s
                    AND r.status IN ('queued', 'running', 'succeeded', 'dead')
                    AND r.run_after >= coalesce((SELECT max(e.at) FROM story_events e
                                                  WHERE e.story_id = s.id AND e.to_status = s.status), '-infinity'))
 ORDER BY s.id;

-- name: Q29_enqueue
-- Idempotent: the one-live-run index turns a duplicate into a no-op.
INSERT INTO stage_runs (story_id, stage) VALUES (%(story_id)s, %(stage)s)
ON CONFLICT DO NOTHING
RETURNING id;

-- name: Q30_stories_with_dead_runs
-- Only the job of the story's current status counts, and only since it entered that status.
SELECT DISTINCT s.id, s.status FROM stories s JOIN stage_runs r ON r.story_id = s.id
 WHERE r.status = 'dead'
   AND s.status IN ('collecting', 'verifying', 'writing', 'rendering', 'publishing')
   AND r.stage::text = CASE s.status WHEN 'collecting' THEN 'collect' WHEN 'verifying' THEN 'verify'
                         WHEN 'writing' THEN 'write' WHEN 'rendering' THEN 'render' ELSE 'publish' END
   AND r.run_after >= coalesce((SELECT max(e.at) FROM story_events e
                                 WHERE e.story_id = s.id AND e.to_status = s.status), '-infinity')
   AND NOT EXISTS (SELECT 1 FROM stage_runs l WHERE l.story_id = s.id AND l.stage = r.stage
                    AND l.status IN ('queued', 'running'));

-- name: Q31_trends_state
SELECT (SELECT max(finished_at) FROM stage_runs WHERE stage = 'trends' AND status = 'succeeded') AS last_success,
       EXISTS (SELECT 1 FROM stage_runs WHERE stage = 'trends' AND status IN ('queued', 'running')) AS pending,
       (SELECT trends_interval_minutes FROM desk_settings) AS trends_interval_minutes,
       (SELECT trends_paused FROM desk_settings) AS trends_paused;

-- name: Q32_story_detail
SELECT s.id, s.title, s.topic_key, s.origin, s.status, s.opened_at, s.updated_at,
       c.query, c.requested_at AS collected_at, c.returned,
       (SELECT count(*) FROM story_posts WHERE story_id = s.id) AS kept,
       (SELECT count(*) FROM story_posts WHERE story_id = s.id AND selection = 'selected') AS picked,
       (SELECT count(*) FROM story_posts WHERE story_id = s.id AND selection = 'rejected') AS skipped,
       (SELECT coalesce(sum(returned + referenced), 0) FROM collections WHERE story_id = s.id) AS reads
  FROM stories s
  LEFT JOIN LATERAL (SELECT query, requested_at, returned FROM collections
                      WHERE story_id = s.id ORDER BY id DESC LIMIT 1) c ON true
 WHERE s.id = %(story_id)s;

-- name: Q33_summary
SELECT
  (SELECT count(*) FROM trend_triggers WHERE triggered_at > now() - interval '24 hours') AS spikes,
  (SELECT count(*) FROM trend_triggers t WHERE triggered_at > now() - interval '24 hours'
      AND NOT EXISTS (SELECT 1 FROM editorial_decisions d WHERE d.trigger_id = t.id)) AS spikes_open,
  (SELECT count(*) FROM stories WHERE status = 'awaiting_selection') AS awaiting_selection,
  (SELECT min(updated_at) FROM stories WHERE status = 'awaiting_selection') AS oldest_waiting_since,
  (SELECT count(*) FROM stories WHERE status IN ('collecting', 'collected', 'verifying', 'verified', 'writing',
      'written', 'rendering', 'rendered', 'in_review', 'changes_requested', 'approved', 'publishing')) AS in_progress,
  (SELECT count(*) FROM stories WHERE status = 'failed') AS failed,
  (SELECT count(*) FROM stories WHERE status IN ('verified', 'written', 'rendering', 'in_review')) AS needs_review,
  (SELECT count(*) FROM stories WHERE status = 'published') AS published,
  (SELECT count(*) FROM story_events WHERE to_status = 'published' AND at > date_trunc('day', now())) AS published_today,
  (SELECT coalesce(sum(returned + referenced), 0) FROM collections WHERE requested_at > now() - interval '24 hours') AS post_reads_24h,
  (SELECT coalesce(sum(cost_usd), 0) FROM stage_runs WHERE status = 'succeeded' AND finished_at > now() - interval '24 hours') AS spend_24h;

-- name: Q34_decided_trends
SELECT t.id, t.trend_name, d.kind, d.reason_tag, d.decided_at, d.story_id, s.status AS story_status,
       (SELECT count(*) FROM story_posts sp WHERE sp.story_id = d.story_id AND sp.selection = 'selected') AS picked
  FROM trend_triggers t
  JOIN LATERAL (SELECT kind, reason_tag, decided_at, story_id FROM editorial_decisions
                 WHERE trigger_id = t.id ORDER BY id DESC LIMIT 1) d ON true
  LEFT JOIN stories s ON s.id = d.story_id
 WHERE t.triggered_at > now() - interval '24 hours'
 ORDER BY d.decided_at DESC;

-- name: Q35_set_selection
UPDATE story_posts
   SET selection = %(selection)s::selection_state,
       selected_by = CASE WHEN %(selection)s::selection_state = 'pending' THEN NULL ELSE %(by)s END,
       selected_at = CASE WHEN %(selection)s::selection_state = 'pending' THEN NULL ELSE now() END
 WHERE story_id = %(story_id)s AND x_post_id = %(x_post_id)s
RETURNING rank, engagement, score, flags, source;

-- name: Q36_insert_decision
INSERT INTO editorial_decisions (kind, story_id, trigger_id, x_post_id, reason_tag, note, shown, decided_by)
VALUES (%(kind)s, %(story_id)s, %(trigger_id)s, %(x_post_id)s, %(reason_tag)s, %(note)s, %(shown)s, %(by)s)
RETURNING id;

-- name: Q37_trigger
SELECT id, woeid, trend_key, trend_name, score, signals FROM trend_triggers WHERE id = %(trigger_id)s;

-- name: Q38_insert_snapshot
INSERT INTO trend_snapshots (woeid, observed_at, raw, raw_sha256)
VALUES (%(woeid)s, %(observed_at)s, %(raw)s, %(sha)s)
RETURNING id;

-- name: Q39_insert_trend_row
INSERT INTO trend_rows (snapshot_id, rank, trend_key, trend_name, tweet_count)
VALUES (%(snapshot_id)s, %(rank)s, %(trend_key)s, %(trend_name)s, %(tweet_count)s);

-- name: Q40_insert_trigger
INSERT INTO trend_triggers (woeid, trend_key, trend_name, score, signals, snapshot_id, triggered_at)
VALUES (%(woeid)s, %(trend_key)s, %(trend_name)s, %(score)s, %(signals)s, %(snapshot_id)s, %(at)s)
RETURNING id;

-- name: Q41_insert_user
INSERT INTO x_users (x_user_id, username, raw) VALUES (%(id)s, %(username)s, %(raw)s)
ON CONFLICT (x_user_id) DO NOTHING;

-- name: Q42_insert_collection
INSERT INTO collections (story_id, stage_run_id, query, requested_at, returned, referenced, response, response_sha256)
VALUES (%(story_id)s, %(run_id)s, %(query)s, %(requested_at)s, %(returned)s, %(referenced)s, %(response)s, %(sha)s)
RETURNING id;

-- name: Q43_insert_story_post
INSERT INTO story_posts (story_id, x_post_id, collection_id, rank, engagement, source, score, flags)
VALUES (%(story_id)s, %(x_post_id)s, %(collection_id)s, %(rank)s, %(engagement)s, %(source)s, %(score)s, %(flags)s)
ON CONFLICT (story_id, x_post_id) DO NOTHING;

-- name: Q44_snapshot_history
SELECT observed_at, raw::text AS raw FROM trend_snapshots
 WHERE woeid = %(woeid)s AND observed_at >= %(since)s ORDER BY observed_at;

-- name: Q45_story_for_collect
SELECT s.id, s.title, s.origin,
       (SELECT t.trend_name FROM editorial_decisions d JOIN trend_triggers t ON t.id = d.trigger_id
         WHERE d.story_id = s.id AND d.kind = 'open_story' ORDER BY d.id DESC LIMIT 1) AS trend_name,
       -- when the topic first showed in Trends (within a day before the story opened)
       (SELECT min(sn.observed_at) FROM trend_rows r JOIN trend_snapshots sn ON sn.id = r.snapshot_id
         WHERE r.trend_key = s.topic_key AND sn.observed_at > s.opened_at - interval '24 hours') AS first_seen
  FROM stories s WHERE s.id = %(story_id)s;

-- name: Q46_set_trends_interval
-- Choosing an interval also resumes a paused pull.
UPDATE desk_settings SET trends_interval_minutes = %(minutes)s, trends_paused = false,
       updated_by = %(by)s, updated_at = now()
RETURNING trends_interval_minutes;

-- name: Q47_spend_24h
-- Budget guard before any billed call: X API dollars spent by succeeded jobs in 24 h.
SELECT coalesce(sum(cost_usd), 0)::float AS usd FROM stage_runs
 WHERE status = 'succeeded' AND finished_at > now() - interval '24 hours';

-- name: Q48_story_reads
SELECT coalesce(sum(returned + referenced), 0) AS reads FROM collections WHERE story_id = %(story_id)s;

-- name: Q49_story_posts_raw
-- Re-rank after an expand: every candidate with the post as stored.
SELECT sp.x_post_id, sp.flags, p.raw FROM story_posts sp JOIN x_posts p USING (x_post_id)
 WHERE sp.story_id = %(story_id)s AND p.raw IS NOT NULL;

-- name: Q50_set_rank
UPDATE story_posts SET rank = %(rank)s, score = %(score)s
 WHERE story_id = %(story_id)s AND x_post_id = %(x_post_id)s;

-- name: Q51_enqueue_expand
-- The person asked to search one protagonist; one live expand per story at a time.
INSERT INTO stage_runs (story_id, stage, params) VALUES (%(story_id)s, 'expand', %(params)s)
ON CONFLICT DO NOTHING
RETURNING id;

-- name: Q52_story_collections
SELECT response::text AS response FROM collections
 WHERE story_id = %(story_id)s AND response IS NOT NULL ORDER BY id;

-- name: Q53_story_expands
SELECT params->>'from' AS handle, status::text AS status, error FROM stage_runs
 WHERE story_id = %(story_id)s AND stage = 'expand' ORDER BY id;

-- ------------------------------------------------------------ verify and write (0004)
-- name: Q54_selected_posts_raw
-- Verifier and writer input: the picked posts as X returned them, with their authors.
SELECT p.x_post_id, p.raw AS post, p.raw_sha256, p.first_seen_at, u.raw AS author FROM story_posts sp
  JOIN x_posts p USING (x_post_id)
  LEFT JOIN x_users u ON u.x_user_id = p.author_id
 WHERE sp.story_id = %(story_id)s AND sp.selection = 'selected' AND p.raw IS NOT NULL
 ORDER BY sp.rank, p.x_post_id;

-- name: Q55_story_status
SELECT id, title, status::text AS status FROM stories WHERE id = %(story_id)s;

-- name: Q56_insert_claim
-- Same text in the same story is the same claim; a re-check adds an assessment, not a claim.
WITH ins AS (
  INSERT INTO claims (story_id, text, kind, stage_run_id)
  VALUES (%(story_id)s, %(text)s, %(kind)s, %(run_id)s)
  ON CONFLICT (story_id, text) DO NOTHING RETURNING id)
SELECT id FROM ins
UNION ALL SELECT id FROM claims WHERE story_id = %(story_id)s AND text = %(text)s
LIMIT 1;

-- name: Q57_insert_claim_source
INSERT INTO claim_sources (claim_id, x_post_id) VALUES (%(claim_id)s, %(x_post_id)s)
ON CONFLICT DO NOTHING;

-- name: Q58_insert_evidence
-- The same page with the same content is one evidence row.
WITH ins AS (
  INSERT INTO evidence (url, canonical_url, publisher, published_at, retrieved_at, content_sha256, excerpt, source_check)
  VALUES (%(url)s, %(canonical_url)s, %(publisher)s, %(published_at)s, %(retrieved_at)s, %(sha)s, %(excerpt)s, %(source_check)s)
  ON CONFLICT (canonical_url, content_sha256) DO NOTHING RETURNING id)
SELECT id FROM ins
UNION ALL SELECT id FROM evidence WHERE canonical_url = %(canonical_url)s AND content_sha256 = %(sha)s
LIMIT 1;

-- name: Q59_insert_assessment
INSERT INTO claim_assessments (claim_id, stage_run_id, verdict, rationale)
VALUES (%(claim_id)s, %(run_id)s, %(verdict)s, %(rationale)s) RETURNING id;

-- name: Q60_insert_assessment_evidence
INSERT INTO assessment_evidence (assessment_id, evidence_id, stance, quote)
VALUES (%(assessment_id)s, %(evidence_id)s, %(stance)s, %(quote)s)
ON CONFLICT DO NOTHING;

-- name: Q61_succeed_llm_run
UPDATE stage_runs SET status = 'succeeded', finished_at = now(), locked_by = NULL,
       lease_expires_at = NULL, cost_usd = %(cost_usd)s, model = %(model)s, code_version = %(code_version)s
 WHERE id = %(run_id)s AND status = 'running'
RETURNING id;

-- name: Q62_latest_verification
-- The claims checked by the story's newest successful verify run, with verdicts and evidence.
WITH run AS (SELECT id, finished_at, model FROM stage_runs
              WHERE story_id = %(story_id)s AND stage = 'verify' AND status = 'succeeded'
              ORDER BY id DESC LIMIT 1)
SELECT c.id, c.text, c.kind, a.verdict::text AS verdict, a.rationale,
       run.id AS run_id, run.finished_at, run.model,
       (SELECT coalesce(array_agg(cs.x_post_id ORDER BY cs.x_post_id), '{}')
          FROM claim_sources cs WHERE cs.claim_id = c.id) AS x_post_ids,
       (SELECT coalesce(jsonb_agg(jsonb_build_object(
                 'url', e.url, 'canonical_url', e.canonical_url, 'publisher', e.publisher,
                 'published_at', e.published_at, 'stance', ae.stance, 'quote', ae.quote,
                 'source_check', e.source_check, 'id', e.id) ORDER BY e.id), '[]'::jsonb)
          FROM assessment_evidence ae JOIN evidence e ON e.id = ae.evidence_id
         WHERE ae.assessment_id = a.id) AS evidence
  FROM run JOIN claim_assessments a ON a.stage_run_id = run.id JOIN claims c ON c.id = a.claim_id
 ORDER BY a.id;

-- name: Q63_verified_stories
-- Verified stories with the verdict counts of their newest verify run (the orchestrator decides).
SELECT s.id,
       count(*) FILTER (WHERE a.verdict = 'supported') AS supported,
       count(*) FILTER (WHERE a.verdict = 'refuted') AS refuted,
       count(*) FILTER (WHERE a.verdict = 'not_enough_info') AS not_enough_info
  FROM stories s
  LEFT JOIN claim_assessments a ON a.stage_run_id = (
         SELECT max(id) FROM stage_runs r WHERE r.story_id = s.id AND r.stage = 'verify' AND r.status = 'succeeded')
 WHERE s.status = 'verified'
 GROUP BY s.id ORDER BY s.id;

-- name: Q64_latest_drafts
-- The artifacts of the story's newest successful write run.
SELECT a.id, a.kind::text AS kind, a.content, a.created_at, r.model, r.id AS run_id
  FROM artifacts a JOIN stage_runs r ON r.id = a.stage_run_id
 WHERE a.stage_run_id = (SELECT max(stage_run_id) FROM artifacts WHERE story_id = %(story_id)s AND kind <> 'video')
 ORDER BY a.id;

-- name: Q65_insert_artifact
INSERT INTO artifacts (story_id, kind, stage_run_id, content)
VALUES (%(story_id)s, %(kind)s, %(run_id)s, %(content)s) RETURNING id;

-- name: Q66_insert_artifact_claim
-- Rule A (trigger): only claims whose current verdict is supported may be linked.
INSERT INTO artifact_claims (artifact_id, claim_id) VALUES (%(artifact_id)s, %(claim_id)s)
ON CONFLICT DO NOTHING;

-- name: Q67_latest_run
-- The newest run of one stage for a story: what the page shows while it works or fails.
SELECT r.id, r.status::text AS status, r.attempt, r.error, r.run_after, r.started_at, r.finished_at, r.model,
       r.progress,
       (SELECT f.error FROM stage_runs f WHERE f.story_id = r.story_id AND f.stage = r.stage
           AND f.status = 'failed' ORDER BY f.id DESC LIMIT 1) AS last_error
  FROM stage_runs r WHERE r.story_id = %(story_id)s AND r.stage = %(stage)s
 ORDER BY r.id DESC LIMIT 1;

-- name: Q68_writing_entry
-- How the story last entered `writing`: after verification, or the person skipped it.
SELECT from_status::text AS from_status, actor, note, at FROM story_events
 WHERE story_id = %(story_id)s AND to_status = 'writing'
 ORDER BY id DESC LIMIT 1;

-- name: Q69_verification_counts
SELECT count(*) FILTER (WHERE a.verdict = 'supported') AS supported,
       count(*) FILTER (WHERE a.verdict = 'refuted') AS refuted,
       count(*) FILTER (WHERE a.verdict = 'not_enough_info') AS not_enough_info
  FROM claim_assessments a
 WHERE a.stage_run_id = (SELECT max(id) FROM stage_runs
                          WHERE story_id = %(story_id)s AND stage = 'verify' AND status = 'succeeded');

-- name: Q70_story_media
-- The media objects X returned with the story's collections (newest first; one per media_key is kept in Python).
SELECT m.value AS media
  FROM collections c, jsonb_array_elements(coalesce(c.response::jsonb #> '{includes,media}', '[]'::jsonb)) m
 WHERE c.story_id = %(story_id)s AND c.response IS NOT NULL
 ORDER BY c.id DESC;

-- name: Q71_asset_keys
SELECT source_key, status FROM assets WHERE story_id = %(story_id)s;

-- name: Q72_upsert_asset
-- New asset, or a new try at one that failed before. A good one is never replaced.
INSERT INTO assets (story_id, kind, source_key, status, error, x_post_id, evidence_id, target_id, source_url,
                    attribution, description, quote, path, mime, bytes, sha256, width, height, duration_ms, created_by)
VALUES (%(story_id)s, %(kind)s, %(source_key)s, %(status)s, %(error)s, %(x_post_id)s, %(evidence_id)s, %(target_id)s,
        %(source_url)s, %(attribution)s, %(description)s, %(quote)s, %(path)s, %(mime)s, %(bytes)s, %(sha256)s,
        %(width)s, %(height)s, %(duration_ms)s, %(created_by)s)
ON CONFLICT (story_id, source_key) DO UPDATE
   SET status = EXCLUDED.status, error = EXCLUDED.error, path = EXCLUDED.path, mime = EXCLUDED.mime,
       bytes = EXCLUDED.bytes, sha256 = EXCLUDED.sha256, width = EXCLUDED.width, height = EXCLUDED.height,
       duration_ms = EXCLUDED.duration_ms, description = EXCLUDED.description, quote = EXCLUDED.quote,
       source_url = EXCLUDED.source_url, attribution = EXCLUDED.attribution, created_at = now()
 WHERE assets.status = 'failed'
RETURNING id;

-- name: Q73_story_assets
SELECT a.id, a.kind, a.source_key, a.status, a.error, a.x_post_id, a.evidence_id, a.target_id, a.source_url,
       a.attribution, a.description, a.quote, a.path, a.mime, a.bytes, a.width, a.height, a.duration_ms,
       a.sha256, a.created_by, a.created_at, a.selected, a.selected_by, a.selected_at, a.review,
       t.origin AS target_origin, t.kind AS target_kind, t.what AS target_what, t.why AS target_why
  FROM assets a LEFT JOIN asset_targets t ON t.id = a.target_id
 WHERE a.story_id = %(story_id)s ORDER BY a.id;

-- name: Q74_asset
SELECT id, story_id, kind, status, path, mime, attribution, description, source_url, evidence_id, quote,
       target_id, selected FROM assets
 WHERE id = %(asset_id)s;

-- name: Q75_insert_upload
-- A file the person uploaded; the same file twice is one asset.
-- source_url: the page it is a screenshot of, when the person uploads it for an asset that failed.
INSERT INTO assets (story_id, kind, source_key, status, attribution, description, source_url, path, mime, bytes, sha256,
                    created_by)
VALUES (%(story_id)s, 'upload', 'upload:' || %(sha256)s, 'ok', %(attribution)s, %(description)s, %(source_url)s,
        %(path)s, %(mime)s, %(bytes)s, %(sha256)s, %(created_by)s)
ON CONFLICT (story_id, source_key) DO NOTHING
RETURNING id;

-- name: Q76_change_request
-- The person's newest request for changes on the story (its note goes to the writer).
SELECT note, decided_by, decided_at FROM editorial_decisions
 WHERE story_id = %(story_id)s AND kind = 'request_changes'
 ORDER BY id DESC LIMIT 1;

-- name: Q77_stories_needing_assets
-- Stories whose material changed since their last assets run: the person confirmed the
-- picked posts (the story entered verifying or writing) or a verification finished.
SELECT s.id FROM stories s
 WHERE s.status IN ('verifying', 'verified', 'writing', 'written', 'rendering', 'rendered', 'in_review',
                    'changes_requested', 'failed')
   AND EXISTS (SELECT 1 FROM story_posts p WHERE p.story_id = s.id AND p.selection = 'selected')
   AND NOT EXISTS (
     SELECT 1 FROM stage_runs r WHERE r.story_id = s.id AND r.stage = 'assets'
        AND r.status IN ('queued', 'running', 'succeeded', 'dead')
        AND r.run_after >= greatest(
              (SELECT max(e.at) FROM story_events e WHERE e.story_id = s.id AND e.to_status IN ('verifying', 'writing')),
              (SELECT max(v.finished_at) FROM stage_runs v WHERE v.story_id = s.id AND v.stage = 'verify'
                  AND v.status = 'succeeded'),
              '-infinity'::timestamptz))
 ORDER BY s.id;

-- name: Q78_insert_asset_target
-- The first mention of a page wins; the same page found again is a no-op.
INSERT INTO asset_targets (story_id, url, origin, kind, what, why, publisher, x_post_id, run_id)
VALUES (%(story_id)s, %(url)s, %(origin)s, %(kind)s, %(what)s, %(why)s, %(publisher)s, %(x_post_id)s, %(run_id)s)
ON CONFLICT (story_id, url) DO NOTHING
RETURNING id;

-- name: Q79_asset_targets
SELECT id, url, origin, kind, what, why, publisher, x_post_id FROM asset_targets
 WHERE story_id = %(story_id)s ORDER BY id;

-- name: Q80_assets_run
-- The story's newest assets job (live or finished), for "collecting…" on the story page.
SELECT status::text AS status, run_after, started_at, finished_at FROM stage_runs
 WHERE story_id = %(story_id)s AND stage = 'assets'
 ORDER BY id DESC LIMIT 1;

-- name: Q81_select_asset
-- The editor's pick for the video. Only a collected asset can be picked.
UPDATE assets SET selected = %(selected)s, selected_by = %(by)s, selected_at = now()
 WHERE id = %(asset_id)s AND story_id = %(story_id)s AND status = 'ok'
RETURNING id;

-- name: Q82_fill_failed_asset
-- The editor's own capture or upload in place of an asset the robot could not make.
UPDATE assets SET status = 'ok', error = NULL, path = %(path)s, mime = %(mime)s, bytes = %(bytes)s,
       sha256 = %(sha256)s, width = %(width)s, height = %(height)s, duration_ms = NULL,
       description = %(description)s, created_by = %(by)s, created_at = now()
 WHERE id = %(asset_id)s AND story_id = %(story_id)s AND status = 'failed'
RETURNING id;

-- name: Q83_set_asset_review
-- What the AI saw in a video (segments with times), for the edit script.
UPDATE assets SET review = %(review)s WHERE id = %(asset_id)s RETURNING id;

-- name: Q84_selected_assets
-- The assets the editor picked for the video.
SELECT id, kind, status, x_post_id, source_url, attribution, description, quote, path, mime, sha256,
       width, height, duration_ms, review
  FROM assets WHERE story_id = %(story_id)s AND selected AND status = 'ok' ORDER BY id;

-- name: Q85_run_progress
-- A running job says what it is doing and keeps its lease (the video step waits on the person).
UPDATE stage_runs SET progress = %(progress)s, lease_expires_at = now() + %(lease)s::interval
 WHERE id = %(run_id)s AND status = 'running'
RETURNING id;

-- name: Q93_entered_status
-- The event that put the story in its status now: one visit to a step (retries within it share it),
-- where it came from and who moved it.
SELECT id AS event_id, from_status::text AS from_status, actor
  FROM story_events WHERE story_id = %(story_id)s AND to_status = %(status)s::story_status
 ORDER BY id DESC LIMIT 1;

-- name: Q94_published
-- Every published story: the main post, its source replies and the video that was approved.
SELECT s.id, s.title, p.url, p.text, p.x_post_id, p.confirmed_at,
       (SELECT count(*) FROM publications r WHERE r.approval_id = p.approval_id AND r.position > 0) AS replies,
       (SELECT a.id FROM approval_artifacts aa JOIN artifacts a ON a.id = aa.artifact_id
         WHERE aa.approval_id = p.approval_id AND a.kind = 'video') AS video_id,
       ap.reviewer
  FROM stories s
  JOIN LATERAL (SELECT * FROM publications x WHERE x.story_id = s.id AND x.position = 0 AND x.status = 'done'
                 ORDER BY x.id DESC LIMIT 1) p ON true
  JOIN approvals ap ON ap.id = p.approval_id
 WHERE s.status = 'published'
 ORDER BY p.confirmed_at DESC;

-- name: Q86_insert_file_artifact
INSERT INTO artifacts (story_id, kind, stage_run_id, file_path, file_sha256, duration_s)
VALUES (%(story_id)s, %(kind)s, %(run_id)s, %(path)s, %(sha256)s, %(duration_s)s) RETURNING id;

-- name: Q87_latest_video
SELECT a.id, a.file_path, a.file_sha256, a.duration_s, a.created_at, a.stage_run_id, r.progress
  FROM artifacts a JOIN stage_runs r ON r.id = a.stage_run_id
 WHERE a.story_id = %(story_id)s AND a.kind = 'video'
 ORDER BY a.id DESC LIMIT 1;

-- name: Q88_insert_approval
INSERT INTO approvals (story_id, decision, reviewer, draft_sha256, video_sha256, note)
VALUES (%(story_id)s, 'approved', %(reviewer)s, %(draft_sha256)s, %(video_sha256)s, %(note)s) RETURNING id;

-- name: Q89_insert_approval_artifact
INSERT INTO approval_artifacts (approval_id, artifact_id) VALUES (%(approval_id)s, %(artifact_id)s);

-- name: Q90_latest_approval
-- The newest approval to publish, and exactly what it covered.
SELECT p.id, p.reviewer, p.draft_sha256, p.video_sha256, p.decided_at,
       (SELECT jsonb_agg(jsonb_build_object('id', a.id, 'kind', a.kind::text, 'content', a.content,
                                            'file_path', a.file_path, 'file_sha256', a.file_sha256))
          FROM approval_artifacts aa JOIN artifacts a ON a.id = aa.artifact_id WHERE aa.approval_id = p.id) AS artifacts
  FROM approvals p
 WHERE p.story_id = %(story_id)s AND p.decision = 'approved'
 ORDER BY p.id DESC LIMIT 1;

-- name: Q91_insert_publication
INSERT INTO publications (story_id, approval_id, position, text, evidence_id, status, x_post_id, url,
                          clicked_at, confirmed_at)
VALUES (%(story_id)s, %(approval_id)s, %(position)s, %(text)s, %(evidence_id)s, 'done', %(x_post_id)s, %(url)s,
        now(), now())
ON CONFLICT (approval_id, position) DO NOTHING;

-- name: Q92_story_publications
SELECT p.position, p.text, p.status::text AS status, p.x_post_id, p.url, p.confirmed_at
  FROM publications p
 WHERE p.approval_id = (SELECT max(approval_id) FROM publications WHERE story_id = %(story_id)s)
 ORDER BY p.position;

-- name: Q95_review_videos
-- Stories in final review: the progress of the run that made the video (its parts' Dreamina sessions),
-- and every render run's progress (the generations already used, seen or followed).
SELECT s.id AS story_id,
       (SELECT r.progress FROM artifacts a JOIN stage_runs r ON r.id = a.stage_run_id
         WHERE a.story_id = s.id AND a.kind = 'video' ORDER BY a.id DESC LIMIT 1) AS progress,
       (SELECT jsonb_agg(jsonb_build_object('id', r.id, 'progress', r.progress) ORDER BY r.id)
          FROM stage_runs r WHERE r.story_id = s.id AND r.stage = 'render' AND r.progress IS NOT NULL) AS history
  FROM stories s WHERE s.status = 'in_review';

-- name: Q96_render_history
SELECT id, progress FROM stage_runs
 WHERE story_id = %(story_id)s AND stage = 'render' AND progress IS NOT NULL ORDER BY id;

-- name: Q97_rendering_visits
-- Every visit to the video step, newest first (a kept part file is named after its visit).
SELECT id FROM story_events WHERE story_id = %(story_id)s AND to_status = 'rendering' ORDER BY id DESC;

-- name: Q98_demo_story_triggers
-- Demo export: the trend each story was first opened from, as the Today page showed it at the time.
SELECT DISTINCT ON (d.story_id) d.story_id, t.id, t.trend_key, t.trend_name, t.score, t.signals, t.triggered_at, d.decided_at
  FROM editorial_decisions d JOIN trend_triggers t ON t.id = d.trigger_id
 WHERE d.kind = 'open_story' AND d.story_id = ANY(%(story_ids)s)
 ORDER BY d.story_id, d.id;

-- name: Q99_demo_trend_history
-- Demo export: one trend's tweet counts in the 6 hours before it was opened (the sparkline then).
SELECT s.observed_at, r.tweet_count, r.rank
  FROM trend_rows r JOIN trend_snapshots s ON s.id = r.snapshot_id
 WHERE r.trend_key = %(key)s AND s.observed_at BETWEEN %(until)s - interval '6 hours' AND %(until)s
 ORDER BY s.observed_at;

-- name: Q100_set_trends_paused
-- Pause or resume the automatic Trends pull (the orchestrator reads it on its next tick).
UPDATE desk_settings SET trends_paused = %(paused)s, updated_by = %(by)s, updated_at = now()
RETURNING trends_paused;

-- name: Q101_insert_tool_call
INSERT INTO tool_calls (run_id, tool, operation, error, model, input_tokens, output_tokens, thinking_tokens,
                        duration_ms, timed_out)
VALUES (%(run_id)s, %(tool)s, %(operation)s, %(error)s, %(model)s, %(input_tokens)s, %(output_tokens)s,
        %(thinking_tokens)s, %(duration_ms)s, %(timed_out)s);

-- name: Q102_metrics_stages
-- Monitoring, per stage. An attempt is one execution (succeeded or failed); a job is a chain of attempts
-- that ended (succeeded, or `dead`: the extra row written when it gave up, which never executed).
-- Durations are of attempts that produced something: a job that found the story had moved on ends as
-- succeeded in no time (verify/write leave `model` empty then, render never reaches `done`). A render's
-- time leaves out its wait for the person's Generate click (`waited_s`); older renders did not record
-- that wait, so they have no duration here rather than a misleading one.
WITH runs AS (
  SELECT stage, status, attempt, error, finished_at, cost_usd, story_id,
         CASE WHEN status <> 'succeeded' OR started_at IS NULL THEN NULL
              WHEN stage IN ('verify', 'write') AND model IS NULL THEN NULL
              WHEN stage = 'render' AND (progress->>'phase' IS DISTINCT FROM 'done' OR NOT progress ? 'waited_s') THEN NULL
              ELSE greatest(extract(epoch FROM finished_at - started_at)
                            - CASE WHEN stage = 'render' THEN (progress->>'waited_s')::numeric ELSE 0 END, 0)
         END::float AS secs
    FROM stage_runs
   WHERE status IN ('succeeded', 'failed', 'dead') AND finished_at > now() - %(days)s * interval '1 day')
SELECT stage::text AS stage,
       count(*) FILTER (WHERE status IN ('succeeded', 'failed')) AS attempts,
       count(*) FILTER (WHERE status = 'failed') AS failed_attempts,
       count(*) FILTER (WHERE status IN ('succeeded', 'dead')) AS jobs,
       count(*) FILTER (WHERE status = 'succeeded') AS jobs_succeeded,
       count(*) FILTER (WHERE status = 'dead' OR (status = 'succeeded' AND attempt > 1)) AS jobs_retried,
       count(secs) AS timed,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY secs) AS median_s,
       max(secs) AS slowest_s,
       coalesce(sum(cost_usd), 0)::float AS x_usd,
       (array_agg(error ORDER BY finished_at DESC) FILTER (WHERE status = 'failed'))[1] AS last_error,
       (array_agg(story_id ORDER BY finished_at DESC) FILTER (WHERE status = 'failed'))[1] AS last_failed_story,
       max(finished_at) FILTER (WHERE status = 'failed') AS last_failed_at
  FROM runs GROUP BY stage;

-- name: Q103_metrics_queue
-- Monitoring, now: `ready` jobs should be picked up within seconds; an old one means its worker is not
-- running or is busy. `later` jobs wait for their retry time.
SELECT stage::text AS stage,
       count(*) FILTER (WHERE status = 'queued' AND run_after <= now()) AS ready,
       count(*) FILTER (WHERE status = 'queued' AND run_after > now()) AS later,
       count(*) FILTER (WHERE status = 'running') AS running,
       min(run_after) FILTER (WHERE status = 'queued' AND run_after <= now()) AS ready_since
  FROM stage_runs WHERE status IN ('queued', 'running') GROUP BY stage;

-- name: Q104_metrics_stories
-- Monitoring: where the stories opened in the window are now.
SELECT count(*) AS opened,
       count(*) FILTER (WHERE status = 'published') AS published,
       count(*) FILTER (WHERE status = 'failed') AS failed,
       count(*) FILTER (WHERE status IN ('abandoned', 'rejected')) AS dropped,
       count(*) FILTER (WHERE status NOT IN ('published', 'failed', 'abandoned', 'rejected')) AS in_progress
  FROM stories WHERE opened_at > now() - %(days)s * interval '1 day';

-- name: Q105_metrics_end_to_end
-- Monitoring: opened to posted, for each story published in the window, split by who it was waiting on.
WITH pub AS (
  SELECT story_id, min(at) AS published_at FROM story_events WHERE to_status = 'published'
   GROUP BY story_id HAVING min(at) > now() - %(days)s * interval '1 day'),
spans AS (
  SELECT e.story_id, e.to_status,
         extract(epoch FROM lead(e.at) OVER (PARTITION BY e.story_id ORDER BY e.id) - e.at) AS secs
    FROM story_events e JOIN pub ON pub.story_id = e.story_id AND e.at <= pub.published_at)
SELECT s.id, s.title, pub.published_at,
       coalesce(sum(secs), 0)::float AS total_s,
       coalesce(sum(secs) FILTER (WHERE to_status IN ('awaiting_selection', 'verified', 'written', 'in_review')), 0)::float AS person_s,
       coalesce(sum(secs) FILTER (WHERE to_status = 'rendering'), 0)::float AS video_s,
       coalesce(sum(secs) FILTER (WHERE to_status = 'failed'), 0)::float AS stopped_s,
       coalesce(sum(secs) FILTER (WHERE to_status NOT IN ('awaiting_selection', 'verified', 'written', 'in_review',
                                                          'rendering', 'failed')), 0)::float AS system_s
  FROM pub JOIN stories s ON s.id = pub.story_id JOIN spans ON spans.story_id = s.id
 GROUP BY s.id, s.title, pub.published_at ORDER BY pub.published_at DESC;

-- name: Q106_metrics_tools
SELECT c.tool, count(*) AS calls, count(c.error) AS failures, count(*) FILTER (WHERE c.timed_out) AS timeouts,
       (array_agg(c.error ORDER BY c.id DESC) FILTER (WHERE c.error IS NOT NULL))[1] AS last_error,
       (array_agg(r.story_id ORDER BY c.id DESC) FILTER (WHERE c.error IS NOT NULL))[1] AS last_failed_story,
       max(c.at) FILTER (WHERE c.error IS NOT NULL) AS last_failed_at
  FROM tool_calls c JOIN stage_runs r ON r.id = c.run_id
 WHERE c.at > now() - %(days)s * interval '1 day' GROUP BY c.tool;

-- name: Q107_metrics_tokens
SELECT operation, model, count(*) AS calls, sum(input_tokens) AS input_tokens,
       sum(output_tokens) AS output_tokens, sum(thinking_tokens) AS thinking_tokens
  FROM tool_calls
 WHERE at > now() - %(days)s * interval '1 day'
   AND (input_tokens IS NOT NULL OR output_tokens IS NOT NULL OR thinking_tokens IS NOT NULL)
 GROUP BY operation, model;

-- name: Q108_metrics_recording_since
SELECT min(at) AS since FROM tool_calls;

-- name: Q109_story_runs
-- A story's run history: every attempt of every job, oldest first.
SELECT id, stage::text AS stage, attempt, status::text AS status, run_after, started_at, finished_at, error,
       (progress->>'waited_s')::float AS waited_s
  FROM stage_runs WHERE story_id = %(story_id)s ORDER BY id;

-- name: Q110_story_calls
-- The external calls those attempts made.
SELECT c.run_id, c.tool, c.operation, c.error, c.timed_out, c.duration_ms, c.model,
       c.input_tokens, c.output_tokens, c.thinking_tokens, c.at
  FROM tool_calls c JOIN stage_runs r ON r.id = c.run_id
 WHERE r.story_id = %(story_id)s ORDER BY c.id;
