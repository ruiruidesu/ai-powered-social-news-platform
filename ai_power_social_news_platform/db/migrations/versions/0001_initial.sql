-- AI Power Social News Platform: initial schema (migration 0001), from design v0.2 (PostgreSQL 16)
-- Design notes and validation: docs/design/. Changes after this go in new migrations.
-- v0.2: semi-automatic. A person picks the posts before verification; every
-- editorial decision is logged so later automation can be measured against it.
--
-- Layers: trend signals -> raw X content (append-only) -> claims and evidence
-- (assessments append-only) -> artifacts -> approvals -> publications.
-- stage_runs is the work queue; stories.status is the summary the
-- Orchestrator and people read. All times are timestamptz (UTC).

CREATE SCHEMA IF NOT EXISTS news;
SET search_path = news, public;

-- ---------------------------------------------------------------- enums
CREATE TYPE story_status AS ENUM (
  'collecting', 'collected', 'awaiting_selection', 'verifying', 'verified', 'rejected',
  'writing', 'written', 'rendering', 'rendered', 'in_review',
  'changes_requested', 'approved', 'publishing', 'published',
  'failed', 'abandoned');
CREATE TYPE stage_name AS ENUM ('trends', 'collect', 'verify', 'write', 'render', 'publish', 'compliance');
CREATE TYPE run_status AS ENUM ('queued', 'running', 'succeeded', 'failed', 'dead');
CREATE TYPE verdict AS ENUM ('supported', 'refuted', 'not_enough_info');  -- FEVER labels
CREATE TYPE stance AS ENUM ('supports', 'refutes', 'context');
CREATE TYPE x_content_state AS ENUM ('available', 'deleted', 'withheld', 'protected', 'edited', 'purged');
CREATE TYPE artifact_kind AS ENUM ('voiceover_script', 'news_brief', 'social_post', 'visual_plan', 'video');
CREATE TYPE publication_status AS ENUM ('pending', 'clicked', 'done', 'abandoned');
CREATE TYPE selection_state AS ENUM ('pending', 'selected', 'rejected');

-- ---------------------------------------------------------------- trend signals
CREATE TABLE trend_snapshots (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  woeid         integer     NOT NULL,
  observed_at   timestamptz NOT NULL,
  raw           json        NOT NULL,           -- json keeps the exact text; jsonb would reorder keys
  raw_sha256    text        NOT NULL CHECK (raw_sha256 ~ '^[0-9a-f]{64}$'),  -- of the bytes received
  UNIQUE (woeid, observed_at)
);

CREATE TABLE trend_rows (
  snapshot_id   bigint  NOT NULL REFERENCES trend_snapshots ON DELETE CASCADE,
  rank          integer NOT NULL CHECK (rank >= 1),
  trend_key     text    NOT NULL,               -- normalized name
  trend_name    text    NOT NULL,               -- as shown by X
  tweet_count   bigint  CHECK (tweet_count >= 0),
  PRIMARY KEY (snapshot_id, trend_key)
);
CREATE INDEX trend_rows_key ON trend_rows (trend_key);

-- ---------------------------------------------------------------- stories
CREATE TABLE stories (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  topic_key     text        NOT NULL,           -- normalized trend name or keyword
  title         text        NOT NULL,
  origin        text        NOT NULL CHECK (origin IN ('trend', 'manual')),
  status        story_status NOT NULL DEFAULT 'collecting',
  opened_at     timestamptz NOT NULL DEFAULT now(),
  closed_at     timestamptz,                    -- set on published / rejected / abandoned
  updated_at    timestamptz NOT NULL DEFAULT now(),
  CHECK ((closed_at IS NULL) = (status NOT IN ('published', 'rejected', 'abandoned')))
);
-- Dedup rule: at most one open story per topic.
CREATE UNIQUE INDEX stories_one_open_per_topic ON stories (topic_key) WHERE closed_at IS NULL;
CREATE INDEX stories_status ON stories (status) WHERE closed_at IS NULL;

