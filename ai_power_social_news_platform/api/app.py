"""Routes for the Today, Pick posts, verification/draft and Pipeline screens.

The API only ever logs in as the reviewer role, so it can record decisions,
pick posts and read claims and drafts, but cannot write claims, drafts or publications. Business rules
(which status may follow which, at least one picked post before verification)
live in the database; a refusal comes back as HTTP 409 with its reason.
"""

import mimetypes
import tempfile
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from ..asset_collector import UPLOAD_TYPES, FileStore, edge_capture
from ..asset_collector.gather import png_size
from ..db import Conflict, Database, NotFound
from pathlib import Path as _Path
from ..db.metrics import metrics, story_runs
from ..db.reviewer import IGNORE_REASONS, SELECT_REASONS, SKIP_REASONS, ReviewerStore
from .auth import COOKIE, SESSION_SECONDS, AuthConfig, Throttle, check_password, session_valid, sign_session


class IgnoreBody(BaseModel):
    reason: str
    note: str | None = Field(default=None, max_length=500)


class KeywordBody(BaseModel):
    keyword: str = Field(min_length=2, max_length=80)


class SelectionBody(BaseModel):
    selection: Literal["selected", "rejected", "pending"]
    reason: str | None = None
    note: str | None = Field(default=None, max_length=500)


class IntervalBody(BaseModel):
    minutes: Literal[15, 30, 60]


class PausedBody(BaseModel):
    paused: bool


class HandleBody(BaseModel):
    handle: str = Field(min_length=1, max_length=15)


