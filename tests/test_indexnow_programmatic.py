"""IndexNow for programmatic pages: boot-time diff against a saved snapshot. No network."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-indexnow-pg-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
os.environ.pop("INDEXNOW_ENABLED", None)
os.environ.pop("RENDER", None)
sys.path.insert(0, ROOT)

import indexnow  # noqa: E402

BASE = "https://www.tripassembler.com"


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class FakeClient:
    def __init__(self, status_code=200, exc=None):
        self.status_code = status_code
        self.exc = exc
        self.calls = []

    def post(self, url, json=None, headers=None, **kwargs):
        self.calls.append({"url": url, "json": json})
        if self.exc:
            raise self.exc
        return FakeResponse(self.status_code)


def posted(client):
    urls = []
    for call in client.calls:
        urls.extend(call["json"]["urlList"])
    return urls


class ProgrammaticMapTests(unittest.TestCase):
    def test_map_uses_only_programmatic_sitemap_groups(self):
        import app
        from fastapi.testclient import TestClient

        groups = app.sitemap_groups()
        current = indexnow.programmatic_url_map(groups)
        self.assertGreater(len(current), 1000)
        prefixes = ("/best-places", "/between", "/where-to-stay", "/places")
        for url in current:
            self.assertTrue(url.startswith(BASE))
            self.assertTrue(url[len(BASE):].startswith(prefixes), url)
        self.assertNotIn(BASE + "/", current)
        self.assertFalse(any("/pages/" in url or "/destinations" in url for url in current))
        for hub in ("/best-places", "/between", "/where-to-stay", "/places"):
            self.assertIn(BASE + hub, current)
        # Every mapped URL is in the sitemap, answers 200 and is indexable and canonical.
        sitemap = set()
        for name in ("best-places", "between", "where-to-stay", "places", "hubs"):
            sitemap.update(item["loc"] for item in groups.get(name) or [])
        self.assertTrue(set(current) <= sitemap)
        client = TestClient(app.app)
        for url in list(current)[:40] + [u for u in current if "/page/" in u][:5]:
            response = client.get(url[len(BASE):], follow_redirects=False)
            self.assertEqual(response.status_code, 200, url)
            self.assertNotIn("noindex", response.headers.get("x-robots-tag", ""), url)
            self.assertNotRegex(response.text, r'<meta name="robots" content="[^"]*noindex', url)
            self.assertIn(f'<link rel="canonical" href="{url}"', response.text, url)

    def test_redirect_sources_are_not_mapped(self):
        import programmatic

        current = indexnow.programmatic_url_map(__import__("app").sitemap_groups())
        redirects = programmatic.programmatic_redirects()
        for source in redirects:
            self.assertNotIn(BASE + source if source.startswith("/") else f"{BASE}/{source}", current)


class ProgrammaticDiffTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="indexnow-snap-")
        self.path = indexnow.snapshot_path(self.dir)
        self.a = BASE + "/best-places/albania-for-beaches"
        self.b = BASE + "/between/gdansk-and-warsaw"
        self.c = BASE + "/places/berat"

    def test_first_run_records_baseline_without_pinging(self):
        fake = FakeClient()
        result = indexnow.notify_programmatic_changes({self.a: "2026-12-08", self.b: "2026-12-09"},
                                                      self.path, client=fake, enabled=True)
        self.assertEqual(result["reason"], "baseline")
        self.assertEqual(fake.calls, [])
        self.assertEqual(indexnow.load_snapshot(self.path), {self.a: "2026-12-08", self.b: "2026-12-09"})

    def test_new_and_updated_urls_are_pinged_once(self):
        indexnow.save_snapshot(self.path, {self.a: "2026-12-08", self.b: "2026-12-09"})
        fake = FakeClient(200)
        current = {self.a: "2026-12-08", self.b: "2026-12-14", self.c: "2026-12-14"}
        result = indexnow.notify_programmatic_changes(current, self.path, client=fake, enabled=True)
        self.assertTrue(result["ok"])
        self.assertEqual(sorted(posted(fake)), sorted([self.b, self.c]))
        self.assertEqual(fake.calls[0]["url"], indexnow.ENDPOINT)
        self.assertEqual(indexnow.load_snapshot(self.path), current)
        again = FakeClient()
        result = indexnow.notify_programmatic_changes(current, self.path, client=again, enabled=True)
        self.assertEqual(result["reason"], "unchanged")
        self.assertEqual(again.calls, [])

    def test_removed_urls_are_not_pinged(self):
        indexnow.save_snapshot(self.path, {self.a: "2026-12-08", self.b: "2026-12-09"})
        fake = FakeClient()
        result = indexnow.notify_programmatic_changes({self.a: "2026-12-08"}, self.path, client=fake, enabled=True)
        self.assertEqual(result["reason"], "unchanged")
        self.assertEqual(fake.calls, [])
        self.assertEqual(indexnow.load_snapshot(self.path), {self.a: "2026-12-08"})

    def test_failed_ping_keeps_snapshot_for_retry(self):
        before = {self.a: "2026-12-08"}
        indexnow.save_snapshot(self.path, before)
        fake = FakeClient(500)
        with self.assertLogs(indexnow.log, level="WARNING"):
            result = indexnow.notify_programmatic_changes({self.a: "2026-12-17"}, self.path, client=fake, enabled=True)
        self.assertFalse(result["ok"])
        self.assertEqual(indexnow.load_snapshot(self.path), before)
        retry = FakeClient(202)
        result = indexnow.notify_programmatic_changes({self.a: "2026-12-17"}, self.path, client=retry, enabled=True)
        self.assertTrue(result["ok"])
        self.assertEqual(posted(retry), [self.a])

    def test_network_error_never_raises(self):
        indexnow.save_snapshot(self.path, {self.a: "2026-12-08"})
        fake = FakeClient(exc=OSError("offline"))
        with self.assertLogs(indexnow.log, level="ERROR"):
            result = indexnow.notify_programmatic_changes({self.a: "2026-12-17"}, self.path, client=fake, enabled=True)
        self.assertFalse(result["ok"])

    def test_disabled_does_nothing(self):
        fake = FakeClient()
        result = indexnow.notify_programmatic_changes({self.a: "2026-12-08"}, self.path, client=fake, enabled=False)
        self.assertEqual(result["reason"], "disabled")
        self.assertEqual(fake.calls, [])
        self.assertFalse(os.path.exists(self.path))

    def test_tests_and_local_dev_never_start_the_background_check(self):
        with mock.patch.object(indexnow.threading, "Thread") as thread:
            # Unit tests set OPENAI_API_KEY=test-key.
            self.assertEqual(indexnow.start_programmatic_notify(lambda: {}, self.path), "disabled")
            with mock.patch.dict(os.environ, {"RENDER": "true", "INDEXNOW_ENABLED": "0"}):
                self.assertFalse(indexnow.is_enabled())
                self.assertEqual(indexnow.start_programmatic_notify(lambda: {}, self.path), "disabled")
            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "", "RENDER": "", "INDEXNOW_ENABLED": ""}):
                self.assertEqual(indexnow.start_programmatic_notify(lambda: {}, self.path), "disabled")
            thread.assert_not_called()
        self.assertFalse(os.path.exists(self.path))

    def test_enabled_starts_a_daemon_thread(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "", "RENDER": "true", "INDEXNOW_ENABLED": ""}):
            with mock.patch.object(indexnow.threading, "Thread") as thread:
                self.assertEqual(indexnow.start_programmatic_notify(lambda: {}, self.path), "started")
                thread.assert_called_once()
                self.assertTrue(thread.call_args.kwargs.get("daemon"))
                thread.return_value.start.assert_called_once()

    def test_startup_does_not_wait_for_indexnow(self):
        import time
        import app
        from fastapi.testclient import TestClient

        with mock.patch.object(indexnow, "start_programmatic_notify", return_value="disabled") as start:
            began = time.monotonic()
            with TestClient(app.app) as client:
                self.assertEqual(client.get("/healthz").status_code, 200)
            self.assertLess(time.monotonic() - began, 30)
            start.assert_called_once()
            self.assertEqual(start.call_args.args[1], indexnow.snapshot_path(app.PAGES_DIR))


if __name__ == "__main__":
    unittest.main()