CREATE TABLE trend_triggers (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  woeid         integer     NOT NULL,
  trend_key     text        NOT NULL,
  trend_name    text        NOT NULL,
  score         real        NOT NULL,
  signals       jsonb       NOT NULL,           -- new_entry, growth_ratio, rank_jump, rising_streak
  snapshot_id   bigint      NOT NULL REFERENCES trend_snapshots,
  story_id      bigint      REFERENCES stories, -- story created or joined
  triggered_at  timestamptz NOT NULL
);
CREATE INDEX trend_triggers_cooldown ON trend_triggers (woeid, trend_key, triggered_at DESC);

-- Every legal status change, with who made it. Written only by set_story_status().
CREATE TABLE story_events (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id      bigint      NOT NULL REFERENCES stories,
  from_status   story_status,
  to_status     story_status NOT NULL,
  actor         text        NOT NULL,           -- agent role or reviewer name
  note          text,
  at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX story_events_story ON story_events (story_id, at);

-- A story's creation is its first event, so the funnel counts every story.
CREATE FUNCTION story_created_event() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = news, pg_temp AS $$
BEGIN
  INSERT INTO story_events (story_id, from_status, to_status, actor) VALUES (NEW.id, NULL, NEW.status, session_user);
  RETURN NULL;
END $$;
CREATE TRIGGER stories_created AFTER INSERT ON stories FOR EACH ROW EXECUTE FUNCTION story_created_event();

-- ---------------------------------------------------------------- work queue
CREATE TABLE stage_runs (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id         bigint      REFERENCES stories,   -- NULL for global jobs (compliance)
  stage            stage_name  NOT NULL,
  attempt          integer     NOT NULL DEFAULT 1 CHECK (attempt BETWEEN 1 AND 5),
  status           run_status  NOT NULL DEFAULT 'queued',
  run_after        timestamptz NOT NULL DEFAULT now(),  -- backoff
  locked_by        text,
  lease_expires_at timestamptz,
  started_at       timestamptz,
  finished_at      timestamptz,
  code_version     text,                        -- git commit of the worker
  model            text,                        -- LLM model id, when used
  prompt_sha256    text,
  cost_usd         numeric(10,4) CHECK (cost_usd >= 0),
  error            text,
  UNIQUE (story_id, stage, attempt),
  CHECK ((status = 'running') = (locked_by IS NOT NULL AND lease_expires_at IS NOT NULL)),
  CHECK (status NOT IN ('succeeded', 'failed', 'dead') OR finished_at IS NOT NULL)
);
-- At most one live run per story and stage.
CREATE UNIQUE INDEX stage_runs_one_live ON stage_runs (story_id, stage)
  WHERE status IN ('queued', 'running');
CREATE INDEX stage_runs_ready ON stage_runs (stage, run_after) WHERE status = 'queued';
CREATE INDEX stage_runs_leases ON stage_runs (lease_expires_at) WHERE status = 'running';

-- ---------------------------------------------------------------- raw X content
CREATE TABLE x_users (
  x_user_id     text PRIMARY KEY CHECK (x_user_id ~ '^[0-9]+$'),
  username      text,
  raw           jsonb,                          -- NULL after purge
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  state         x_content_state NOT NULL DEFAULT 'available'
);

CREATE TABLE x_posts (
  x_post_id      text PRIMARY KEY CHECK (x_post_id ~ '^[0-9]+$'),
  author_id      text REFERENCES x_users,
  created_at     timestamptz,                   -- event time (X)
  first_seen_at  timestamptz NOT NULL DEFAULT now(),  -- observed time (us)
  last_seen_at   timestamptz NOT NULL DEFAULT now(),
  initial_post_id text,                         -- edit_history_tweet_ids[0]
  raw            jsonb,                         -- the post object, queryable; NULL after purge
  raw_sha256     text NOT NULL CHECK (raw_sha256 ~ '^[0-9a-f]{64}$'),  -- of canonical JSON (sorted keys)
  state          x_content_state NOT NULL DEFAULT 'available',
  state_checked_at timestamptz,
  purged_at      timestamptz,
  CHECK ((raw IS NULL) = (purged_at IS NOT NULL))
);
CREATE INDEX x_posts_recheck ON x_posts (state_checked_at NULLS FIRST) WHERE purged_at IS NULL;

-- Raw is append-only: content may only be removed (compliance), never rewritten.
CREATE FUNCTION forbid_raw_rewrite() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.raw IS NOT NULL AND NEW.raw IS DISTINCT FROM OLD.raw THEN
    RAISE EXCEPTION 'raw X content is append-only (post %)', OLD.x_post_id;
  END IF;
  IF NEW.raw_sha256 <> OLD.raw_sha256 OR NEW.x_post_id <> OLD.x_post_id THEN
    RAISE EXCEPTION 'raw identity is immutable (post %)', OLD.x_post_id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER x_posts_append_only BEFORE UPDATE ON x_posts
  FOR EACH ROW EXECUTE FUNCTION forbid_raw_rewrite();

-- One search call, its whole response kept verbatim (the lossless copy).
-- x_posts holds each post again as jsonb for querying.
CREATE TABLE collections (
  id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id           bigint      NOT NULL REFERENCES stories,
  stage_run_id       bigint      REFERENCES stage_runs,
  query              text        NOT NULL,
  requested_at       timestamptz NOT NULL,
  returned           integer     NOT NULL CHECK (returned >= 0),  -- billed post reads
  response           json,                      -- exact text received; NULL once any post in it is purged
  response_sha256    text        NOT NULL CHECK (response_sha256 ~ '^[0-9a-f]{64}$'),
  response_purged_at timestamptz,
  CHECK ((response IS NULL) = (response_purged_at IS NOT NULL))
);
CREATE INDEX collections_reads ON collections (requested_at);

CREATE TABLE story_posts (
  story_id      bigint  NOT NULL REFERENCES stories,
  x_post_id     text    NOT NULL REFERENCES x_posts,
  collection_id bigint  NOT NULL REFERENCES collections,
  rank          integer NOT NULL CHECK (rank >= 1),
  engagement    real    NOT NULL,
  selection     selection_state NOT NULL DEFAULT 'pending',   -- set by the person
  selected_by   text,
  selected_at   timestamptz,
  PRIMARY KEY (story_id, x_post_id),
  CHECK ((selection = 'pending') = (selected_at IS NULL))
);

-- Every human decision, with what the system showed at that moment. This is the
-- record later automation is trained and judged on (shadow mode: compare the
-- system's choice with the person's before letting it decide).
CREATE TABLE editorial_decisions (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind          text        NOT NULL CHECK (kind IN ('open_story', 'ignore_trend', 'select_post',
                            'reject_post', 'reset_post', 'approve', 'request_changes', 'abandon')),
  story_id      bigint      REFERENCES stories,
  trigger_id    bigint      REFERENCES trend_triggers,
  x_post_id     text        REFERENCES x_posts,
  reason_tag    text,                           -- short controlled tag, e.g. official_source, duplicate
  note          text,
  shown         jsonb       NOT NULL,           -- rank, metrics, score as displayed
  decided_by    text        NOT NULL CHECK (length(trim(decided_by)) > 0),
  decided_at    timestamptz NOT NULL DEFAULT now(),
  CHECK (kind NOT IN ('select_post', 'reject_post', 'reset_post') OR (story_id IS NOT NULL AND x_post_id IS NOT NULL)),
  CHECK (kind NOT IN ('open_story', 'ignore_trend') OR trigger_id IS NOT NULL OR story_id IS NOT NULL)
);
CREATE INDEX editorial_decisions_story ON editorial_decisions (story_id, decided_at);

-- ---------------------------------------------------------------- claims and evidence
CREATE TABLE claims (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id      bigint      NOT NULL REFERENCES stories,
  text          text        NOT NULL CHECK (length(text) BETWEEN 5 AND 500),
  kind          text        NOT NULL DEFAULT 'factual' CHECK (kind IN ('attributed', 'factual')),
                                                -- attributed: "X posted that ..." (the post proves it)
                                                -- factual: "a fire broke out" (needs independent evidence)
  stage_run_id  bigint      NOT NULL REFERENCES stage_runs,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (story_id, text)
);

CREATE TABLE claim_sources (                     -- which posts made the claim
  claim_id      bigint NOT NULL REFERENCES claims,
  x_post_id     text   NOT NULL REFERENCES x_posts,
  PRIMARY KEY (claim_id, x_post_id)
);

CREATE TABLE evidence (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  url            text        NOT NULL,
  canonical_url  text        NOT NULL,
  publisher      text,
  published_at   timestamptz,                   -- event time (source)
  retrieved_at   timestamptz NOT NULL,          -- observed time (us)
  content_sha256 text        NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  excerpt        text,
  snapshot_path  text,                          -- archived page on disk
  UNIQUE (canonical_url, content_sha256)        -- same page, same content = one row
);

-- Append-only: a re-check adds a row; the newest row per claim is current.
CREATE TABLE claim_assessments (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  claim_id      bigint      NOT NULL REFERENCES claims,
  stage_run_id  bigint      NOT NULL REFERENCES stage_runs,
  verdict       verdict     NOT NULL,
  rationale     text        NOT NULL,
  assessed_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX claim_assessments_latest ON claim_assessments (claim_id, assessed_at DESC, id DESC);

CREATE TABLE assessment_evidence (
  assessment_id bigint NOT NULL REFERENCES claim_assessments,
  evidence_id   bigint NOT NULL REFERENCES evidence,
  stance        stance NOT NULL,
  quote         text,
  PRIMARY KEY (assessment_id, evidence_id)
);

-- A verdict other than not_enough_info must cite evidence (FEVER rule).
CREATE FUNCTION assessment_needs_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v verdict;
BEGIN
  SELECT verdict INTO v FROM claim_assessments WHERE id = NEW.id;
  IF v <> 'not_enough_info' AND NOT EXISTS
     (SELECT 1 FROM assessment_evidence WHERE assessment_id = NEW.id) THEN
    RAISE EXCEPTION 'assessment % is % but cites no evidence', NEW.id, v;
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER claim_assessments_cite AFTER INSERT ON claim_assessments
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION assessment_needs_evidence();

CREATE VIEW current_claim_verdicts AS
SELECT DISTINCT ON (a.claim_id) a.claim_id, a.id AS assessment_id, a.verdict, a.assessed_at
FROM claim_assessments a
ORDER BY a.claim_id, a.assessed_at DESC, a.id DESC;

-- ---------------------------------------------------------------- artifacts
CREATE TABLE artifacts (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id      bigint        NOT NULL REFERENCES stories,
  kind          artifact_kind NOT NULL,
  stage_run_id  bigint        NOT NULL REFERENCES stage_runs,
  content       jsonb,                          -- text outputs
  file_path     text,                           -- video and other large files
  file_sha256   text CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
  duration_s    numeric(6,2) CHECK (duration_s > 0),
  created_at    timestamptz   NOT NULL DEFAULT now(),
  CHECK ((content IS NOT NULL) <> (file_path IS NOT NULL)),
  CHECK ((file_path IS NULL) = (file_sha256 IS NULL))
);
CREATE INDEX artifacts_story ON artifacts (story_id, kind, created_at DESC);

CREATE TABLE artifact_claims (                   -- which claims an artifact states
  artifact_id   bigint NOT NULL REFERENCES artifacts,
  claim_id      bigint NOT NULL REFERENCES claims,
  PRIMARY KEY (artifact_id, claim_id)
);

-- Rule A: an artifact may only state claims whose current verdict is supported.
CREATE FUNCTION artifact_claim_supported() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM current_claim_verdicts
                 WHERE claim_id = NEW.claim_id AND verdict = 'supported') THEN
    RAISE EXCEPTION 'claim % is not currently supported', NEW.claim_id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER artifact_claims_supported BEFORE INSERT ON artifact_claims
  FOR EACH ROW EXECUTE FUNCTION artifact_claim_supported();

-- ---------------------------------------------------------------- review and publishing
CREATE TABLE approvals (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id         bigint      NOT NULL REFERENCES stories,
  decision         text        NOT NULL CHECK (decision IN ('approved', 'changes_requested')),
  reviewer         text        NOT NULL CHECK (length(trim(reviewer)) > 0),
  draft_sha256     text        NOT NULL CHECK (draft_sha256 ~ '^[0-9a-f]{64}$'),
  video_sha256     text        CHECK (video_sha256 ~ '^[0-9a-f]{64}$'),
  note             text,
  decided_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE approval_artifacts (                -- exactly what was reviewed
  approval_id   bigint NOT NULL REFERENCES approvals,
  artifact_id   bigint NOT NULL REFERENCES artifacts,
  PRIMARY KEY (approval_id, artifact_id)
);

CREATE TABLE publications (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id      bigint      NOT NULL REFERENCES stories,
  approval_id   bigint      NOT NULL REFERENCES approvals,
  position      integer     NOT NULL CHECK (position >= 0),   -- 0 = main post, 1.. = replies
  text          text        NOT NULL,
  evidence_id   bigint      REFERENCES evidence,
  status        publication_status NOT NULL DEFAULT 'pending',
  x_post_id     text        UNIQUE CHECK (x_post_id ~ '^[0-9]+$'),
  url           text,
  clicked_at    timestamptz,
  confirmed_at  timestamptz,
  UNIQUE (approval_id, position),
  CHECK ((position = 0) = (evidence_id IS NULL)),
  CHECK (status <> 'done' OR (x_post_id IS NOT NULL AND confirmed_at IS NOT NULL)),
  CHECK (status NOT IN ('clicked', 'done') OR clicked_at IS NOT NULL)
);

-- Publishing requires an approval whose decision is approved.
CREATE FUNCTION publication_needs_approval() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM approvals WHERE id = NEW.approval_id
                 AND decision = 'approved' AND story_id = NEW.story_id) THEN
    RAISE EXCEPTION 'approval % does not approve story %', NEW.approval_id, NEW.story_id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER publications_approved BEFORE INSERT ON publications
  FOR EACH ROW EXECUTE FUNCTION publication_needs_approval();

-- ---------------------------------------------------------------- state machine
CREATE TABLE story_transitions (
  from_status   story_status NOT NULL,
  to_status     story_status NOT NULL,
  actor_role    text         NOT NULL,
  PRIMARY KEY (from_status, to_status)
);
INSERT INTO story_transitions VALUES
  ('collecting', 'collected', 'collector'),
  ('collected', 'awaiting_selection', 'orchestrator'),
  ('awaiting_selection', 'verifying', 'reviewer'),     -- only after at least one post is selected
  ('verifying', 'verified', 'verifier'),
  ('verifying', 'rejected', 'verifier'),
  ('verified', 'writing', 'orchestrator'),
  ('writing', 'written', 'writer'),
  ('written', 'rendering', 'orchestrator'),
  ('rendering', 'rendered', 'renderer'),
  ('written', 'in_review', 'orchestrator'),      -- text-only path
  ('rendered', 'in_review', 'orchestrator'),
  ('in_review', 'approved', 'reviewer'),
  ('in_review', 'changes_requested', 'reviewer'),
  ('changes_requested', 'writing', 'orchestrator'),
  ('approved', 'publishing', 'orchestrator'),
  ('publishing', 'published', 'publisher'),
  ('collecting', 'failed', 'orchestrator'), ('verifying', 'failed', 'orchestrator'),
  ('writing', 'failed', 'orchestrator'),    ('rendering', 'failed', 'orchestrator'),
  ('publishing', 'failed', 'orchestrator'),
  ('failed', 'collecting', 'reviewer'),     ('failed', 'verifying', 'reviewer'),
  ('failed', 'writing', 'reviewer'),        ('failed', 'rendering', 'reviewer'),
  ('failed', 'publishing', 'reviewer'),
  ('collected', 'abandoned', 'reviewer'),   ('awaiting_selection', 'abandoned', 'reviewer'),   ('verified', 'abandoned', 'reviewer'),
  ('written', 'abandoned', 'reviewer'),     ('rendered', 'abandoned', 'reviewer'),
  ('in_review', 'abandoned', 'reviewer'),   ('changes_requested', 'abandoned', 'reviewer'),
  ('failed', 'abandoned', 'reviewer');

-- The only way to change stories.status: checks the transition table and the
-- caller's role, and writes story_events in the same transaction. No role has
-- UPDATE on stories, so a direct UPDATE is refused by permissions.
CREATE FUNCTION set_story_status(p_story bigint, p_to story_status, p_actor text, p_note text DEFAULT NULL)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = news, pg_temp AS $$
DECLARE cur story_status; needed text;
BEGIN
  SELECT status INTO cur FROM stories WHERE id = p_story FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'story % not found', p_story; END IF;
  SELECT actor_role INTO needed FROM story_transitions WHERE from_status = cur AND to_status = p_to;
  IF needed IS NULL THEN
    RAISE EXCEPTION 'illegal transition % -> % for story %', cur, p_to, p_story;
  END IF;
  IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = session_user)
     AND NOT pg_has_role(session_user, 'news_' || needed, 'MEMBER') THEN
    RAISE EXCEPTION 'role % may not move story % from % to %', session_user, p_story, cur, p_to;
  END IF;
  IF p_to = 'verifying' AND NOT EXISTS
     (SELECT 1 FROM story_posts WHERE story_id = p_story AND selection = 'selected') THEN
    RAISE EXCEPTION 'story % has no selected posts to verify', p_story;
  END IF;
  UPDATE stories SET status = p_to, updated_at = now(),
         closed_at = CASE WHEN p_to IN ('published', 'rejected', 'abandoned') THEN now() END
   WHERE id = p_story;
  INSERT INTO story_events (story_id, from_status, to_status, actor, note)
  VALUES (p_story, cur, p_to, p_actor, p_note);
