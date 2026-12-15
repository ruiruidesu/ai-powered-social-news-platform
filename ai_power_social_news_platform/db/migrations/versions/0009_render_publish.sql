-- The video step and publishing run on their own.
-- `rendering`: the studio fills Dreamina's form in the person's Edge and waits; the person clicks
-- Generate there; the finished video is saved as a `video` artifact (rendering -> rendered), and the
-- orchestrator moves it to `in_review`. The person approves it (approved), the orchestrator moves it
-- to `publishing`, and the studio posts it with Post Creator (published).
SET search_path = news, public;

-- What a running job is doing right now (e.g. "ready: click Generate", "generating 37%").
ALTER TABLE stage_runs ADD COLUMN progress jsonb;

INSERT INTO story_transitions (from_status, to_status, actor_role) VALUES
  ('in_review', 'rendering', 'reviewer')           -- make the video again
ON CONFLICT DO NOTHING;

ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
  'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve', 'request_changes',
  'abandon', 'skip_verification', 'continue_writing', 'retry_verification', 'start_creation', 'back_to_script',
  'select_asset', 'unselect_asset', 'capture_page', 'render_again'));
