from pathlib import Path

from common.text import slugify
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

STATIC = Path(__file__).parent / "static"


class NoteIn(BaseModel):
    title: str
    body: str = ""


def create_app() -> FastAPI:
    app = FastAPI(title="Notes")
    notes: list[dict] = []

    @app.get("/api/notes")
    def list_notes(title: str | None = None) -> list[dict]:
        if title is None:
            return notes
        needle = title.strip().lower()
        return [n for n in notes if needle in n["title"].lower()]

    @app.get("/api/notes/count")
    def count_notes() -> dict:
        return {"count": len(notes)}

    @app.post("/api/notes")
    def create_note(note: NoteIn) -> dict:
        title = note.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="title must not be empty")
        created = {"id": len(notes) + 1, "title": title, "slug": slugify(title), "body": note.body}
        notes.append(created)
        return created

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (STATIC / "index.html").read_text()

    return app


app = create_app()
