"""The app's storage: notes in a store (memory or Postgres), attachments in a file store (memory or S3)."""

import os
import uuid

import pytest
from fastapi.testclient import TestClient
from notes_api.app import create_app
from notes_api.files import MemoryFiles, S3Files
from notes_api.store import MemoryStore, PostgresStore, from_env


class BrokenStore(MemoryStore):
    def ping(self) -> None:
        raise RuntimeError("connection refused")


def test_health_reports_both_backends_ok():
    response = TestClient(create_app()).get("/health")
    assert response.status_code == 200
    assert response.json() == {"db": "ok", "files": "ok"}


def test_health_is_503_when_the_database_is_down():
    response = TestClient(create_app(store=BrokenStore())).get("/health")
    assert response.status_code == 503
    assert response.json()["db"] == "error: connection refused"


def _with_note():
    c = TestClient(create_app())
    note = c.post("/api/notes", json={"title": "Scan"}).json()
    return c, note["id"]


def test_attachment_round_trip_keeps_bytes_and_type():
    c, note_id = _with_note()
    put = c.put(
        f"/api/notes/{note_id}/attachment", content=b"%PDF-1", headers={"content-type": "application/pdf"}
    )
    assert put.status_code == 204
    got = c.get(f"/api/notes/{note_id}/attachment")
    assert got.content == b"%PDF-1"
    assert got.headers["content-type"] == "application/pdf"


def test_missing_attachment_is_404():
    c, note_id = _with_note()
    assert c.get(f"/api/notes/{note_id}/attachment").status_code == 404


def test_attachment_for_an_unknown_note_is_404():
    c = TestClient(create_app())
    assert c.put("/api/notes/99/attachment", content=b"x").status_code == 404


def test_from_env_without_settings_uses_memory():
    store, files = from_env({})
    assert isinstance(store, MemoryStore) and isinstance(files, MemoryFiles)


def test_from_env_with_settings_uses_postgres_and_s3_without_connecting():
    env = {
        "DATABASE_URL": "postgresql://u:p@db:5432/notes",
        "S3_ENDPOINT_URL": "http://s3:7070",
        "S3_BUCKET": "notes",
    }
    store, files = from_env(env)
    assert isinstance(store, PostgresStore) and isinstance(files, S3Files)


# --- Integration: real engines. CI starts them; elsewhere these skip. ---

PG = os.environ.get("TEST_DATABASE_URL")
S3 = os.environ.get("TEST_S3_ENDPOINT_URL")


@pytest.mark.skipif(not PG, reason="TEST_DATABASE_URL is not set")
def test_postgres_store_behaves_like_the_memory_store():
    store = PostgresStore(PG, table=f"notes_{uuid.uuid4().hex[:8]}")
    store.migrate()
    store.ping()
    c = TestClient(create_app(store=store))
    a = c.post("/api/notes", json={"title": "Buy milk", "body": "2 liters"}).json()
    c.post("/api/notes", json={"title": "Call mom"})
    assert a["slug"] == "buy-milk" and a["body"] == "2 liters"
    assert [n["title"] for n in c.get("/api/notes", params={"title": "MILK"}).json()] == ["Buy milk"]
    assert c.get("/api/notes/count").json() == {"count": 2}
    store.drop()


@pytest.mark.skipif(not S3, reason="TEST_S3_ENDPOINT_URL is not set")
def test_s3_files_round_trip_on_a_real_s3_api():
    files = S3Files(
        S3,
        bucket=f"notes-{uuid.uuid4().hex[:8]}",
        access_key=os.environ.get("TEST_S3_ACCESS_KEY", "testkey"),
        secret_key=os.environ.get("TEST_S3_SECRET_KEY", "testsecret"),
    )
    files.ensure_bucket()
    files.ensure_bucket()  # a second call is harmless
    files.ping()
    files.put("1", b"hello", "text/plain")
    assert files.get("1") == (b"hello", "text/plain")
    assert files.get("2") is None


class SlowStore(MemoryStore):
    """Fails twice, like a Postgres pod that is still starting."""

    def __init__(self):
        super().__init__()
        self.calls = 0

    def migrate(self):
        self.calls += 1
        if self.calls < 3:
            raise ConnectionError("not ready")


def test_prepare_waits_for_a_starting_database():
    from notes_api.app import prepare

    store, naps = SlowStore(), []
    prepare(store, MemoryFiles(), attempts=5, sleep=naps.append)
    assert store.calls == 3 and len(naps) == 2


def test_prepare_gives_up_after_the_last_attempt():
    from notes_api.app import prepare

    with pytest.raises(ConnectionError):
        prepare(SlowStore(), MemoryFiles(), attempts=2, sleep=lambda _: None)
