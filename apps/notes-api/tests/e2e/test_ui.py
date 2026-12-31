"""UI tests for the preview. They run on the factory VM against BASE_URL (see tools/factory/preview)."""

import os

from playwright.sync_api import Page, expect

BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000")


def test_add_a_note_shows_it_in_the_list(page: Page):
    page.goto(BASE_URL)
    page.fill("#title", "Buy milk")
    page.fill("#body", "2 liters")
    page.click("button[type=submit]")
    expect(page.locator("#notes li")).to_have_text(["Buy milk: 2 liters"])
    page.screenshot(path="screenshots/add-note.png", full_page=True)


def test_empty_message_shows_then_hides_after_adding_a_note(page: Page):
    # Show the empty page whatever the preview database holds, then let real requests through.
    page.route(
        "**/api/notes",
        lambda route: route.fulfill(json=[]) if route.request.method == "GET" else route.fallback(),
        times=1,
    )
    page.goto(BASE_URL)
    expect(page.locator("#empty")).to_have_text("No notes yet.")
    expect(page.locator("#empty")).to_be_visible()
    page.fill("#title", "First note")
    page.click("button[type=submit]")
    expect(page.locator("#notes li").first).to_be_visible()
    expect(page.locator("#empty")).to_be_hidden()


def test_newest_note_is_first_in_the_list(page: Page):
    page.goto(BASE_URL)
    for title in ("First", "Second"):
        page.fill("#title", title)
        page.click("button[type=submit]")
        expect(page.locator("#notes li", has_text=title)).to_have_count(1)
    expect(page.locator("#notes li").first).to_contain_text("Second")


def test_help_line_is_shown_once_below_the_list(page: Page):
    page.goto(BASE_URL)
    help_line = page.locator("#help")
    expect(help_line).to_have_text("Every note needs a title. The body is optional.")
    expect(page.get_by_text("Every note needs a title. The body is optional.")).to_have_count(1)
    assert help_line.bounding_box()["y"] > page.locator("#notes").bounding_box()["y"]
