"""Where notes live: in memory (tests, local runs) or in Postgres (preview and prod).

Both stores have the same methods, so the app does not know which one it has.
"""

import re
from collections.abc import Mapping

from notes_api.files import MemoryFiles, S3Files


class MemoryStore:
    def __init__(self) -> None:
        self.notes: list[dict] = []

    def ping(self) -> None:
        pass

    def add(self, title: str, slug: str, body: str) -> dict:
        note = {"id": len(self.notes) + 1, "title": title, "slug": slug, "body": body}
        self.notes.append(note)
        return note

    def get(self, note_id: int) -> dict | None:
        return next((n for n in self.notes if n["id"] == note_id), None)

    def list(self, title_contains: str | None = None) -> list[dict]:
        if title_contains is None:
            return list(self.notes)
        return [n for n in self.notes if title_contains.lower() in n["title"].lower()]

    def count(self) -> int:
        return len(self.notes)


class PostgresStore:
    """One connection per call: simple, and enough for a sample. It connects only when used."""

    def __init__(self, url: str, table: str = "notes") -> None:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", table):
            raise ValueError(f"bad table name {table!r}")
        self.url, self.table = url, table

    def _run(self, sql: str, params: tuple = (), fetch: str = "") -> object:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(self.url, row_factory=dict_row, connect_timeout=5) as conn:
            cur = conn.execute(sql.format(t=self.table), params)
            if fetch == "one":
                return cur.fetchone()
            if fetch == "all":
                return cur.fetchall()
            return None

    def migrate(self) -> None:
        self._run(
            "CREATE TABLE IF NOT EXISTS {t} ("
            "id serial PRIMARY KEY, title text NOT NULL, slug text NOT NULL, body text NOT NULL DEFAULT '')"
        )

    def drop(self) -> None:
        self._run("DROP TABLE IF EXISTS {t}")

    def ping(self) -> None:
        self._run("SELECT 1", fetch="one")

    def add(self, title: str, slug: str, body: str) -> dict:
        return self._run(
            "INSERT INTO {t} (title, slug, body) VALUES (%s, %s, %s) RETURNING id, title, slug, body",
            (title, slug, body),
            fetch="one",
        )

    def get(self, note_id: int) -> dict | None:
        return self._run("SELECT id, title, slug, body FROM {t} WHERE id = %s", (note_id,), fetch="one")

    def list(self, title_contains: str | None = None) -> list[dict]:
        if title_contains is None:
            return self._run("SELECT id, title, slug, body FROM {t} ORDER BY id", fetch="all")
        return self._run(
            "SELECT id, title, slug, body FROM {t} WHERE title ILIKE %s ORDER BY id",
            ("%" + title_contains.replace("%", r"\%").replace("_", r"\_") + "%",),
            fetch="all",
        )

    def count(self) -> int:
        return self._run("SELECT count(*) AS n FROM {t}", fetch="one")["n"]


def from_env(env: Mapping[str, str]):
    """Postgres and S3 when the environment names them; memory otherwise. Nothing connects here."""
    store = PostgresStore(env["DATABASE_URL"]) if env.get("DATABASE_URL") else MemoryStore()
    if env.get("S3_ENDPOINT_URL"):
        files = S3Files(
            env["S3_ENDPOINT_URL"],
            bucket=env.get("S3_BUCKET", "notes"),
            access_key=env.get("S3_ACCESS_KEY", ""),
            secret_key=env.get("S3_SECRET_KEY", ""),
        )
    else:
        files = MemoryFiles()
    return store, files
