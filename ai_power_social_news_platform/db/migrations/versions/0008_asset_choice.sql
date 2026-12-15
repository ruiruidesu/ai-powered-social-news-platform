-- The editor chooses the assets for the video, and only real source material is kept.
-- 1. assets.selected: the editor's pick (off by default; a video runs 30 s to 1 min).
--    The writer uses only the selected assets.
-- 2. assets.review: what the AI saw in a selected video (segments with times), so the
--    edit script can say which seconds of it to use. Stored with the file's hash.
-- 3. Quote cards (images the system drew from a quote) are dropped: assets come from
--    real sources only.
-- 4. The editor may fill a failed asset (a page that showed the robot a bot check) with
--    their own capture or upload: the row becomes ok in place.
SET search_path = news, public;

ALTER TABLE assets
  ADD COLUMN selected    boolean     NOT NULL DEFAULT false,
  ADD COLUMN selected_by text,
  ADD COLUMN selected_at timestamptz,
  ADD COLUMN review      jsonb;

GRANT UPDATE (selected, selected_by, selected_at) ON assets TO news_reviewer;
GRANT UPDATE (status, error, path, mime, bytes, sha256, width, height, duration_ms, description, created_by,
              created_at) ON assets TO news_reviewer;   -- fill a failed asset with the editor's capture
GRANT UPDATE (review) ON assets TO news_writer;

DELETE FROM assets WHERE kind = 'quote_card';
ALTER TABLE assets DROP CONSTRAINT assets_kind_check;
ALTER TABLE assets ADD CONSTRAINT assets_kind_check CHECK (kind IN (
  'x_photo', 'x_video', 'x_gif', 'x_post_card', 'page_shot', 'page_quote', 'upload'));

ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
  'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve', 'request_changes',
  'abandon', 'skip_verification', 'continue_writing', 'retry_verification', 'start_creation', 'back_to_script',
  'select_asset', 'unselect_asset', 'capture_page'));
