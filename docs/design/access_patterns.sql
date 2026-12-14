-- Access patterns, design draft v0.2. Each block starts with "-- name:".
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
RETURNING r.id, r.story_id, r.attempt;

-- name: Q02_reclaim_expired_leases
-- A worker that crashed stops renewing its lease; its job is retried with
-- backoff, or marked dead after the 5th attempt (a person decides).
WITH expired AS (
  UPDATE stage_runs SET status = 'failed', finished_at = now(),
         error = 'lease expired (worker ' || locked_by || ')', locked_by = NULL, lease_expires_at = NULL
   WHERE status = 'running' AND lease_expires_at < now()
  RETURNING story_id, stage, attempt)
INSERT INTO stage_runs (story_id, stage, attempt, run_after, status, finished_at, error)
SELECT story_id, stage, attempt + 1,
       now() + (interval '1 minute' * power(4, attempt)),
       CASE WHEN attempt + 1 > 4 THEN 'dead'::run_status ELSE 'queued' END,
       CASE WHEN attempt + 1 > 4 THEN now() END,
       CASE WHEN attempt + 1 > 4 THEN 'gave up after 4 attempts' END
  FROM expired
RETURNING id, story_id, stage, attempt, status;

-- name: Q03_open_or_join_story
-- Dedup: a trigger joins the open story for its topic, or opens one.
INSERT INTO stories (topic_key, title, origin)
VALUES (%(topic_key)s, %(title)s, 'trend')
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
-- Frontend "pick posts": candidates with metrics and the current choice.
SELECT sp.x_post_id, sp.rank, sp.engagement, sp.selection,
       p.raw->>'text' AS text, p.raw->'public_metrics' AS metrics, u.username
  FROM story_posts sp JOIN x_posts p USING (x_post_id) LEFT JOIN x_users u ON u.x_user_id = p.author_id
 WHERE sp.story_id = %(story_id)s
 ORDER BY sp.rank;

-- name: Q23_board
-- Frontend pipeline board: every open story, its status, and its live job.
SELECT s.id, s.title, s.status, s.updated_at, r.stage, r.status AS run_status, r.attempt, r.error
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
