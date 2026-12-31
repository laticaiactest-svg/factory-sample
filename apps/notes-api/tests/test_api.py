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


def test_index_page_has_an_empty_message_element():
    text = client().get("/").text
    assert 'id="empty"' in text
    assert "No notes yet." in text
    assert "getElementById('empty').hidden = notes.length > 0" in text


def test_api_lists_oldest_first():
    c = client()
    c.post("/api/notes", json={"title": "First"})
    c.post("/api/notes", json={"title": "Second"})
    assert [n["title"] for n in c.get("/api/notes").json()] == ["First", "Second"]


def test_page_renders_newest_note_first():
    # The page reverses the API list (oldest first) so the newest note is on top.
    assert "notes.slice().reverse()" in client().get("/").text


def test_title_with_nul_byte_is_refused():
    response = client().post("/api/notes", json={"title": "bad\u0000title", "body": "x"})
    assert response.status_code == 422
    assert "NUL" in response.json()["detail"]


def test_body_with_nul_byte_is_refused():
    response = client().post("/api/notes", json={"title": "ok", "body": "x\u0000"})
    assert response.status_code == 422


def _warnings(caplog):
    return [r for r in caplog.records if r.name == "notes_api" and r.levelname == "WARNING"]


def test_rejected_note_logs_status_and_reason_without_content(caplog):
    caplog.set_level("INFO")
    response = client().post("/api/notes", json={"title": "x\x00secret-title", "body": "secret-body"})
    assert response.status_code == 422
    (record,) = _warnings(caplog)
    assert record.status == 422
    assert "NUL" in record.reason
    assert "secret" not in caplog.text


def test_empty_title_and_invalid_payload_each_log_one_warning(caplog):
    caplog.set_level("INFO")
    c = client()
    c.post("/api/notes", json={"title": " ", "body": "secret-body"})
    c.post("/api/notes", json={"body": "secret-body"})
    records = _warnings(caplog)
    assert [r.status for r in records] == [422, 422]
    assert "title" in records[1].reason
    assert "secret" not in caplog.text


def test_normal_note_logs_no_warning(caplog):
    caplog.set_level("INFO")
    assert client().post("/api/notes", json={"title": "Fine"}).status_code == 200
    assert _warnings(caplog) == []


def test_index_page_has_one_help_line_below_the_list():
    text = client().get("/").text
    assert text.count("Every note needs a title. The body is optional.") == 1
    assert text.index('id="notes"') < text.index("Every note needs a title. The body is optional.")


def test_latest_returns_the_newest_note():
    c = client()
    c.post("/api/notes", json={"title": "A"})
    b = c.post("/api/notes", json={"title": "B"}).json()
    response = c.get("/api/notes/latest")
    assert response.status_code == 200
    assert response.json() == b == c.get("/api/notes").json()[-1]


def test_latest_without_notes_is_404():
    response = client().get("/api/notes/latest")
    assert response.status_code == 404
    assert response.json() == {"detail": "no notes"}


# Stable: no clock, no randomness, no shared state (each test builds its own in-memory app).
def test_latest_for_a_note_with_an_attachment_has_the_same_fields_as_the_list():
    c = client()
    c.post("/api/notes", json={"title": "A"})
    note_id = c.post("/api/notes", json={"title": "B"}).json()["id"]
    c.put(f"/api/notes/{note_id}/attachment", content=b"data", headers={"content-type": "text/plain"})
    latest = c.get("/api/notes/latest")
    assert latest.status_code == 200
    assert latest.json() == c.get("/api/notes").json()[-1]
    assert latest.json()["id"] == note_id
