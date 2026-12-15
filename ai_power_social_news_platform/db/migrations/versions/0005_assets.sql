-- Assets: the material a video editor can use for a story. Media downloaded from
-- the picked posts, screenshots of the posts and of the web pages verification
-- cited (with the quoted line highlighted), quote cards generated from those
-- quotes, and files the person uploads. Files live on disk under state/assets/;
-- this table says what each one is, where it came from and its hash.
SET search_path = news, public;

CREATE TABLE assets (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  story_id     bigint      NOT NULL REFERENCES stories,
  kind         text        NOT NULL CHECK (kind IN ('x_photo', 'x_video', 'x_gif', 'x_post_card',
                                                    'page_shot', 'page_quote', 'quote_card', 'upload')),
  source_key   text        NOT NULL,   -- what it was made from, e.g. x_media:13_2131..., page:12
  status       text        NOT NULL CHECK (status IN ('ok', 'failed')),
  error        text,                   -- why it could not be made (failed only)
  x_post_id    text        REFERENCES x_posts,
  evidence_id  bigint      REFERENCES evidence,
  source_url   text,                   -- the page, post or file it came from
  attribution  text        NOT NULL,   -- who made the original
  description  text        NOT NULL,   -- what it shows, for the person and the writer model
  quote        text,                   -- the highlighted / quoted line (page_quote, quote_card)
  path         text        CHECK (path !~ '(^/|\.\.|\\)'),   -- relative to state/assets/
  mime         text,
  bytes        bigint      CHECK (bytes > 0),
  sha256       text        CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  width        integer,
  height       integer,
  duration_ms  integer,
  created_by   text        NOT NULL CHECK (length(trim(created_by)) > 0),
  created_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (story_id, source_key),
  CHECK ((status = 'ok') = (path IS NOT NULL AND mime IS NOT NULL AND bytes IS NOT NULL AND sha256 IS NOT NULL)),
  CHECK ((status = 'failed') = (error IS NOT NULL))
);
CREATE INDEX assets_story ON assets (story_id, id);

GRANT SELECT ON assets TO news_collector, news_verifier, news_writer, news_renderer, news_publisher,
  news_orchestrator, news_reviewer, news_readonly;
GRANT INSERT ON assets TO news_writer, news_reviewer;
GRANT UPDATE (status, error, path, mime, bytes, sha256, width, height, duration_ms, description, quote,
              source_url, attribution, created_at) ON assets TO news_writer;   -- retry a failed one
GRANT USAGE ON SEQUENCE assets_id_seq TO news_writer, news_reviewer;
