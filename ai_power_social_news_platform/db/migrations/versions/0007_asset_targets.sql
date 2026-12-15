-- Assets are collected as soon as the person confirms the picked posts (an `assets`
-- job next to verification), again when verification finishes, and on request.
-- Besides the posts and the pages verification cited, two more sources of pages:
-- links inside the picked posts, and the asset list the verifier writes while it
-- searches (official pages, product pages, videos the story would show).
SET search_path = news, public;

ALTER TYPE stage_name ADD VALUE IF NOT EXISTS 'assets';

-- A story runs a stage again (rewrite, retried verification, another assets pass):
-- one live run per story and stage is the rule (stage_runs_one_live), not one run ever.
-- With this key, every second run of a stage at attempt 1 was silently not queued.
ALTER TABLE stage_runs DROP CONSTRAINT stage_runs_story_id_stage_attempt_key;

-- 0005's path check had an unbalanced parenthesis, so every insert with a path failed.
ALTER TABLE assets DROP CONSTRAINT assets_path_check;
ALTER TABLE assets ADD CONSTRAINT assets_path_check CHECK (path !~ '(^/|\.\.|\\)');

-- Pages worth a screenshot that no evidence row names.
CREATE TABLE asset_targets (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id    bigint      NOT NULL REFERENCES stories,
  url         text        NOT NULL CHECK (url ~ '^https?://'),
  origin      text        NOT NULL CHECK (origin IN ('post_link', 'asset_plan')),
  kind        text        NOT NULL CHECK (kind IN ('page', 'video', 'image', 'document')),
  what        text        NOT NULL CHECK (length(trim(what)) > 0),   -- what it is
  why         text,                                                  -- what the video would use it for
  publisher   text,
  x_post_id   text        REFERENCES x_posts,                        -- post_link: the post it was in
  run_id      bigint      REFERENCES stage_runs,                     -- asset_plan: the verify run
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (story_id, url),
  CHECK ((origin = 'post_link') = (x_post_id IS NOT NULL))
);
GRANT SELECT ON asset_targets TO news_collector, news_verifier, news_writer, news_renderer, news_publisher,
  news_orchestrator, news_reviewer, news_readonly;
GRANT INSERT ON asset_targets TO news_verifier, news_writer;
GRANT USAGE ON SEQUENCE asset_targets_id_seq TO news_verifier, news_writer;

ALTER TABLE assets ADD COLUMN target_id bigint REFERENCES asset_targets;
