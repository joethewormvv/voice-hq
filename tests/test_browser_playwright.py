"""Real-browser smoke test for the Voice HQ sign-up flow."""
import os
import uuid

from playwright.sync_api import sync_playwright, expect


BASE_URL = os.getenv("PLAYWRIGHT_BASE_URL", "http://127.0.0.1:8765")


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1365, "height": 900})
        page.goto(BASE_URL, wait_until="networkidle")
        expect(page).to_have_title("Voice HQ")
        expect(page.locator("#authPanel")).to_be_visible()

        email = f"playwright-{uuid.uuid4().hex}@example.com"
        page.locator("#authEmail").fill(email)
        page.locator("#authPassword").fill("Playwright-test-123!")
        page.locator("#registerButton").click()

        expect(page.locator("#dashboard")).to_be_visible(timeout=15000)
        expect(page.get_by_role("heading", name="Agent setup")).to_be_visible()
        expect(page.get_by_role("heading", name="Live voice test")).to_be_visible()
        browser.close()


if __name__ == "__main__":
    main()
