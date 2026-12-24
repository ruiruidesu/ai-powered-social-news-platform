# Social News Desk

### Be your own newsroom.

**AI-Powered Social News Platform:** turn a trending topic on X into a fact-checked short news video, then post it to X with its sources. AI agents do the work, and a human editor makes every decision.

**[▶ Try the live demo](https://ai-powered-social-news-platform.vercel.app)**: replay real stories in your browser, from an X trend through fact-checking, assets and the AI video to the published post. Nothing to install.

[![CI](https://github.com/ruiruidesu/ai-powered-social-news-platform/actions/workflows/ci.yml/badge.svg)](https://github.com/ruiruidesu/ai-powered-social-news-platform/actions/workflows/ci.yml) ![License: MIT](https://img.shields.io/badge/license-MIT-blue) ![Python 3.14](https://img.shields.io/badge/python-3.14-3776AB) ![Next.js 16](https://img.shields.io/badge/next.js-16-black) ![PostgreSQL 16](https://img.shields.io/badge/postgresql-16-336791) ![Platform: Windows](https://img.shields.io/badge/platform-windows-0078D6) ![Docker](https://img.shields.io/badge/docker-compose-2496ED) [![Live demo](https://img.shields.io/badge/demo-live-brightgreen)](https://ai-powered-social-news-platform.vercel.app)

![The Today page: spiking X topics with trend lines](docs/images/today.png)

Most people now get news from social media, and viral posts spread before anyone checks them. Social News Desk is a desk for one editor that takes a story from an X trend to a published, sourced video. It stops wherever a person has to decide, and it publishes nothing without the editor's approval.

## Features

- **Trend detection:** pulls X Trends on a schedule and shows only topics that keep rising, not one-off noise.
- **Post collection:** searches X for posts on a topic and labels accounts (verified, bot-like, promotional) so the editor can pick trustworthy sources.
- **Claim verification:** Gemini with Google Search checks every claim and returns a verdict with the exact quote and page. Cited pages are saved with a hash.
- **Real assets only:** downloads post videos and images and screenshots the cited pages with the quote highlighted. Nothing is generated. Pages behind a bot check are captured by the editor in one click, never bypassed.
- **Script writing:** one Gemini call writes the voiceover, the X post and a shot-by-shot edit script that uses only the assets the editor picked. Video shots name the exact seconds to use.
- **Video:** fills the Dreamina AI video form in the editor's browser. The editor clicks Generate. Scripts over 30 seconds are made in parts and joined with ffmpeg.
- **Publishing:** after final review, posts the video to X and replies with the sources. It only posts the exact version that was approved.
- **Monitoring:** one page shows how long each agent takes, how often it fails or retries, what is queued, Gemini tokens, and whether outside tools (Gemini, X, web pages, Dreamina) are answering. Each story also has a run history: which step failed, which call timed out, where the tokens went, and whether a retry fixed it.

| Claims checked on the web | Edit script built from picked assets | Final review |
|---|---|---|
| ![Claim verdicts with quotes and sources](docs/images/claims.png) | ![Shot-by-shot edit script](docs/images/edit_script.png) | ![Finished video next to the X post](docs/images/video.png) |

## Quick start

Requires Windows, Python 3.14, PostgreSQL 16, Node.js 20.9+, Microsoft Edge and ffmpeg, plus a Gemini API key and an X API bearer token. The [setup guide](docs/setup.md) covers installing each one.

```powershell
git clone https://github.com/ruiruidesu/ai-powered-social-news-platform.git
cd ai-powered-social-news-platform
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd frontend; npm install; cd ..
Copy-Item .env.example .env      # then add GEMINI_API_KEY, GEMINI_MODEL and X_BEARER_TOKEN
.\.venv\Scripts\python.exe -m ai_power_social_news_platform.db.setup   # asks for the postgres password
.\start_all.bat
```

Open http://localhost:3000. `start_all.bat` starts everything except the collector, so it does not spend X API money until you run `.\start_all.bat collector`.

## Deploy to a server (Docker + AWS)

The cloud part of the desk (database, API, editor UI, orchestrator, writer and collector) also runs as a `docker compose` stack on one Linux server, behind HTTPS (Caddy) and an editor login. GitHub Actions tests every push, starts the whole stack end to end, and publishes the images to GitHub Container Registry, so the server only pulls them:

```bash
cp deploy/.env.example .env     # domain, database passwords, login, keys
docker compose pull
docker compose up -d            # add --profile collector to pull X Trends and posts
```

The [AWS deployment guide](docs/deploy-aws.md) walks through it from a new AWS account to `https://desk.yourdomain.com`: EC2, Elastic IP, DNS, Docker, settings, backups and costs. The studio (Dreamina and publishing in your own Edge) still runs on your computer.

## How it works

```mermaid
flowchart LR
    T[X Trends] -->|spike| C[Collect posts]
    C --> P{{Editor picks posts}}
    P --> V[Verify claims<br/>Gemini + Google Search]
    P --> A[Collect assets]
    V --> S{{Editor picks assets}}
    A --> S
    S --> W[Write voiceover,<br/>X post, edit script]
    W --> R{{Editor confirms script}}
    R --> D[Dreamina video<br/>editor clicks Generate]
    D --> F{{Final review}}
    F -->|approve| X[Post to X<br/>+ source replies]
    F -->|rewrite| W
```

Hexagons are the editor's decisions. A story's status changes only through a database function that checks each move against a table of allowed transitions.

## Architecture

```mermaid
flowchart LR
    UI[Next.js frontend<br/>localhost:3000] -->|/api| API[FastAPI<br/>127.0.0.1:8000]
    API --> DB[(PostgreSQL)]
    O[orchestrator] --> DB
    CO[collector] --> DB
    WR[writer] --> DB
    ST[studio] --> DB
    CO --> XAPI[X API]
    WR --> GEM[Gemini API]
    ST --> EDGE[Edge: Dreamina, X]
```

- **The database is the source of truth.** Agents never call each other. They hand work over through a job queue with leases and retries, so one failing step cannot break another.
- **Least privilege.** Each process logs in with its own database role, and PostgreSQL itself refuses any write a process is not allowed to make.
- **One place for SQL.** All queries live in `db/queries.sql` as named blocks, and schema changes are versioned Alembic migrations.

| Process | Role | Spends money |
|---|---|---|
| `api` | HTTP API for the web page; records every editor decision | No |
| `workers orchestrator` | Advances statuses, queues jobs, schedules Trends pulls | No |
| `workers collector` | X Trends and post search | X API |
| `workers writer` | Verification, asset collection, video review, writing | Gemini |
| `workers studio` | Dreamina form, saving the video, publishing to X | Dreamina credits, only when you click Generate |

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 16, React 19, TypeScript |
| API | FastAPI, Uvicorn; single-editor login (scrypt + signed session cookie) |
| Agents and workers | Python 3.14, Pydantic 2 (no agent framework) |
| Database | PostgreSQL 16, psycopg 3, Alembic |
| AI | Google Gemini (`google-genai`), with Google Search grounding |
| Browser automation | Playwright driving Microsoft Edge |
| Video | Dreamina, ffmpeg |
| Data source | X API v2 (read only) |
| Deployment | Docker, docker compose, Caddy (HTTPS), GitHub Actions, GitHub Container Registry, AWS EC2 |

## Project structure

```
ai_power_social_news_platform/
  api/                FastAPI app
  workers/            orchestrator, collector, writer, studio
  db/                 database access, setup script, queries.sql, migrations/
  news_collector/     X client, spike detection, account scoring
  evidence_provider/  claim verification (Gemini + Google Search)
  asset_collector/    media download, screenshots, Edge capture, video review
  text_summarizer/    voiceover, X post and edit script writer
  video_maker/        Dreamina automation
  post_creator/       publishing to X
frontend/             Next.js web interface
tests/                unittest suite
docs/                 setup, usage and deployment guides, schema design, screenshots
deploy/               Caddyfile and the server .env template
Dockerfile            backend image (frontend/Dockerfile: editor UI image)
docker-compose.yml    the cloud stack
.github/workflows/    CI: tests, image build, end-to-end stack check, image publishing
```

Run-time data (collected assets, videos, the Edge profile, publish log) goes to `state/` and `outputs/`, which Git ignores, as it does `.env`.

## Documentation

- [Setup guide](docs/setup.md): requirements, installation, every `.env` key, running, testing, troubleshooting.
- [Usage guide](docs/usage.md): a story step by step, costs and safety rules, stand-alone command-line tools.
- [AWS deployment guide](docs/deploy-aws.md): Docker on an EC2 server with your own domain, HTTPS and the editor login.
- [Database schema design](docs/design/).
- [Online demo](docs/setup.md#7-online-demo-interactive-replay): an interactive replay of real stories, hosted on Vercel with no backend or keys.

## Testing

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests   # offline: no keys, no network
cd frontend; npm run typecheck
```

PostgreSQL and browser tests are skipped unless a test database and Playwright's Chromium are set up. See [Testing](docs/setup.md#5-testing).

## Limitations

- Dreamina generates every frame, so on-screen text and numbers in the video can come out distorted. The final review is always done by a person.
- One editor. On a desktop the API listens on `127.0.0.1` with no login; on a server it refuses to start without one.
- The video step and publishing drive the editor's own Edge, so they run on Windows; the cloud stack stops a story before the video step.
- Only X API spending is metered and capped; Gemini and Dreamina costs are not tracked per job.
- Dreamina and X page selectors can break when those sites change.

## License

[MIT](LICENSE)