END $$;
REVOKE ALL ON FUNCTION set_story_status(bigint, story_status, text, text) FROM PUBLIC;

-- ---------------------------------------------------------------- roles (least privilege)
-- Each worker connects as its own role and can write only its own layer.
DO $$ BEGIN
  CREATE ROLE news_collector NOLOGIN; CREATE ROLE news_verifier NOLOGIN;
  CREATE ROLE news_writer NOLOGIN;    CREATE ROLE news_renderer NOLOGIN;
  CREATE ROLE news_publisher NOLOGIN; CREATE ROLE news_orchestrator NOLOGIN;
  CREATE ROLE news_reviewer NOLOGIN;  CREATE ROLE news_readonly NOLOGIN;
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

GRANT USAGE ON SCHEMA news TO news_collector, news_verifier, news_writer, news_renderer,
  news_publisher, news_orchestrator, news_reviewer, news_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA news TO news_collector, news_verifier, news_writer,
  news_renderer, news_publisher, news_orchestrator, news_reviewer, news_readonly;
GRANT EXECUTE ON FUNCTION set_story_status(bigint, story_status, text, text) TO news_collector,
  news_verifier, news_writer, news_renderer, news_publisher, news_orchestrator, news_reviewer;
GRANT INSERT ON trend_snapshots, trend_rows, trend_triggers, stories, x_users, x_posts,
  collections, story_posts TO news_collector;