class NoteBody(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class PickBody(BaseModel):
    selected: bool


class LoginBody(BaseModel):
    password: str = Field(min_length=1, max_length=200)


# Reachable without a session: logging in, and a bare liveness check for Docker.
PUBLIC_PATHS = {"/api/auth/login", "/api/auth/logout", "/api/auth/status", "/api/ping"}


MAX_UPLOAD_BYTES = 500 * 1024 * 1024


ROOT_DIR = _Path(__file__).resolve().parents[2]


def create_app(store: ReviewerStore | None = None, *, database_url: str | None = None,
               reviewer: str | None = None, daily_budget_usd: float = 5.0, asset_store: FileStore | None = None,
               edge: Any = None, dreamina: Any = None, auth: AuthConfig | None = None,
               allowed_origins: tuple[str, ...] = ("http://localhost:3000",
                                                                                 "http://127.0.0.1:3000")) -> FastAPI:
    state: dict[str, ReviewerStore] = {}
    files = asset_store or FileStore()
    browser = edge or edge_capture   # open_page / capture in the editor's Edge window (a fake in tests)
    if dreamina is None:
        from ..video_maker import dreamina   # bring_to_front: show the Dreamina tab (a fake in tests)
    renders_root = ROOT_DIR / "state"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = None
        if store is not None:
            state["store"] = store
        else:
            db = Database(database_url)
            state["store"] = ReviewerStore(db, reviewer or "", daily_budget_usd=daily_budget_usd)
        yield
        if db is not None:
            db.close()

    app = FastAPI(title="Social News Desk API", version="0.1", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=list(allowed_origins),
                       allow_methods=["GET", "POST", "PUT"], allow_headers=["Content-Type"])

    throttle = Throttle()

    def logged_in(request: Request) -> bool:
        return auth is None or session_valid(request.cookies.get(COOKIE), auth.session_secret)

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and path not in PUBLIC_PATHS and request.method != "OPTIONS" \
                and not logged_in(request):
            return JSONResponse(status_code=401, content={"detail": "Login required."})
        return await call_next(request)

    @app.get("/api/ping")
    def ping():
        return {"ok": True}

    @app.get("/api/auth/status")
    def auth_status(request: Request):
        return {"auth_required": auth is not None, "logged_in": logged_in(request)}

    @app.post("/api/auth/login", status_code=204)
    def login(body: LoginBody, request: Request):
        if auth is None:
            return Response(status_code=204)
        client = request.client.host if request.client else "unknown"
        if throttle.blocked(client):
            raise HTTPException(429, "Too many wrong passwords. Wait 15 minutes and try again.")
        if not check_password(body.password, auth.password_hash):
            throttle.fail(client)
            raise HTTPException(401, "Wrong password.")
        throttle.succeed(client)
        response = Response(status_code=204)
        response.set_cookie(COOKIE, sign_session(auth.session_secret), max_age=SESSION_SECONDS, httponly=True,
                            samesite="lax", secure=request.url.scheme == "https", path="/")
        return response

    @app.post("/api/auth/logout", status_code=204)
    def logout():
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.exception_handler(Conflict)
    async def conflict(_: Request, exc: Conflict):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(NotFound)
    async def not_found(_: Request, exc: NotFound):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    def s() -> ReviewerStore:
        return state["store"]

    # Sync handlers: FastAPI runs them in a thread pool, which suits the blocking driver.
    @app.get("/api/health")
    def health():
        return {"ok": True, "reviewer": s().reviewer}

    @app.get("/api/reasons")
    def reasons():
        return {"select": SELECT_REASONS, "skip": SKIP_REASONS, "ignore": IGNORE_REASONS}

    @app.get("/api/summary")
    def summary():
        return s().summary()

    @app.get("/api/metrics")
    def monitoring(days: int = Query(30, ge=1, le=90)):
        return metrics(s().db, days)

    @app.get("/api/trends")
    def trends():
        return s().trends()

    @app.get("/api/trends/decided")
    def decided():
        return s().decided_trends()

    @app.post("/api/trends/refresh")
    def refresh():
        return {"queued": s().request_trends_refresh()}

    @app.put("/api/settings/trends-interval")
    def set_trends_interval(body: IntervalBody):
        return {"trends_interval_minutes": s().set_trends_interval(body.minutes)}

    @app.put("/api/settings/trends-paused")
    def set_trends_paused(body: PausedBody):
        return {"trends_paused": s().set_trends_paused(body.paused)}

    @app.post("/api/trends/{trigger_id}/open")
    def open_trend(trigger_id: int):
        return {"story_id": s().open_trend(trigger_id)}

    @app.post("/api/trends/{trigger_id}/ignore", status_code=204)
    def ignore_trend(trigger_id: int, body: IgnoreBody):
        s().ignore_trend(trigger_id, body.reason, body.note)

    @app.post("/api/stories")
    def open_keyword(body: KeywordBody):
        return {"story_id": s().open_keyword(body.keyword)}

    @app.get("/api/stories/{story_id}")
    def story(story_id: int):
        return s().story(story_id)

    @app.get("/api/stories/{story_id}/posts")
    def posts(story_id: int):
        return s().posts(story_id)

    @app.get("/api/stories/{story_id}/protagonists")
    def protagonists(story_id: int):
        return s().protagonists(story_id)

    @app.post("/api/stories/{story_id}/protagonists")
    def search_protagonist(story_id: int, body: HandleBody):
        return {"queued": s().search_protagonist(story_id, body.handle)}

    @app.put("/api/stories/{story_id}/posts/{x_post_id}", status_code=204)
    def set_selection(story_id: int, x_post_id: str, body: SelectionBody):
        if not x_post_id.isdigit():
            raise HTTPException(422, "Post id must be numeric.")
        s().set_selection(story_id, x_post_id, body.selection, body.reason, body.note)

    @app.post("/api/stories/{story_id}/submit-selection", status_code=204)
    def submit(story_id: int, body: NoteBody | None = None):
        s().submit_selection(story_id, body.note if body else None)

    @app.post("/api/stories/{story_id}/abandon", status_code=204)
    def abandon(story_id: int, body: NoteBody | None = None):
        s().abandon(story_id, body.note if body else None)

    @app.get("/api/stories/{story_id}/verification")
    def verification(story_id: int):
        return s().verification(story_id)

    @app.get("/api/stories/{story_id}/drafts")
    def drafts(story_id: int):
        return s().drafts(story_id)

    @app.post("/api/stories/{story_id}/skip-verification", status_code=204)
    def skip_verification(story_id: int, body: NoteBody | None = None):
        s().skip_verification(story_id, body.note if body else None)

    @app.post("/api/stories/{story_id}/continue-writing", status_code=204)
    def continue_writing(story_id: int, body: NoteBody | None = None):
        s().continue_writing(story_id, body.note if body else None)

    @app.post("/api/stories/{story_id}/retry-writing", status_code=204)
    def retry_writing(story_id: int):
        s().retry_writing(story_id)

    @app.post("/api/stories/{story_id}/retry-verification", status_code=204)
    def retry_verification(story_id: int):
        s().retry_verification(story_id)

    @app.post("/api/stories/{story_id}/request-changes", status_code=204)
    def request_changes(story_id: int, body: NoteBody | None = None):
        s().request_changes(story_id, body.note if body else None)

    @app.post("/api/stories/{story_id}/start-creation", status_code=204)
    def start_creation(story_id: int, body: NoteBody | None = None):
        s().start_creation(story_id, body.note if body else None)

    @app.post("/api/stories/{story_id}/back-to-script", status_code=204)
    def back_to_script(story_id: int):
        s().back_to_script(story_id)

    @app.get("/api/stories/{story_id}/assets")
    def assets(story_id: int):
        return s().asset_area(story_id)

    @app.get("/api/assets/{asset_id}/file")
    def asset_file(asset_id: int):
        row = s().asset(asset_id)
        path = files.resolve(row["path"])
        if not path.is_file():
            raise NotFound(f"The file of asset {asset_id} is missing on disk.")
        return FileResponse(path, media_type=row["mime"], content_disposition_type="inline",
                            filename=path.name, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/stories/{story_id}/runs")
    def runs(story_id: int):
        return story_runs(s().db, story_id)

    @app.get("/api/stories/{story_id}/studio")
    def studio(story_id: int):
        return s().studio(story_id)

    @app.get("/api/stories/{story_id}/video/{artifact_id}")
    def video_file(story_id: int, artifact_id: int):
        rel = s().video_file(story_id, artifact_id)
        path = (renders_root / rel).resolve()
        if renders_root.resolve() not in path.parents or not path.is_file():
            raise NotFound("The video file is missing on disk.")
        return FileResponse(path, media_type="video/mp4", content_disposition_type="inline", filename=path.name)

    @app.post("/api/stories/{story_id}/open-dreamina")
    def open_dreamina(story_id: int):
        """Show the Dreamina tab in the editor's Edge, where the form is filled and they click Generate."""
        s().story(story_id)
        try:
            return {"url": dreamina.bring_to_front()}
        except dreamina.DreaminaError as e:
            raise Conflict(str(e)) from e

    @app.post("/api/stories/{story_id}/approve-publish", status_code=204)
    def approve_publish(story_id: int, body: NoteBody | None = None):
        s().approve_publish(story_id, body.note if body else None)

    @app.post("/api/stories/{story_id}/render-again", status_code=204)
    def render_again(story_id: int, body: NoteBody | None = None):
        s().render_again(story_id, body.note if body else None)

    @app.post("/api/stories/{story_id}/keep-previous-video", status_code=204)
    def keep_previous_video(story_id: int, body: NoteBody | None = None):
        s().keep_previous_video(story_id, body.note if body else None)

    @app.put("/api/stories/{story_id}/assets/{asset_id}/selected", status_code=204)
    def pick_asset(story_id: int, asset_id: int, body: PickBody):
        s().select_asset(story_id, asset_id, body.selected)

    @app.post("/api/stories/{story_id}/assets/{asset_id}/open-in-edge", status_code=204)
    def open_in_edge(story_id: int, asset_id: int):
        """Open the page of a failed asset in the editor's own Edge window (they answer any human check)."""
        url = s().page_group(story_id, asset_id)[0]["source_url"]
        try:
            browser.open_page(url)
        except edge_capture.EdgeNotOpen as exc:
            raise Conflict(str(exc)) from None

    @app.post("/api/stories/{story_id}/assets/{asset_id}/capture")
    def capture_page(story_id: int, asset_id: int):
        """Screenshot the page as the editor's Edge shows it; fills the page's failed screenshot and quotes."""
        group = s().page_group(story_id, asset_id)
        url = group[0]["source_url"]
        quotes = [r["quote"] for r in group if r["kind"] == "page_quote" and r["quote"]]
        try:
            shots = browser.capture(url, quotes)
        except (edge_capture.EdgeNotOpen, edge_capture.PageNotOpen, edge_capture.StillChecking) as exc:
            raise Conflict(str(exc)) from None
        filled, missing = [], []
        for r in group:
            png = shots.quotes.get(r["quote"]) if r["kind"] == "page_quote" else shots.top
            if not png:
                missing.append(r["id"])
                continue
            path, sha, size = files.save(story_id, [png], "png")
            width, height = png_size(png)
            filled.append(s().fill_failed(story_id, r["id"], path=path, mime="image/png", sha256=sha, size=size,
                                          width=width, height=height, how="captured in the editor's Edge"))
        s().record_capture(story_id, url, filled, missing)
        return {"filled": filled, "not_found": missing}

    @app.post("/api/stories/{story_id}/collect-assets")
    def collect_assets(story_id: int):
        return {"queued": s().collect_assets(story_id)}

    @app.post("/api/stories/{story_id}/assets", status_code=201)
    async def upload_asset(story_id: int, request: Request, filename: str, for_asset: int | None = None):
        """The file is the raw request body (no multipart); its name comes in the query.
        for_asset: the failed asset (e.g. a page behind a bot check) this file stands in for."""
        s().story(story_id)
        if for_asset is not None:
            s().upload_target(story_id, for_asset)
        sent = request.headers.get("content-type", "").split(";")[0].strip().lower()
        mime = sent if sent in UPLOAD_TYPES else (mimetypes.guess_type(filename)[0] or "")
        if mime not in UPLOAD_TYPES:
            raise HTTPException(415, "Upload images (PNG, JPEG, WebP, GIF) or videos (MP4, MOV, WebM).")
        ext = (mimetypes.guess_extension(mime) or ".bin").lstrip(".")
        with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as tmp:
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"Files up to {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
                tmp.write(chunk)
            tmp.seek(0)
            try:
                path, sha, size = files.save(story_id, iter(lambda: tmp.read(1024 * 1024), b""), ext,
                                             limit=MAX_UPLOAD_BYTES)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
        asset_id = s().add_upload(story_id, filename=filename, mime=mime, path=path, sha256=sha, size=size,
                                  for_asset=for_asset)
        return {"id": asset_id, "duplicate": asset_id is None}

    @app.get("/api/published")
    def published():
        return s().published()

    @app.get("/api/board")
    def board():
        return s().board()

    return app
