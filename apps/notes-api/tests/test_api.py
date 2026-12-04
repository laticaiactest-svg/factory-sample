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


def _two_notes():
    c = client()
    c.post("/api/notes", json={"title": "Buy milk"})
    c.post("/api/notes", json={"title": "Call mom"})
    return c


def test_filter_notes_by_title():
    titles = [n["title"] for n in _two_notes().get("/api/notes", params={"title": "milk"}).json()]
    assert titles == ["Buy milk"]


def test_filter_is_case_insensitive():
    titles = [n["title"] for n in _two_notes().get("/api/notes", params={"title": "MILK"}).json()]
    assert titles == ["Buy milk"]


def test_list_without_title_returns_all_notes():
    titles = [n["title"] for n in _two_notes().get("/api/notes").json()]
    assert titles == ["Buy milk", "Call mom"]


def test_filter_trims_spaces_around_title():
    titles = [n["title"] for n in _two_notes().get("/api/notes", params={"title": " milk "}).json()]
    assert titles == ["Buy milk"]


def test_delete_note_removes_it():
    c = client()
    c.post("/api/notes", json={"title": "A"})
    response = c.delete("/api/notes/1")
    assert response.status_code == 204
    assert c.get("/api/notes").json() == []


def test_delete_missing_note_is_404():
    assert client().delete("/api/notes/9").status_code == 404


def test_ids_are_not_reused_after_delete():
    c = client()
    c.post("/api/notes", json={"title": "A"})
    c.post("/api/notes", json={"title": "B"})
    c.delete("/api/notes/1")
    assert c.post("/api/notes", json={"title": "C"}).json()["id"] == 3
