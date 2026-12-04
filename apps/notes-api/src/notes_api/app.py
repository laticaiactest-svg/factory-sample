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
    last_id = 0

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
        nonlocal last_id
        title = note.title.strip()
        if not title:
            raise HTTPException(status_code=422, detail="title must not be empty")
        last_id += 1
        created = {"id": last_id, "title": title, "slug": slugify(title), "body": note.body}
        notes.append(created)
        return created

    @app.delete("/api/notes/{note_id}", status_code=204)
    def delete_note(note_id: int) -> None:
        for i, n in enumerate(notes):
            if n["id"] == note_id:
                del notes[i]
                return
        raise HTTPException(status_code=404, detail="note not found")

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (STATIC / "index.html").read_text()

    return app


app = create_app()
