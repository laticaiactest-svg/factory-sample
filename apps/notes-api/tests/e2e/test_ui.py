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


def test_newest_note_is_first_in_the_list(page: Page):
    page.goto(BASE_URL)
    for title in ("First", "Second"):
        page.fill("#title", title)
        page.click("button[type=submit]")
        expect(page.locator("#notes li", has_text=title)).to_have_count(1)
    expect(page.locator("#notes li").first).to_contain_text("Second")
