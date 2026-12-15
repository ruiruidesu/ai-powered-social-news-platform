-- The editor confirms the script before creation starts. Drafts wait at `written`
-- ("script ready") instead of going straight to review; the editor either starts
-- creation (written -> rendering, the video step) or sends them back for a rewrite.
-- `in_review` is now the final review, of the finished video, before publishing.
SET search_path = news, public;

INSERT INTO story_transitions (from_status, to_status, actor_role) VALUES
  ('written', 'rendering', 'reviewer'),            -- "confirm the script, start creation"
  ('written', 'changes_requested', 'reviewer'),    -- rewrite before creation
  ('rendering', 'written', 'reviewer'),            -- back to the script
  ('rendering', 'abandoned', 'reviewer')
ON CONFLICT DO NOTHING;

ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
  'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve', 'request_changes',
  'abandon', 'skip_verification', 'continue_writing', 'retry_verification', 'start_creation', 'back_to_script'));

-- Text-only drafts that went straight to review under the old flow return to the script gate.
WITH moved AS (
  UPDATE stories s SET status = 'written', updated_at = now()
   WHERE s.status = 'in_review'
     AND NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.story_id = s.id AND a.kind = 'video')
  RETURNING s.id)
INSERT INTO story_events (story_id, from_status, to_status, actor, note)
SELECT id, 'in_review', 'written', 'migration', 'script review step added: confirm the script to start creation'
  FROM moved;
