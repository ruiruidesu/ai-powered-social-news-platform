-- How long each external call took and whether it ended in a timeout, for a story's run history.
-- NULL on calls recorded before this migration: unknown, not "no".
SET search_path = news, public;

ALTER TABLE tool_calls ADD COLUMN duration_ms integer CHECK (duration_ms >= 0);
ALTER TABLE tool_calls ADD COLUMN timed_out boolean;
CREATE INDEX tool_calls_run ON tool_calls (run_id);
