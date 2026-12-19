# Setup guide

How to install, configure, run and test Social News Desk on a new computer. Back to the [README](../README.md).

## 1. Requirements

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

You can open the web interface and look at existing stories without any of the paid accounts. Each paid step is listed in [Costs and safety rules](usage.md#2-costs-and-safety-rules).

## 2. Installation

All commands are for **PowerShell**, run from the repository root unless stated otherwise.

### 2.1 Get the code

```powershell
git clone https://github.com/ruiruidesu/ai-powered-social-news-platform.git
cd ai-powered-social-news-platform
```

### 2.2 Install PostgreSQL

1. Run the PostgreSQL 16 installer from postgresql.org (EDB installer).
2. Keep the default port **5432**.
3. Set a password for the `postgres` superuser and **remember it**. You need it once, in step 7.6.
4. The installer registers a Windows service (`postgresql-x64-16`) that starts automatically with Windows. Check that it is running:

```powershell
Get-Service postgresql-x64-16
```

The `Status` column should say `Running`. You do not need to create a database by hand; the setup script does it.

### 2.3 Python environment and backend dependencies

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

`requirements.txt` pins the direct dependencies: `google-genai`, `pydantic`, `playwright`, `psycopg[binary]`, `psycopg-pool`, `alembic`, `SQLAlchemy`, `fastapi`, `uvicorn`, `httpx`.

Playwright drives the installed Microsoft Edge, so no browser download is needed to run the system. To also run the browser tests ([section 5](#5-testing)), install Playwright's bundled Chromium:

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

### 2.4 Frontend dependencies

```powershell
cd frontend
npm install
cd ..
```

### 2.5 Create the configuration file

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

Leave the `DATABASE_URL_*` and `REVIEWER_NAME` lines empty; the next step fills them. All keys are described in [section 3](#3-configuration-reference).

### 2.6 Initialize the database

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

### 2.7 Prepare the Edge window (needed for videos and publishing)

Double-click **`open_x_browser.bat`**. It opens Microsoft Edge with a separate profile stored in `state\x_browser_profile` and a debugging port on `127.0.0.1:9333` (this computer only). In that window, sign in once to:

- **X** (https://x.com), the account that will publish;
- **Dreamina** (https://dreamina.capcut.com).

The sign-ins are kept in the profile. Keep this window open while you make videos, publish or capture pages.

## 3. Configuration reference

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
| `TRENDS_INTERVAL_MINUTES` | No | Orchestrator | Trends pull interval before one is chosen on the web page (default `30`; the page offers 15 / 30 / 60, or Paused) |
| `TRENDS_WOEID` | No | Collector | Trends location as a WOEID (default `23424977`, United States) |
| `DAILY_BUDGET_USD` | No | Collector, API | X API spending cap in US dollars for any 24 hours, Trends and post reads together (default `5`) |
| `FFMPEG` | If not on `PATH` | Studio, `video_maker` | Full path to `ffmpeg.exe` |

Frontend (optional, environment variable only): `NEWSDESK_API_URL`, the FastAPI address the frontend forwards `/api` to (default `http://127.0.0.1:8000`).

## 4. Running the system

### 4.1 Start everything with one click

PostgreSQL starts with Windows. Then double-click **`start_all.bat`** in the repository root, or run it from PowerShell:

```powershell
.\start_all.bat              # API, orchestrator, writer, studio, frontend and the Edge window
.\start_all.bat collector    # the same, plus the collector (spends X API money)
```

It opens one window per process, titled `Desk: API`, `Desk: writer` and so on, and opens the Edge window from `open_x_browser.bat`. Open **http://localhost:3000** once the `Desk: frontend` window says Ready. Before starting, it checks that `.venv`, `.env` and `frontend\node_modules` exist.

### 4.2 Start processes one by one

To start or restart a single process, use one window per process:

1. Double-click **`open_x_browser.bat`** (only needed for videos, publishing and page captures).
2. Open a PowerShell window per process. In each one, first go to the repository root:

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

### 4.3 Starting only what you need

- **Browse without spending money:** start the API, the orchestrator and the frontend. Leave the collector and writer stopped.
- **The collector costs money on every Trends pull and post search.** Start it only when you want new topics or posts.
- The writer and the studio are separate processes so that restarting the writer never interrupts a video that is waiting for you to click Generate.
- Every worker accepts `--once` (run one pass and exit) and `--env-file <path>`.

### 4.4 Stopping

Press `Ctrl+C` in each window, or close it. Jobs that were running are picked up again when the worker restarts (each job holds a lease that expires).

## 5. Testing

The suite uses Python's built-in `unittest`.

**Offline tests** (no keys, no network, no database):

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

Expected result: all tests pass; PostgreSQL and browser tests are reported as skipped.

**Browser tests** run Post Creator against a local fake X site (`tests/fake_x_site.py`). They run automatically once Playwright's Chromium is installed ([section 2.3](#23-python-environment-and-backend-dependencies)).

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

## 6. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `Could not connect to PostgreSQL` during `db.setup` | The service is not running or the password is wrong. Check `Get-Service postgresql-x64-16`; start it with `Start-Service postgresql-x64-16` (administrator PowerShell). |
| A worker logs `password authentication failed` | `db.setup` was run again and rotated the passwords. Restart every process. |
| A worker logs `permission denied for ...` | By design, each process may only write what its role allows. Make sure each process uses its own `DATABASE_URL_*` and that the database is up to date (run `db.setup` again). |
| The web page shows errors or empty data | The API is not running, or it is an old process from before an update. Restart the API (the `Desk: API` window). |
| A story stays at "Queued" | The worker for that stage is not running. Start the writer (verification, assets, writing) or the studio (video, publishing). |
| Gemini returns 429 during verification | Google Search grounding needs billing enabled on the Gemini project, or the quota is used up. |
| The collector stops collecting | The X API budget for the last 24 h is reached. Wait, or raise `DAILY_BUDGET_USD`. |
| "Open in my Edge", Dreamina or publishing cannot connect | The Edge window from `open_x_browser.bat` is not open. Close all Edge windows that use that profile and run the `.bat` again. |
| Video step fails with ffmpeg not found | Install ffmpeg and set `FFMPEG` in `.env`, or add it to `PATH`. |
| `Invalid or duplicate configuration key on line N` | `.env` contains a key the reader does not accept, or a duplicate. Compare with `.env.example`. |

## 7. Online demo (interactive replay)

The frontend has a demo mode for sharing the project without the backend. It replays real stories from a
snapshot in `frontend/public/demo/`, in the visitor's browser: Today lists the trends those stories were opened
from; **Open & collect** opens one, and the step buttons the editor clicked in the real run (Send to
verification, Write with the picked assets, Confirm script, Open Dreamina, Approve and publish) move it on, each
showing the real result of that step. Waits take seconds instead of minutes. Every choice (posts, assets) is
locked to what the editor actually picked; other buttons explain that they are locked. A story whose video was
never made stops at the script. Progress is kept in the browser until **Restart the demo**. No API, database,
keys or money are involved, so it can be hosted for free. The replay lives in `frontend/lib/demoReplay.ts`.

**1. Export a snapshot** (needs PostgreSQL running and ffmpeg; the API does not need to be running):

```powershell
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.demo_export
```

This writes the data behind every page (every story with its posts, claims, assets, drafts and videos, the
published posts) as JSON, plus `replay.json`: the stories that reached a written script, each with the trend it
was opened from as Today showed it then. Asset images become WebP and videos H.264 (at most 720 px), under
`frontend/public/demo/`; media from an earlier export is reused. It refuses to write anything that looks like a
local file path or a key. Commit the folder to publish the new snapshot.

**2. Try it locally:**

```powershell
cd frontend
$env:DEMO_MODE = "1"; npm run build; npm run start
```

**3. Deploy to Vercel:** on vercel.com, choose *Add New → Project*, import this GitHub repository, set
**Root Directory** to `frontend`, and click *Deploy*. Demo mode turns on by itself on Vercel (it checks
the `VERCEL` variable that Vercel sets while building), so there are no environment variables to add. Each
push to `main` redeploys.
