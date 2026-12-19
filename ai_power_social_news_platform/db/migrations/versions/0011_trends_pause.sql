-- Pause the automatic Trends pull from the frontend (no X API calls for Trends while paused).
-- The orchestrator queues no scheduled pull while trends_paused is true; "Refresh now" still works,
-- because the person asked for that one pull. Choosing an interval resumes (Q46).
SET search_path = news, public;

ALTER TABLE desk_settings ADD COLUMN trends_paused boolean NOT NULL DEFAULT false;
GRANT UPDATE (trends_paused) ON desk_settings TO news_reviewer;