GRANT UPDATE (state, state_checked_at, purged_at, raw, last_seen_at) ON x_posts TO news_collector;
GRANT UPDATE (response, response_purged_at) ON collections TO news_collector;
GRANT UPDATE (updated_at) ON stories TO news_collector;   -- join-or-open (Q03); status stays function-only
GRANT INSERT ON claims, claim_sources, evidence, claim_assessments, assessment_evidence TO news_verifier;
GRANT INSERT ON artifacts, artifact_claims TO news_writer, news_renderer;
GRANT INSERT ON approvals, approval_artifacts, editorial_decisions TO news_reviewer;
GRANT INSERT ON stories TO news_reviewer;                         -- open a story from the trends page
GRANT INSERT ON stage_runs TO news_reviewer;                      -- ask for a Trends refresh or a retry
GRANT UPDATE (updated_at) ON stories TO news_reviewer;            -- join-or-open (Q03)
GRANT UPDATE (selection, selected_by, selected_at) ON story_posts TO news_reviewer;
GRANT INSERT ON publications TO news_publisher;
GRANT UPDATE (status, x_post_id, url, clicked_at, confirmed_at) ON publications TO news_publisher, news_reviewer;
GRANT INSERT, UPDATE ON stage_runs TO news_orchestrator, news_collector, news_verifier,
  news_writer, news_renderer, news_publisher;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA news TO news_collector, news_verifier, news_writer,
  news_renderer, news_publisher, news_orchestrator, news_reviewer;
