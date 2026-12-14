-- Settings the person changes from the frontend. One row only.
-- trends_interval_minutes NULL means "use TRENDS_INTERVAL_MINUTES from .env (default 30)".
SET search_path = news, public;

CREATE TABLE desk_settings (
  id                      boolean     PRIMARY KEY DEFAULT true CHECK (id),
  trends_interval_minutes integer     CHECK (trends_interval_minutes IN (15, 30, 60)),
  updated_by              text,
  updated_at              timestamptz
);
INSERT INTO desk_settings DEFAULT VALUES;

GRANT SELECT ON desk_settings TO news_collector, news_verifier, news_writer, news_renderer,
  news_publisher, news_orchestrator, news_reviewer, news_readonly;
GRANT UPDATE (trends_interval_minutes, updated_by, updated_at) ON desk_settings TO news_reviewer;
