from fastapi.testclient import TestClient
from notes_api.app import create_app


def client():
    return TestClient(create_app())


def test_new_store_has_no_notes():
    assert client().get("/api/notes").json() == []


def test_create_note_returns_it_with_a_slug():
    c = client()
    created = c.post("/api/notes", json={"title": "Buy Milk", "body": "2 liters"}).json()
    assert created == {"id": 1, "title": "Buy Milk", "slug": "buy-milk", "body": "2 liters"}
    assert c.get("/api/notes").json() == [created]


def test_empty_title_is_refused():
    response = client().post("/api/notes", json={"title": "  ", "body": "x"})
    assert response.status_code == 422


def test_index_page_is_served():
    response = client().get("/")
    assert response.status_code == 200
    assert "<title>Notes</title>" in response.text


def test_count_returns_number_of_notes():
    c = client()
    assert c.get("/api/notes/count").json() == {"count": 0}
    c.post("/api/notes", json={"title": "One"})
    c.post("/api/notes", json={"title": "Two"})
    assert c.get("/api/notes/count").json() == {"count": 2}
