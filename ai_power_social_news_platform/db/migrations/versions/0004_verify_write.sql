-- Verify and write in the Desk: Gemini web verification, the Text Summarizer as
-- the writer, and the person's ways around or past verification.
SET search_path = news, public;

-- The writer also produces a shot-by-shot video edit script.
ALTER TYPE artifact_kind ADD VALUE IF NOT EXISTS 'edit_script';

-- How an evidence row was checked. fetched: we downloaded the page and content_sha256
-- is its bytes. x_post: the post as the collector stored it (its raw_sha256).
-- search_result: the site refused our download but Google Search returned it for
-- this check; content_sha256 then identifies that search result, not page content.
ALTER TABLE evidence ADD COLUMN source_check text NOT NULL DEFAULT 'fetched'
  CHECK (source_check IN ('fetched', 'x_post', 'search_result'));

-- The same move may be made by more than one role: a worker automatically, or
-- the person by hand (for example verified -> writing).
ALTER TABLE story_transitions DROP CONSTRAINT story_transitions_pkey;
ALTER TABLE story_transitions ADD PRIMARY KEY (from_status, to_status, actor_role);
INSERT INTO story_transitions VALUES
  ('awaiting_selection', 'writing', 'reviewer'),   -- skip verification
  ('verifying', 'writing', 'reviewer'),            -- skip it while it runs or keeps failing
  ('verified', 'writing', 'reviewer');             -- continue after reading the verdicts

CREATE OR REPLACE FUNCTION set_story_status(p_story bigint, p_to story_status, p_actor text, p_note text DEFAULT NULL)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = news, pg_temp AS $$
DECLARE cur story_status;
BEGIN
  SELECT status INTO cur FROM stories WHERE id = p_story FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION 'story % not found', p_story; END IF;
  IF NOT EXISTS (SELECT 1 FROM story_transitions WHERE from_status = cur AND to_status = p_to) THEN
    RAISE EXCEPTION 'illegal transition % -> % for story %', cur, p_to, p_story;
  END IF;
  IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = session_user)
     AND NOT EXISTS (SELECT 1 FROM story_transitions
                      WHERE from_status = cur AND to_status = p_to
                        AND pg_has_role(session_user, 'news_' || actor_role, 'MEMBER')) THEN
    RAISE EXCEPTION 'role % may not move story % from % to %', session_user, p_story, cur, p_to;
  END IF;
  IF p_to IN ('verifying', 'writing') AND NOT EXISTS
     (SELECT 1 FROM story_posts WHERE story_id = p_story AND selection = 'selected') THEN
    RAISE EXCEPTION 'story % has no selected posts to %', p_story, CASE p_to WHEN 'verifying' THEN 'verify' ELSE 'write from' END;
  END IF;
  UPDATE stories SET status = p_to, updated_at = now(),
         closed_at = CASE WHEN p_to IN ('published', 'rejected', 'abandoned') THEN now() END
   WHERE id = p_story;
  INSERT INTO story_events (story_id, from_status, to_status, actor, note)
  VALUES (p_story, cur, p_to, p_actor, p_note);
END $$;

-- The person's decisions about verification are recorded like every other one.
ALTER TABLE editorial_decisions DROP CONSTRAINT editorial_decisions_kind_check;
ALTER TABLE editorial_decisions ADD CONSTRAINT editorial_decisions_kind_check CHECK (kind IN (
  'open_story', 'ignore_trend', 'select_post', 'reject_post', 'reset_post', 'approve', 'request_changes',
  'abandon', 'skip_verification', 'continue_writing', 'retry_verification'));
