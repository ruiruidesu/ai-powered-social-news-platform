-- Collect v2: time-windowed recency sample + referenced posts, velocity score,
-- noise flags, and person-approved protagonist searches ('expand' jobs).
SET search_path = news, public;

-- A job asked for by the person (search one protagonist's posts). Its own stage,
-- so a dead expand never fails the story the way a dead collect does.
ALTER TYPE stage_name ADD VALUE IF NOT EXISTS 'expand';
ALTER TABLE stage_runs ADD COLUMN params jsonb;   -- e.g. {"from": "OpenAI"}

-- How each candidate was found and scored. source: search | referenced | protagonist.
-- score: engagement per hour with decay, at collection time. flags: bot, promo.
ALTER TABLE story_posts
  ADD COLUMN source text NOT NULL DEFAULT 'search' CHECK (source IN ('search', 'referenced', 'protagonist')),
  ADD COLUMN score  real,
  ADD COLUMN flags  text[] NOT NULL DEFAULT '{}';

-- Billed reads of a collection: posts in data plus referenced posts in includes.
ALTER TABLE collections ADD COLUMN referenced integer NOT NULL DEFAULT 0 CHECK (referenced >= 0);

-- The collector re-ranks a story after an expand adds posts.
GRANT UPDATE (rank, score) ON story_posts TO news_collector;
