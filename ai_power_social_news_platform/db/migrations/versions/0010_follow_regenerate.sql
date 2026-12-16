-- Following a Regenerate the person clicks in Dreamina after seeing the video in final review.
-- The studio watches the Dreamina sessions the video's parts were made in; a new generation there moves
-- the story back to `rendering` (by the renderer), and that render job follows it. While it waits the
-- person may go back to final review with the video as it was ("Use the previous video").
SET search_path = news, public;

INSERT INTO story_transitions (from_status, to_status, actor_role) VALUES
  ('in_review', 'rendering', 'renderer'),          -- a Regenerate in Dreamina: follow it
  ('rendering', 'in_review', 'reviewer')           -- use the previous video
ON CONFLICT DO NOTHING;

ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
  'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve', 'request_changes',
  'abandon', 'skip_verification', 'continue_writing', 'retry_verification', 'start_creation', 'back_to_script',
  'select_asset', 'unselect_asset', 'capture_page', 'render_again', 'keep_previous_video'));
