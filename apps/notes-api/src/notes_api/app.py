import logging
import os
import time
from pathlib import Path

from common.text import slugify
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from notes_api.files import MemoryFiles
from notes_api.store import MemoryStore, from_env

STATIC = Path(__file__).parent / "static"
logger = logging.getLogger("notes_api")
LONG_NOTE_WORDS = 37  # a note is long when its body has more words than this


class NoteIn(BaseModel):
    title: str
    body: str = ""


def create_app(store=None, files=None) -> FastAPI:
    """Without arguments, the app keeps everything in memory (tests). `app` below reads the environment."""
    store = store if store is not None else MemoryStore()
    files = files if files is not None else MemoryFiles()
    app = FastAPI(title="Notes")

    def _log_rejection(request: Request, status: int, reason: str) -> None:
        if request.method == "POST" and request.url.path == "/api/notes":
            logger.warning("note rejected", extra={"status": status, "reason": reason})

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        if 400 <= exc.status_code < 500:
            _log_rejection(request, exc.status_code, str(exc.detail))
        return await http_exception_handler(request, exc)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        # Only field names and messages: the error's `input` would hold note text.
        reason = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        _log_rejection(request, 422, reason)
        return await request_validation_exception_handler(request, exc)

    @app.get("/health")
    def health() -> JSONResponse:
        result, ok = {}, True
        for name, backend in (("db", store), ("files", files)):
            try:
                backend.ping()
                result[name] = "ok"
            except Exception as e:  # noqa: BLE001 - health reports any failure
                result[name], ok = f"error: {e}", False
        return JSONResponse(result, status_code=200 if ok else 503)

    @app.get("/api/notes")
    def list_notes(title: str | None = None) -> list[dict]:
        return store.list(None if title is None else title.strip())

    @app.get("/api/notes/count")
    def count_notes(long: bool = False) -> dict:
        if long:
            return {"count": sum(1 for n in store.list() if len(n["body"].split()) > LONG_NOTE_WORDS)}
        return {"count": store.count()}

    @app.post("/api/notes")
    def create_note(note: NoteIn) -> dict:
        title = note.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="title must not be empty")
        if "\x00" in title or "\x00" in note.body:
            raise HTTPException(status_code=422, detail="title and body must not contain NUL characters")
        return store.add(title, slugify(title), note.body)

    def _note_or_404(note_id: int) -> dict:
        note = store.get(note_id)
        if note is None:
            raise HTTPException(status_code=404, detail="no such note")
        return note

    @app.put("/api/notes/{note_id}/attachment", status_code=204)
    async def put_attachment(note_id: int, request: Request) -> Response:
        _note_or_404(note_id)
        files.put(
            str(note_id),
            await request.body(),
            request.headers.get("content-type", "application/octet-stream"),
        )
        return Response(status_code=204)

    @app.get("/api/notes/{note_id}/attachment")
    def get_attachment(note_id: int) -> Response:
        _note_or_404(note_id)
        found = files.get(str(note_id))
        if found is None:
            raise HTTPException(status_code=404, detail="no attachment")
        data, content_type = found
        return Response(content=data, media_type=content_type)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (STATIC / "index.html").read_text()

    return app


def prepare(store, files, attempts: int = 30, sleep=time.sleep) -> None:
    """Create the table and the bucket. The backends may still be starting, so wait for them."""
    for attempt in range(1, attempts + 1):
        try:
            if hasattr(store, "migrate"):
                store.migrate()
            files.ensure_bucket()
            return
        except Exception:
            if attempt == attempts:
                raise
            sleep(2)


def app_from_env() -> FastAPI:
    store, files = from_env(os.environ)
    prepare(store, files)
    return create_app(store, files)


app = app_from_env()
