# AI-Powered Social News Platform (Social News Desk)

Social News Desk turns a trending topic on X (Twitter) into a fact-checked short news video and posts it to X with its sources. AI agents collect posts, check the claims on the web, write the script and prepare the video. A human editor makes every decision that matters, and nothing is published without the editor's explicit approval.

This is a proof-of-concept built for the INFO 5100 final project. It runs on one Windows computer and is operated from a web page at `http://localhost:3000`.

---

## Contents

1. [What it does](#1-what-it-does)
2. [How a story moves through the system](#2-how-a-story-moves-through-the-system)
3. [Architecture](#3-architecture)
4. [Technology stack](#4-technology-stack)
5. [Repository layout](#5-repository-layout)
6. [Requirements](#6-requirements)
7. [Installation](#7-installation)
8. [Configuration reference](#8-configuration-reference)
9. [Running the system](#9-running-the-system)
10. [Using the web interface](#10-using-the-web-interface)
11. [Costs and safety rules](#11-costs-and-safety-rules)
12. [Stand-alone command-line tools](#12-stand-alone-command-line-tools)
13. [Testing](#13-testing)
14. [Troubleshooting](#14-troubleshooting)
15. [Known limitations](#15-known-limitations)
16. [Further documentation](#16-further-documentation)

---

## 1. What it does

Most people now get news from social media, and viral posts spread before anyone checks them. Social News Desk is an editor's desk for that problem:

| Input | What the system does with it | Output |
|---|---|---|
| X Trends (pulled on a schedule) | Detects topics that keep rising, not one-off noise | A list of spiking topics |
| X posts about a topic | Collects posts, scores accounts, lets the editor pick trustworthy ones | Picked source posts |
| The open web | Gemini with Google Search checks every claim; cited pages are saved and hashed | A claim-by-claim verdict with quotes and links |
| Real media from posts and pages | Downloads post videos and images, screenshots posts and cited pages | A library of real assets |
| The editor's choices | Writes a voiceover, an X post and a shot-by-shot edit script that uses only picked assets | Drafts for review |
| The confirmed script | Fills the Dreamina AI video form in the editor's browser; the editor clicks Generate | A 9:16 video |
| The editor's final approval | Posts the video to X, then replies with the sources | A published X post |

Design principles:

- **Human in the loop.** The system stops and waits wherever a person must decide: which posts to trust, which assets to use, whether the script is right, and whether to publish.
- **Real sources only.** No images or quote cards are generated. Every asset comes from a real post or page, and its source and file hash are recorded.
- **Traceable.** Every human decision, job run, X API response and cited page is stored in the database.
- **Never bypass protections.** If a website shows a bot check or a login wall, the system records it and asks the editor to capture the page in their own browser.

## 2. How a story moves through the system

```mermaid
flowchart LR
    T[X Trends] -->|spike detected| C[Collect posts]
    C --> P{{Editor picks posts}}
    P --> V[Verify claims<br/>Gemini + Google Search]
    P --> A[Collect assets]
    V --> S{{Editor picks assets}}
    A --> S
    S --> W[Write voiceover,<br/>X post, edit script]
    W --> R{{Editor confirms script}}
    R --> D[Fill Dreamina form<br/>editor clicks Generate]
    D --> F{{Final review of video}}
    F -->|approve| X[Post to X<br/>+ source replies]
    F -->|request changes| W
```

Hexagons are human decisions. Each story has a status that changes only through the database function `set_story_status()`, checked against a table of allowed moves:

| Status shown on the page | Meaning | Who moves it on |
|---|---|---|
| Collecting posts | The collector is searching X for posts | Collector |
| Waiting for your picks | Posts are ready; pick the ones to use | Editor |
| Verifying | Gemini is checking the claims | Writer |
| Verified: pick assets, then write | Verdicts are ready; pick assets for the video | Editor |
| Writing | Drafts are being written | Writer |
| Script ready: confirm it | Voiceover, X post and edit script are ready | Editor |
| Making video | The Dreamina form is filled; waiting for Generate and the result | Studio + Editor |
| Final review | Watch the finished video, then approve or request changes | Editor |
| Publishing → Published | Posting to X and replying with sources | Studio |

A story can also be **Abandoned** by the editor or end as **Failed**, with the reason shown on the page.

## 3. Architecture

```
 Browser ──► Next.js frontend (localhost:3000) ──/api──► FastAPI (127.0.0.1:8000)
                                                              │
                                                              ▼
                                                        PostgreSQL (schema "news")
                                                       ▲      ▲       ▲        ▲
                                                       │      │       │        │
                                             orchestrator collector writer   studio
                                                (Python worker processes)
                                                                  │        │
                                               Gemini API ◄───────┘        └──► Microsoft Edge
                                               X API ◄── collector              (Dreamina, X)
```

- **The database is the source of truth.** Agents never call each other. Work is handed over through a job queue (`stage_runs` table, with leases and retries), so a failing step cannot break another one.
- **Each process has its own database login with only the rights it needs.** Logins belong to group roles (`news_reviewer`, `news_orchestrator`, `news_collector`, `news_verifier`, `news_writer`, `news_renderer`, `news_publisher`), and a write a layer should not make is refused by PostgreSQL itself, not by Python code.
- **All SQL lives in one file** (`db/queries.sql`) as named queries, and schema changes are versioned Alembic migrations.

### Processes

| Process | Command | Role | Spends money |
|---|---|---|---|
| API | `python -m ai_power_social_news_platform.api` | HTTP API for the web page; records every editor decision | No |
| Orchestrator | `python -m ai_power_social_news_platform.workers orchestrator` | Advances story statuses and queues jobs; schedules Trends pulls | No |
| Collector | `python -m ai_power_social_news_platform.workers collector` | Pulls X Trends, searches X for posts | **X API** |
| Writer | `python -m ai_power_social_news_platform.workers writer` | Verification, asset collection, AI video review, writing | **Gemini API** |
| Studio | `python -m ai_power_social_news_platform.workers studio` | Fills Dreamina, saves the video, publishes to X | Dreamina credits (only when you click Generate) |
| Frontend | `npm run dev` (in `frontend/`) | The web interface | No |

### Agents (Python packages under `ai_power_social_news_platform/`)

| Package | Agent / module | What it does |
|---|---|---|
| `news_collector/` | News Collector | X API client, Trends spike detection, post search, account scoring |
| `evidence_provider/` | Evidence Provider | Gemini + Google Search grounding; one verdict per claim (supported / refuted / not enough info); cited pages fetched and hashed |
| `asset_collector/` | Asset Collector | Downloads post media, screenshots posts and cited pages (with the quote highlighted), captures pages from the editor's Edge; Gemini reviews picked videos |
| `text_summarizer/` | Text Summarizer | One Gemini call returns the voiceover, the X post (≤ 280 characters) and the edit script; output is validated against a Pydantic schema |
| `video_maker/` | Video maker | Fills the Dreamina AI Video form; splits scripts over 30 s into parts and joins them with ffmpeg; follows regenerations |
| `post_creator/` | Post Creator | Publishes through the logged-in X web page with Playwright (no X write API); idempotent publish log |
| `video_summarizer/` | Video Summarizer | Interface kept from the original design; the video is now produced by `video_maker` |
| `api/`, `workers/`, `db/` | Service layer | FastAPI app, worker loops, database access and migrations |

## 4. Technology stack

| Layer | Technology | Why it is used |
|---|---|---|
| Frontend | Next.js 16, React 19, TypeScript 5.9 | The editor's web interface; proxies `/api/*` to FastAPI so no API address is exposed to the page |
| API | FastAPI, Uvicorn | Typed HTTP endpoints on 127.0.0.1 only |
| Workers and agents | Python 3.14 | All agent logic, plain classes and dataclasses, no agent framework |
| Database | PostgreSQL 16, psycopg 3, Alembic | Job queue, status rules, per-service roles, full audit trail |
| AI | Google Gemini (`google-genai` SDK) | Claim verification with Google Search grounding, video review, script writing |
| Validation | Pydantic 2 | JSON schemas for model output, re-validated locally |
| Browser automation | Playwright with Microsoft Edge | Screenshots, Dreamina form, publishing on X through the editor's own logged-in browser |
| Video | Dreamina (web), ffmpeg | AI video generation from the picked assets; fitting files to upload rules and joining parts |
| Social data | X API v2 (bearer token) | Trends and post search (read-only) |

## 5. Repository layout

```
.
├── ai_power_social_news_platform/   Python package (backend, agents, workers)
│   ├── api/                         FastAPI app (app.py) and its entry point
│   ├── workers/                     orchestrator, collector, writer, studio loops
│   ├── db/                          database access, setup script, queries.sql
│   │   └── migrations/versions/     Alembic migrations 0001–0010 (raw SQL files)
│   ├── news_collector/              X client, spike detection, scoring
│   ├── evidence_provider/           Gemini verifier and its prompt
│   ├── asset_collector/             media download, screenshots, Edge capture, video review
│   ├── text_summarizer/             script writer, prompts, schemas
│   ├── video_maker/                 Dreamina automation
│   ├── post_creator/                publishing to X
│   ├── video_summarizer/            interface from the original design
│   ├── contracts.py, orchestrator.py, pipeline.py   in-process agent contracts (original skeleton)
│   ├── config.py                    .env reader (only known keys are accepted)
│   └── trend_monitor.py             stand-alone Trend Monitor CLI (SQLite)
├── frontend/                        Next.js web interface
│   ├── app/                         pages: Today, Pipeline, Review, Published, story detail
│   ├── components/, lib/            shared components, API client, formatting
│   └── package.json
├── tests/                           unittest suite (offline, PostgreSQL and browser tests)
├── docs/
│   ├── uml/                         UML class diagram (PDF, SVG, PlantUML source)
│   └── design/                      database schema design notes
├── data/                            sample input for the stand-alone Text Summarizer
├── main.py                          stand-alone Text Summarizer CLI
├── open_x_browser.bat               opens the Edge window used for X, Dreamina and captures
├── requirements.txt                 Python dependencies (pinned)
├── alembic.ini                      Alembic configuration
├── .env.example                     configuration template
└── draft.example.json               sample draft for the stand-alone Post Creator
```

Created at run time and ignored by Git: `.env`, `.venv/`, `state/` (assets, videos, browser profile, publish log), `outputs/`, `frontend/node_modules/`, `frontend/.next/`.

## 6. Requirements

### Operating system

Developed and tested on **Windows 11** with PowerShell. The browser launcher is a `.bat` file and browser automation uses Microsoft Edge, so other operating systems are not supported without changes.

### Software

| Software | Version | Needed for | Download |
|---|---|---|---|
| Python | 3.14 (tested with 3.14.3) | Backend, workers, agents | https://www.python.org/downloads/ |
| PostgreSQL | 16 (tested) | Database for everything except the stand-alone tools | https://www.postgresql.org/download/windows/ |
| Node.js | 20.9 or newer (tested with 24.14) | Frontend | https://nodejs.org/ |
| Microsoft Edge | Current | Screenshots, Dreamina, publishing to X | Pre-installed on Windows |
| ffmpeg | Any recent build | Video step: fitting files for Dreamina, joining video parts | https://ffmpeg.org/download.html |
| Git | Any | Cloning the repository | https://git-scm.com/ |

### Accounts and keys

| Account | What you need | Used by |
|---|---|---|
| Google AI Studio / Gemini API | An API key, on a project **with billing enabled** (Google Search grounding is refused without billing) | Writer: verification, video review, writing |
| X developer account | An app **bearer token** with API credits (read endpoints are billed per request) | Collector: Trends and post search |
| X user account | Signed in inside the Edge window from `open_x_browser.bat` | Studio: publishing |
| Dreamina (dreamina.capcut.com) | An account with credits, signed in inside the same Edge window | Studio: video generation |

You can open the web interface and look at existing stories without any of the paid accounts. Each paid step is listed in [Costs and safety rules](#11-costs-and-safety-rules).

## 7. Installation

All commands are for **PowerShell**, run from the repository root unless stated otherwise.

### 7.1 Get the code

```powershell
git clone https://github.com/ruiruidesu/ai-powered-social-news-platform.git
cd ai-powered-social-news-platform
```

### 7.2 Install PostgreSQL

1. Run the PostgreSQL 16 installer from postgresql.org (EDB installer).
2. Keep the default port **5432**.
3. Set a password for the `postgres` superuser and **remember it**. You need it once, in step 7.6.
4. The installer registers a Windows service (`postgresql-x64-16`) that starts automatically with Windows. Check that it is running:

```powershell
Get-Service postgresql-x64-16
```

The `Status` column should say `Running`. You do not need to create a database by hand; the setup script does it.

### 7.3 Python environment and backend dependencies

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`requirements.txt` pins the direct dependencies: `google-genai`, `pydantic`, `playwright`, `psycopg[binary]`, `psycopg-pool`, `alembic`, `SQLAlchemy`, `fastapi`, `uvicorn`, `httpx`.

Playwright drives the installed Microsoft Edge, so no browser download is needed to run the system. To also run the browser tests (section 13), install Playwright's bundled Chromium:

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

### 7.4 Frontend dependencies

```powershell
cd frontend
npm install
cd ..
```

### 7.5 Create the configuration file

```powershell
Copy-Item .env.example .env
```

Open `.env` in a text editor and fill in:

```
GEMINI_API_KEY=<your Gemini API key>
GEMINI_MODEL=gemini-3.8-flash
X_BEARER_TOKEN=<your X app bearer token>
```

`GEMINI_MODEL` is any model id from the Google AI Studio model list that your key can use; the project was run with `gemini-3.8-flash`. If `ffmpeg.exe` is not on your `PATH`, also set:

```
FFMPEG=C:\path\to\ffmpeg\bin\ffmpeg.exe
```

Leave the `DATABASE_URL_*` and `REVIEWER_NAME` lines empty; the next step fills them. All keys are described in [section 8](#8-configuration-reference).

### 7.6 Initialize the database

```powershell
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.db.setup
```

The script asks for two things:

1. **The `postgres` password** from step 7.2 (typed input is hidden).
2. **Your name for review records** (stored with every decision you make on the web page).

It then:

1. creates the database `newsdesk` if it does not exist;
2. applies all migrations (`alembic upgrade head`), creating the `news` schema, tables, roles and status rules;
3. creates four service logins with random passwords: `newsdesk_api`, `newsdesk_orchestrator`, `newsdesk_collector`, `newsdesk_writer` (the studio uses the writer login);
4. writes `DATABASE_URL_API`, `DATABASE_URL_ORCHESTRATOR`, `DATABASE_URL_COLLECTOR`, `DATABASE_URL_WRITER` and `REVIEWER_NAME` into `.env`. No password is printed.

Options: `--host`, `--port`, `--admin-user` (default `postgres`), `--database` (default `newsdesk`), `--reviewer`, `--env-file`.

The script is safe to run again. Run it again **after pulling code that adds a migration**; it rotates the service passwords, so restart all running processes afterwards.

### 7.7 Prepare the Edge window (needed for videos and publishing)

Double-click **`open_x_browser.bat`**. It opens Microsoft Edge with a separate profile stored in `state\x_browser_profile` and a debugging port on `127.0.0.1:9333` (this computer only). In that window, sign in once to:

- **X** (https://x.com), the account that will publish;
- **Dreamina** (https://dreamina.capcut.com).

The sign-ins are kept in the profile. Keep this window open while you make videos, publish or capture pages.

## 8. Configuration reference

All settings are read from `.env` in the repository root. Environment variables with the same name take precedence, even when empty. The reader accepts only the keys below, one `KEY=VALUE` per line, and rejects anything else. `.env` is ignored by Git; never commit it.

| Key | Required | Used by | Description |
|---|---|---|---|
| `GEMINI_API_KEY` | Yes | Writer, `main.py` | Gemini API key from Google AI Studio |
| `GEMINI_MODEL` | Yes | Writer, `main.py` | Gemini model id, e.g. `gemini-3.8-flash` |
| `X_BEARER_TOKEN` | Yes, to collect | Collector, `trend_monitor` | X API app bearer token |
| `DATABASE_URL_API` | Yes | API | Written by `db.setup` |
| `DATABASE_URL_ORCHESTRATOR` | Yes | Orchestrator | Written by `db.setup` |
| `DATABASE_URL_COLLECTOR` | Yes | Collector | Written by `db.setup` |
| `DATABASE_URL_WRITER` | Yes | Writer, Studio | Written by `db.setup` |
| `REVIEWER_NAME` | Yes | API | Name stored with every editor decision; written by `db.setup` |
| `TRENDS_INTERVAL_MINUTES` | No | Orchestrator | Trends pull interval before one is chosen on the web page (default `30`; the page offers 15 / 30 / 60) |
| `TRENDS_WOEID` | No | Collector | Trends location as a WOEID (default `23424977`, United States) |
| `DAILY_BUDGET_USD` | No | Collector, API | X API spending cap in US dollars for any 24 hours, Trends and post reads together (default `5`) |
| `FFMPEG` | If not on `PATH` | Studio, `video_maker` | Full path to `ffmpeg.exe` |

Frontend (optional, environment variable only): `NEWSDESK_API_URL`, the FastAPI address the frontend forwards `/api` to (default `http://127.0.0.1:8000`).

## 9. Running the system

### 9.1 Start everything

PostgreSQL starts with Windows. Then:

1. Double-click **`open_x_browser.bat`** (only needed for videos, publishing and page captures).
2. Open **six PowerShell windows**. In each one, first go to the repository root:

```powershell
cd <path to>\ai-powered-social-news-platform
```

Then run one command per window:

| Window | Command |
|---|---|
| 1. API | `.\.venv\Scripts\python.exe -m ai_power_social_news_platform.api` |
| 2. Orchestrator | `.\.venv\Scripts\python.exe -m ai_power_social_news_platform.workers orchestrator` |
| 3. Collector | `.\.venv\Scripts\python.exe -m ai_power_social_news_platform.workers collector` |
| 4. Writer | `.\.venv\Scripts\python.exe -m ai_power_social_news_platform.workers writer` |
| 5. Studio | `.\.venv\Scripts\python.exe -m ai_power_social_news_platform.workers studio` |
| 6. Frontend | `cd frontend; npm run dev` |

3. Open **http://localhost:3000** in any browser.

None of these commands asks for a password; the connection settings come from `.env`. Each worker logs one line per job to its window.

### 9.2 Starting only what you need

- **Browse without spending money:** start the API, the orchestrator and the frontend. Leave the collector and writer stopped.
- **The collector costs money on every Trends pull and post search.** Start it only when you want new topics or posts.
- The writer and the studio are separate processes so that restarting the writer never interrupts a video that is waiting for you to click Generate.
- Every worker accepts `--once` (run one pass and exit) and `--env-file <path>`.

### 9.3 Stopping

Press `Ctrl+C` in each window. Jobs that were running are picked up again when the worker restarts (each job holds a lease that expires).

## 10. Using the web interface

The navigation bar has four pages:

| Page | Address | What it shows |
|---|---|---|
| Today | `/` | Spiking topics with trend lines, today's counts, X API spend in the last 24 h, the Trends interval |
| Pipeline | `/pipeline` | Every story as a column per stage, including failed jobs |
| Review | `/review` | Stories waiting on a decision from you |
| Published | `/published` | Stories that reached X |

### Walk-through of one story

1. **Start a story.** On **Today**, click **Open & collect** on a spiking topic, or type any keyword in the box at the top and click **Open story**. **Refresh now** queues an immediate Trends pull. The collector searches X for posts (X API cost).
2. **Pick posts.** On the story page, under **Candidate posts**, tick **Use** on the posts to trust. Account labels (verified, bot, promotion) help you judge. Click **Send to verification →**.
3. **Verification.** The writer checks every claim with Gemini and Google Search. **Claims checked on the web** shows each verdict (Supported / Refuted / Not enough info) with the exact quote and its page. If you do not want to wait, **Skip verification, write from the posts →** is available; it is recorded as your decision.
4. **Pick assets.** Assets are collected as soon as you send the posts, in parallel with verification: post videos and photos, post screenshots, screenshots of cited pages with the quote highlighted, and official pages suggested during verification. Nothing is selected by default. Turn on **Use in the video** for the assets you want. Under **Needs you**, pages that showed a bot check or login wall are listed with why they matter: click **1. Open in my Edge**, pass the check yourself, then **2. Capture**. You can also paste a screenshot (`Win+Shift+S`, then `Ctrl+V` on the item), drag a file onto it, or use **Upload files**.
5. **Write.** Click **Write with the N picked assets →**. Gemini first watches each picked video once (low resolution), then writes the voiceover, the X post and the **edit script**: each shot names its asset (e.g. `A26`) and, for videos, the exact seconds to use. Shot timing is computed in code.
6. **Confirm the script.** If it is right, click **Confirm script, start creation →**. Otherwise write a note and click **Rewrite with this note →**.
7. **Make the video.** The studio fills the Dreamina form in your Edge window: settings, uploads, and a prompt per shot. Click **Open Dreamina in my Edge →**, check the form, and **click Generate yourself** (this spends Dreamina credits). Scripts longer than 30 seconds are split at shot boundaries into parts of at most 30 seconds; you click Generate once per part, and the parts are joined with ffmpeg. The finished video is saved under `state/renders/story-<id>/`.
8. **Final review.** Watch the video next to the X post text. If you regenerate in Dreamina, the studio follows the new generation automatically; **Use the previous video** goes back. Click **Approve and publish to X →**, then **Yes, publish to X**. To change the script instead, write a note under **Drafts** and click **Rewrite with this note →**; **Make the video again** fills a fresh Dreamina form.
9. **Publish.** The studio checks that the post text and video bytes still match what you approved, posts to X through your Edge window, and replies with the sources that support the verified claims.

## 11. Costs and safety rules

| Step | Service | Cost control |
|---|---|---|
| Trends pull | X API | About $0.01 per pull; interval set on the Today page |
| Post search | X API | Billed per post and user read; stops when `DAILY_BUDGET_USD` (default $5 per 24 h) is reached |
| Verification | Gemini + Google Search | One call per verification; Google Search grounding requires billing on the Gemini project |
| Video review | Gemini | Only videos you picked, each watched once at low resolution, result cached by file hash |
| Writing | Gemini | One call per draft or rewrite |
| Video | Dreamina credits | Spent only when **you** click Generate |
| Publishing | None | Through the X web page, not the X write API |

Safety rules enforced by the code:

- Nothing is posted without an approval record that matches the exact post text, video file and source replies.
- A post whose publish click was sent but not confirmed is never retried automatically.
- Bot checks, CAPTCHAs and login walls are never bypassed.
- No visuals are generated by the system; every asset comes from a real source.
- API keys are never printed or logged.

## 12. Stand-alone command-line tools

These run without the web interface. Run them from the repository root.

**Text Summarizer** (no database needed). Check the sample input without an API key:

```powershell
.\.venv\Scripts\python.exe main.py --input data/posts_eva_yi_xie.json --topic "Eva Yi Xie detention and social media reactions" --as-of 2026-11-23 --asset-root . --check-input
```

Generate (calls Gemini, writes `outputs/<run>/result.json` and `result.md`): remove `--check-input` and add `--env-file .env`.

**Trend Monitor** (SQLite in `state/`, no PostgreSQL):

```powershell
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.trend_monitor --env-file .env --trends-file <saved Trends JSON>  # offline, free
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.trend_monitor --env-file .env --collect                         # live, X API cost
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.trend_monitor --env-file .env --keyword "keyword"               # manual mode
```

**Post Creator** (needs the Edge window from `open_x_browser.bat`, signed in to X):

```powershell
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.post_creator --draft draft.example.json --dry-run
```

`--dry-run` fills the post but does not click Post. Without it, the full content is shown and you must type `PUBLISH` to approve.

**Video maker** for one story (needs the Edge window, signed in to Dreamina):

```powershell
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.video_maker --story 1 --show       # print prompt and assets only
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.video_maker --story 1              # fill the form, do not generate
```

**Collect one story's assets now:**

```powershell
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.workers assets --story 1
```

## 13. Testing

The suite uses Python's built-in `unittest`.

**Offline tests** (no keys, no network, no database):

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

Expected result: all tests pass; PostgreSQL and browser tests are reported as skipped.

**Browser tests** run Post Creator against a local fake X site (`tests/fake_x_site.py`). They run automatically once Playwright's Chromium is installed (section 7.3).

**PostgreSQL tests** (`tests/*_pg.py`) need a separate test database. They **delete all data** in the database they use, so never point them at `newsdesk`:

```powershell
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.db.setup --database newsdesk_test --env-file state\test.env
$env:NEWSDESK_TEST_ENV = "state\test.env"
$env:NEWSDESK_TEST_ADMIN_URL = "postgresql://postgres:<postgres password>@localhost:5432/newsdesk_test"
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

**Frontend type check:**

```powershell
cd frontend
npm run typecheck
```

## 14. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Could not connect to PostgreSQL` during `db.setup` | The service is not running or the password is wrong. Check `Get-Service postgresql-x64-16`; start it with `Start-Service postgresql-x64-16` (administrator PowerShell). |
| A worker logs `password authentication failed` | `db.setup` was run again and rotated the passwords. Restart every process. |
| A worker logs `permission denied for ...` | By design, each process may only write what its role allows. Make sure each process uses its own `DATABASE_URL_*` and that the database is up to date (run `db.setup` again). |
| The web page shows errors or empty data | The API is not running, or it is an old process from before an update. Restart window 1. |
| A story stays at "Queued" | The worker for that stage is not running. Start the writer (verification, assets, writing) or the studio (video, publishing). |
| Gemini returns 429 during verification | Google Search grounding needs billing enabled on the Gemini project, or the quota is used up. |
| The collector stops collecting | The X API budget for the last 24 h is reached. Wait, or raise `DAILY_BUDGET_USD`. |
| "Open in my Edge", Dreamina or publishing cannot connect | The Edge window from `open_x_browser.bat` is not open. Close all Edge windows that use that profile and run the `.bat` again. |
| Video step fails with ffmpeg not found | Install ffmpeg and set `FFMPEG` in `.env`, or add it to `PATH`. |
| `Invalid or duplicate configuration key on line N` | `.env` contains a key the reader does not accept, or a duplicate. Compare with `.env.example`. |

## 15. Known limitations

- **The video model can distort real assets.** Dreamina generates every frame, so on-screen text and numbers may come out blurred or changed. The prompt asks it to show assets as they are, and the final review is always done by a person.
- **Windows only**, as described in section 6.
- **Single user.** The desk runs on one computer, for one editor; the API listens on `127.0.0.1` only.
- **Some websites cannot be captured automatically.** Pages behind bot checks or logins need the editor's one-click capture in their own browser.
- **Gemini and Dreamina costs are not tracked per job.** Only X API spending is metered and capped.
- **Dreamina and X page selectors can break** when those sites change their HTML. They are kept in one `SELECTORS` table per module (`video_maker/dreamina.py`, `post_creator/x_browser.py`).

## 16. Further documentation

- `docs/uml/`: UML class diagram of the whole package (PDF, SVG and PlantUML source).
- `docs/design/`: database schema design and access patterns.
- `ai_power_social_news_platform/text_summarizer/README.md`: the Text Summarizer prompts and outputs.
- `CLAUDE.md`: a condensed technical guide to the architecture and conventions.
