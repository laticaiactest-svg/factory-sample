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
    expect(page.locator("#count")).to_have_text("(1)")
    page.screenshot(path="screenshots/add-note.png", full_page=True)
