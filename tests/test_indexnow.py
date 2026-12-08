"""IndexNow key route, ping helper, and sitemap redirect filtering. No network."""
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-indexnow-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
os.environ.pop("INDEXNOW_ENABLED", None)
os.environ.pop("RENDER", None)
sys.path.insert(0, ROOT)

import indexnow
from sitemap_util import full_sitemap  # noqa: E402


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class FakeClient:
    def __init__(self, status_code=200, exc=None):
        self.status_code = status_code
        self.exc = exc
        self.calls = []
        self.closed = False

    def post(self, url, json=None, headers=None, **kwargs):
        self.calls.append({"url": url, "json": json, "headers": headers})
        if self.exc:
            raise self.exc
        return FakeResponse(self.status_code)

    def close(self):
        self.closed = True


def lisbon_trip():
    return {
        "title": "Lisbon weekend",
        "location": "Lisbon, Portugal",
        "nights": 3,
        "days": [],
        "stays": [],
        "getting_there": {},
        "budget": {},
    }


class IndexNowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls.client = TestClient(app.app)

    def setUp(self):
        os.environ["OPENAI_API_KEY"] = "test-key"
        os.environ.pop("INDEXNOW_ENABLED", None)
        os.environ.pop("RENDER", None)
        app._redirects_cache = None

    def tearDown(self):
        app._redirects_cache = None
        os.environ["OPENAI_API_KEY"] = "test-key"
        os.environ.pop("INDEXNOW_ENABLED", None)
        os.environ.pop("RENDER", None)

    def test_key_file_is_served_as_plain_text(self):
        path = indexnow.KEY_PATH
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/plain"))
        self.assertEqual(response.text, indexnow.key_body())
        self.assertEqual(indexnow.INDEXNOW_KEY, "5ed195cbefcc1f4b155dee2d24681830")
        self.assertEqual(len(indexnow.INDEXNOW_KEY), 32)
        self.assertRegex(indexnow.INDEXNOW_KEY, r"^[0-9a-f]{32}$")

    def test_ping_posts_host_key_and_absolute_urls(self):
        fake = FakeClient()
        result = indexnow.ping(
            [
                "london-central-premier-inns",
                "https://www.tripassembler.com/guides/missing",
                "https://evil.example/pages/nope.html",
                "/destinations/london",
                "https://tripassembler.com/about",
                "london-central-premier-inns",
            ],
            client=fake,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], 200)
        self.assertEqual(len(fake.calls), 1)
        call = fake.calls[0]
        self.assertEqual(call["url"], "https://api.indexnow.org/indexnow")
        payload = call["json"]
        self.assertEqual(payload["host"], "www.tripassembler.com")
        self.assertEqual(payload["key"], indexnow.INDEXNOW_KEY)
        self.assertEqual(
            payload["keyLocation"],
            "https://www.tripassembler.com/" + indexnow.INDEXNOW_KEY + ".txt",
        )
        self.assertEqual(
            payload["urlList"],
            [
                "https://www.tripassembler.com/pages/london-central-premier-inns.html",
                "https://www.tripassembler.com/guides/missing",
                "https://www.tripassembler.com/destinations/london",
                "https://www.tripassembler.com/about",
            ],
        )
        self.assertFalse(fake.closed)

    def test_ping_swallows_network_errors_and_empty_lists(self):
        fake = FakeClient(exc=OSError("no network"))
        result = indexnow.ping(["https://www.tripassembler.com/about"], client=fake)
        self.assertEqual(result, {"ok": False, "reason": "error"})
        self.assertEqual(indexnow.ping([]), {"ok": False, "reason": "no-urls"})
        self.assertEqual(
            indexnow.ping(["https://example.com/x"]),
            {"ok": False, "reason": "no-urls"},
        )

    def test_automatic_pings_stay_off_in_tests(self):
        self.assertFalse(indexnow.is_enabled())
        os.environ["RENDER"] = "true"
        self.assertFalse(indexnow.is_enabled())
        os.environ["INDEXNOW_ENABLED"] = "1"
        self.assertFalse(indexnow.is_enabled())
        os.environ["OPENAI_API_KEY"] = "real-looking-key"
        self.assertTrue(indexnow.is_enabled())
        os.environ["INDEXNOW_ENABLED"] = "0"
        self.assertFalse(indexnow.is_enabled())

    def test_persist_assembly_notifies_public_pages_only(self):
        seen = []

        def fake_notify(slug, public=True):
            seen.append((slug, public))
            return {"ok": True}

        original = indexnow.notify_published
        indexnow.notify_published = fake_notify
        try:
            path = app.persist_assembly(lisbon_trip(), [], slug="indexnow-public-demo")
            app.persist_assembly(
                lisbon_trip(),
                [],
                slug="indexnow-private-demo",
                quality={"tier": "private"},
            )
        finally:
            indexnow.notify_published = original
        self.assertEqual(path, "/pages/indexnow-public-demo.html")
        self.assertEqual(
            seen,
            [("indexnow-public-demo", True), ("indexnow-private-demo", False)],
        )

    def test_sitemap_lists_canonical_urls_not_redirect_sources(self):
        xml = full_sitemap(self.client).text
        locs = re.findall(r"<loc>([^<]+)</loc>", xml)
        self.assertIn(
            "https://www.tripassembler.com/pages/london-central-premier-inns.html",
            locs,
        )
        self.assertNotIn("london-budget-hotels.html", xml)
        self.assertNotIn("london-budget-under-200night.html", xml)
        self.assertEqual(len(locs), len(set(locs)))
        sources = set(app.redirects())
        listed = []
        for loc in locs:
            if "/pages/" in loc and loc.endswith(".html"):
                slug = loc.rsplit("/", 1)[1][:-5]
                listed.append(slug)
                self.assertNotIn(slug, sources, loc)
        self.assertIn("london-central-premier-inns", listed)
        self.assertTrue(all(app.live_page(slug) for slug in listed))

    def test_redirect_source_stays_out_of_sitemap_even_with_a_disk_file(self):
        source = "london-budget-hotels"
        target = "london-central-premier-inns"
        self.assertEqual(app.redirects()[source], target)
        self.assertFalse(app.live_page(source))
        self.assertEqual(app.public_sitemap_slug(source), target)
        os.makedirs(app.PAGES_DIR, exist_ok=True)
        leftover = os.path.join(app.PAGES_DIR, source + ".html")
        with open(leftover, "w", encoding="utf-8") as handle:
            handle.write("<html><title>old alias</title></html>")
        try:
            self.assertTrue(app.disk_page(source))
            self.assertFalse(app.live_page(source))
            self.assertEqual(app.public_sitemap_slug(source), target)
            xml = full_sitemap(self.client).text
            self.assertNotIn("london-budget-hotels.html", xml)
            self.assertIn("london-central-premier-inns.html", xml)
            self.assertEqual(xml.count("london-central-premier-inns.html"), 1)
        finally:
            os.remove(leftover)

    def test_cli_dry_run_prints_payload_without_posting(self):
        fake = FakeClient()
        from io import StringIO
        from contextlib import redirect_stdout

        buf = StringIO()
        with redirect_stdout(buf):
            code = indexnow.main(
                ["--dry-run", "london-central-premier-inns", "https://www.tripassembler.com/about"],
                client=fake,
            )
        self.assertEqual(code, 0)
        self.assertEqual(fake.calls, [])
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["host"], "www.tripassembler.com")
        self.assertEqual(
            payload["urlList"],
            [
                "https://www.tripassembler.com/pages/london-central-premier-inns.html",
                "https://www.tripassembler.com/about",
            ],
        )


if __name__ == "__main__":
    unittest.main()
