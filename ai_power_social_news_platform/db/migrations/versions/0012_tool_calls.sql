-- One row per call a job makes to something outside the desk (Gemini, the X API, a web page, Dreamina,
-- the X website): whether it worked, and the tokens a model call used. Written by telemetry.py for the
-- Monitoring page. Tokens are NULL when the tool reports none, never 0.
SET search_path = news, public;

CREATE TABLE tool_calls (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  run_id           bigint      NOT NULL REFERENCES stage_runs,
  tool             text        NOT NULL,
  operation        text        NOT NULL,
  error            text,                        -- NULL: it worked
  model            text,
  input_tokens     integer CHECK (input_tokens >= 0),      -- the prompt, plus search results fed back to the model
  output_tokens    integer CHECK (output_tokens >= 0),
  thinking_tokens  integer CHECK (thinking_tokens >= 0),   -- billed as output
  at               timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX tool_calls_at ON tool_calls (at);

GRANT SELECT ON tool_calls TO news_collector, news_verifier, news_writer, news_renderer, news_publisher,
  news_orchestrator, news_reviewer, news_readonly;
GRANT INSERT ON tool_calls TO news_collector, news_verifier, news_writer, news_renderer, news_publisher;
GRANT USAGE ON SEQUENCE tool_calls_id_seq TO news_collector, news_verifier, news_writer, news_renderer, news_publisher;
