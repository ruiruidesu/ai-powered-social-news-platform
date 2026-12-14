"""Routes for the Today, Pick posts, verification/draft and Pipeline screens.

The API only ever logs in as the reviewer role, so it can record decisions,
pick posts and read claims and drafts, but cannot write claims, drafts or publications. Business rules
(which status may follow which, at least one picked post before verification)
live in the database; a refusal comes back as HTTP 409 with its reason.
"""

import mimetypes
import tempfile
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from ..asset_collector import UPLOAD_TYPES, FileStore
from ..db import Conflict, Database, NotFound
from ..db.reviewer import IGNORE_REASONS, SELECT_REASONS, SKIP_REASONS, ReviewerStore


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


class HandleBody(BaseModel):
    handle: str = Field(min_length=1, max_length=15)


class NoteBody(BaseModel):
    note: str | None = Field(default=None, max_length=500)


MAX_UPLOAD_BYTES = 500 * 1024 * 1024


def create_app(store: ReviewerStore | None = None, *, database_url: str | None = None,
               reviewer: str | None = None, daily_budget_usd: float = 5.0, asset_store: FileStore | None = None,
               allowed_origins: tuple[str, ...] = ("http://localhost:3000",
                                                                                 "http://127.0.0.1:3000")) -> FastAPI:
    state: dict[str, ReviewerStore] = {}
    files = asset_store or FileStore()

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

    @app.get("/api/stories/{story_id}/assets")
    def assets(story_id: int):
        return s().assets(story_id)

    @app.get("/api/assets/{asset_id}/file")
    def asset_file(asset_id: int):
        row = s().asset(asset_id)
        path = files.resolve(row["path"])
        if not path.is_file():
            raise NotFound(f"The file of asset {asset_id} is missing on disk.")
        return FileResponse(path, media_type=row["mime"], content_disposition_type="inline",
                            filename=path.name, headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/api/stories/{story_id}/assets", status_code=201)
    async def upload_asset(story_id: int, request: Request, filename: str):
        """The file is the raw request body (no multipart); its name comes in the query."""
        s().story(story_id)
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
        asset_id = s().add_upload(story_id, filename=filename, mime=mime, path=path, sha256=sha, size=size)
        return {"id": asset_id, "duplicate": asset_id is None}

    @app.get("/api/board")
    def board():
        return s().board()

    return app
