import os
import unittest

from playwright.sync_api import sync_playwright


BASE_URL = os.getenv("VOICE_HQ_BASE_URL", "http://127.0.0.1:10000").rstrip("/")


class VoiceHQBrowserSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()
        cls.page = cls.browser.new_page(viewport={"width": 390, "height": 844})

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def test_homepage_loads_on_mobile_viewport(self):
        response = self.page.goto(BASE_URL, wait_until="domcontentloaded")
        self.assertIsNotNone(response)
        self.assertEqual(response.status, 200)
        self.assertEqual(self.page.title(), "Voice HQ")
        self.assertTrue(self.page.get_by_role("heading", name="Voice HQ").is_visible())
        self.assertTrue(self.page.locator("#authPanel").is_visible())
        self.assertTrue(self.page.get_by_role("button", name="Sign in").is_visible())
        self.assertTrue(self.page.get_by_role("button", name="Create account").is_visible())
        self.assertEqual(
            self.page.evaluate("document.documentElement.scrollWidth"),
            self.page.evaluate("window.innerWidth"),
            "Homepage should not overflow horizontally on a mobile viewport",
        )

    def test_health_endpoint_is_healthy(self):
        response = self.page.request.get(f"{BASE_URL}/api/health")
        self.assertEqual(response.status, 200)
        payload = response.json()
        self.assertTrue(payload.get("ok"), payload)
        self.assertEqual(payload.get("service"), "Voice HQ")

    def test_web_app_manifest_is_served(self):
        response = self.page.request.get(f"{BASE_URL}/static/manifest.webmanifest")
        self.assertEqual(response.status, 200)
        manifest = response.json()
        self.assertTrue(manifest.get("name") or manifest.get("short_name"))


if __name__ == "__main__":
    unittest.main()
