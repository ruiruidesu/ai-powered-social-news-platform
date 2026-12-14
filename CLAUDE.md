# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

**AI Power Social News Platform**: turns X (Twitter) trends into reviewed, human-approved news posts. A course demo, built Windows-first (PowerShell, Python 3.14 in `.venv/`, Edge for browser automation). `README.md` (Chinese) is the detailed user guide; the package is `ai_power_social_news_platform` (older name `ai_powered_...` is gone; "Storytelling Agent" in old docs = Text Summarizer).

## Commands

All from the repo root with the existing venv (do not recreate it):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests                      # all tests
.\.venv\Scripts\python.exe -m unittest tests.test_news_collector              # one module
.\.venv\Scripts\python.exe -m unittest tests.test_orchestrator.OrchestratorTests.test_legacy_pipeline_is_same_control_class  # one test
```

- Tests use `unittest` (no pytest config, no linter). PostgreSQL tests (`*_pg.py`, via `tests/pg_fixtures.py`) are **skipped** unless `NEWSDESK_TEST_ENV` and `NEWSDESK_TEST_ADMIN_URL` are set; they truncate the target DB, so point them only at `newsdesk_test`, never `newsdesk`. Create it with `python -m ai_power_social_news_platform.db.setup --database newsdesk_test --env-file state\test.env`.
- Post Creator tests drive a local fake X site (`tests/fake_x_site.py`) and skip if Playwright is not installed.
- Text Summarizer CLI: `python main.py --input data/posts_eva_yi_xie.json --topic "..." --as-of 2026-11-23 --asset-root . --check-input` validates input without an API key or network; drop `--check-input` and add `--env-file .env` to call Gemini (`GEMINI_API_KEY`/`GEMINI_MODEL`; costs money; writes `outputs/<run>/result.json|md`, refuses an existing `--output-dir`).
- Social News Desk (five processes): `python -m ai_power_social_news_platform.workers orchestrator`, `... .workers collector` (spends X API money; `--once` for one pass), `... .workers writer` (verify + write jobs via Gemini; spends Gemini money), `python -m ai_power_social_news_platform.api` (FastAPI on 127.0.0.1:8000), and `cd frontend; npm run dev` (port 3000; `npm run typecheck` is the only frontend check).
- One-time DB setup: `python -m ai_power_social_news_platform.db.setup` (interactive; creates DB `newsdesk`, runs Alembic migrations, creates per-service logins, writes their URLs into `.env`).
- Standalone tools: `python -m ai_power_social_news_platform.trend_monitor --env-file .env [--collect | --keyword "..." | --trends-file saved.json]` (SQLite in `state/`); `python -m ai_power_social_news_platform.post_creator --draft draft.json [--dry-run]` (needs the Edge window opened by `open_x_browser.bat`).

## Architecture

Two generations of orchestration coexist; know which one you are touching.

**1. Contract-first agent skeleton (in-process).** Five agents share only the types in `contracts.py` (dataclasses + `TypedDict`, no framework, no base classes):
News Collector → (Evidence Provider ∥ Text Summarizer) → Video Summarizer → human approval → Post Creator.
`orchestrator.Orchestrator` composes agent instances by constructor injection (`pipeline.Pipeline` is just an alias). Agents never import the orchestrator. Status: News Collector (`news_collector/`: spike detection, X client) and Post Creator (`post_creator/`) are implemented; Evidence Provider and Video Summarizer raise `NotImplementedError`; Text Summarizer's adapter (`text_summarizer/adapter.py`) wraps the original voiceover agent and deliberately returns `None` for `news_brief`/`social_post_text` rather than faking them. Unimplemented steps must fail loudly, never produce placeholder "success". Exceptions propagate unchanged.

**2. Social News Desk (PostgreSQL-backed, current direction).** `frontend/` (Next.js 16, proxies `/api` to `NEWSDESK_API_URL`, default 127.0.0.1:8000) ↔ `api/app.py` (FastAPI) ↔ PostgreSQL ↔ `workers/` (orchestrator + collector loops).
- The DB is the source of truth and enforces rules: schema `news`, `stories.status` changes only through the `set_story_status()` SQL function checked against a `story_transitions` table; `stage_runs` is the job queue with leases (`trends`, `collect`, `verify`, `write`, `render`, `publish`, `compliance`).
- Each process connects with its own login/group role (`news_reviewer`, `news_orchestrator`, `news_collector`), so permission errors are by design: a write a layer shouldn't make is refused by the DB, not by Python.
- All SQL lives in `db/queries.sql` as named blocks (`-- name: Q29_enqueue`); Python calls them by name via `db/database.py` (`s.one/all("Qxx_...")`). Add queries there, not inline. Schema changes go in a new Alembic revision under `db/migrations/versions/` (raw SQL files executed through the psycopg cursor); `docs/design/` holds the schema design and `validate_schema.py`.
- The orchestrator worker only advances states and queues jobs; the collector does the X work and commits each job's output in the same transaction as its success. The writer worker (login `newsdesk_writer` = `news_verifier` + `news_writer`) runs `verify` (`evidence_provider/gemini_verifier.py`: Gemini + Google Search grounding, cited pages fetched and hashed, `evidence.source_check` says how) and `write` (Text Summarizer, artifacts `voiceover_script`/`social_post`/`edit_script`). `verified` continues to `writing` automatically only if nothing is refuted and at most half the claims are not_enough_info; otherwise the person decides. The person may skip verification (`awaiting_selection`/`verifying`/`failed` → `writing`); `story_transitions` allows several roles per move (PK includes `actor_role`). Q28/Q30 only count runs since the story last entered its status, so retries re-queue. Before writing, the writer runs `asset_collector/` (best effort, ~5 min budget): post media downloaded (video variants from X's embed when the API response lacks them), post screenshots via X's embed, cited-page screenshots with the quote highlighted, generated quote cards; files in `state/assets/`, rows in `assets` (`source_key` unique per story; failed rows are retried). Sites showing a bot check are recorded as failed, never evaded. Assets reach the model as `visual_assets` `A<id>`. `in_review` → `changes_requested` (with a note the writer gets) → `writing` is a rewrite. Raw X responses are stored verbatim. Every human decision in `db/reviewer.py` also writes an `editorial_decisions` row.

**Text Summarizer** (`text_summarizer/`, see its README): Google Gemini via `google-genai` (`llm_client.py` is the only SDK module): `generate_content` with `response_json_schema` from the Pydantic schema (`schemas.py`), re-validated locally, prompts in `prompts/*.md` loaded in full, Markdown rendered deterministically from the JSON. Input is either a standard `NewsInput` or a raw X `data/includes/meta` collection; nothing else is guessed. Raw post text is never translated or rewritten. One call returns the voiceover plus an X post (≤280 chars, no URLs) and a shot-by-shot edit script whose spans must cover the voiceover in order; shot times are estimated in Python (3 words/s), not by the model.

**Post Creator** publishes via Playwright on the logged-in X web UI (no X write API). It is idempotent via `state/publish_log/` (`pending` → `clicked` → `done`); a `clicked` post is never auto-retried, the user resolves it with `--resolve-posted <url>` / `--resolve-not-posted`. All X DOM selectors live in `SELECTORS` in `post_creator/x_browser.py`. Publishing requires an explicit `HumanApproval` matching the draft; never construct approvals automatically.

## Conventions and gotchas

- `.env` is read only when passed explicitly (`--env-file`), by a minimal parser in `config.py` that rejects any key not in `ALLOWED_KEYS`; add new settings there. Environment variables override the file (even empty ones). Never print secrets.
- `state/` (SQLite, publish log, browser profile), `outputs/`, and `.env` are git-ignored runtime data.
- `frontend/AGENTS.md`: this Next.js version differs from training data; read `frontend/node_modules/next/dist/docs/` before writing frontend code.
- Keep changes minimal and dependency-free unless asked: the project avoids agent frameworks (LangChain, etc.) and pins direct deps in `requirements.txt`.
