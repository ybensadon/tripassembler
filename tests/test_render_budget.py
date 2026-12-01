"""Page views stay fast: slow lookups move to a background warm-up. No network."""
import logging
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-budget-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import net_budget  # noqa: E402
import trip_geo  # noqa: E402


class GeocoderBudgetTests(unittest.TestCase):
    def setUp(self):
        self.cache = os.path.join(tempfile.mkdtemp(dir=TMP), "geo.sqlite")
        os.environ["GEOCODE_CACHE"] = self.cache
        self.calls = []

    def tearDown(self):
        os.environ.pop("GEOCODE_CACHE", None)

    def test_lookups_past_the_budget_are_skipped_not_cached(self):
        def fetch(params):
            self.calls.append(params["q"])
            return [{"lat": "47.5", "lon": "19.05"}]

        geo = trip_geo.NominatimGeocoder(fetch=fetch)
        geo.min_interval = 0.2
        with net_budget.window(0.3) as window:
            found = geo.locate_many(["A, Budapest", "B, Budapest", "C, Budapest", "D, Budapest"])
        self.assertLess(len(self.calls), 4)
        self.assertIn("geocode", window.skipped)
        skipped = [query for query, pair in found.items() if pair is None]
        self.assertTrue(skipped)
        # No window: the skipped ones are looked up now, the rest come from cache.
        before = len(self.calls)
        again = geo.locate_many(["A, Budapest", "B, Budapest", "C, Budapest", "D, Budapest"])
        self.assertTrue(all(again.values()))
        self.assertEqual(len(self.calls) - before, len(skipped))

    def test_failed_lookup_is_not_cached_and_pauses(self):
        def fetch(params):
            self.calls.append(params["q"])
            raise TimeoutError("slow")

        geo = trip_geo.NominatimGeocoder(fetch=fetch)
        geo.min_interval = 0.0
        with self.assertLogs("tripassembler.geo", level=logging.WARNING) as logs:
            found = geo.locate_many(["A, Budapest", "B, Budapest"])
        self.assertEqual(found, {"A, Budapest": None, "B, Budapest": None})
        self.assertEqual(len(self.calls), 1)  # paused after the first failure
        self.assertEqual(len(logs.output), 1)
        self.assertIn("TimeoutError", logs.output[0])
        geo._paused_until = 0.0
        geo._fetch = lambda params: [{"lat": "47.5", "lon": "19.05"}]
        self.assertEqual(geo.locate_many(["A, Budapest"])["A, Budapest"], (47.5, 19.05))


class ServeBudgetTests(unittest.TestCase):
    def test_slow_geocoder_does_not_hold_the_page_and_warms_in_background(self):
        import app
        from fastapi.testclient import TestClient

        lookups = []

        class SlowGeocoder(trip_geo.Geocoder):
            source = "slow"
            cache = {}

            def locate_many(self, queries, bias=None):
                found = {}
                for query in queries or []:
                    if query in self.cache:
                        found[query] = self.cache[query]
                        continue
                    if not net_budget.allowed(0.25):
                        net_budget.skip("geocode")
                        found[query] = None
                        continue
                    time.sleep(0.25)
                    lookups.append(query)
                    self.cache[query] = (47.5, 19.05)
                    found[query] = self.cache[query]
                return found

        import httpx

        original = trip_geo.active_geocoder()
        original_wiki = app.wiki_client
        app.wiki_client = lambda *args, **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})), timeout=3.0
        )
        os.environ["TRIP_RENDER_BUDGET"] = "0.3"
        trip_geo.use_geocoder(SlowGeocoder())
        try:
            with TestClient(app.app) as client:
                started = time.perf_counter()
                response = client.get("/pages/budapest-pet-friendly.html")
                elapsed = time.perf_counter() - started
                self.assertEqual(response.status_code, 200)
                self.assertLess(elapsed, 3.0)
                self.assertIn("trip-hero has-photo", response.text)
                first = len(lookups)
                deadline = time.time() + 30
                while time.time() < deadline and app._warm_tasks:
                    time.sleep(0.1)
                self.assertFalse(app._warm_tasks)
                self.assertGreater(len(lookups), first)
                warmed = len(lookups)
                started = time.perf_counter()
                client.get("/pages/budapest-pet-friendly.html")
                self.assertEqual(len(lookups), warmed)
                self.assertFalse(app._warm_tasks)
        finally:
            app.wiki_client = original_wiki
            trip_geo.use_geocoder(original)
            os.environ.pop("TRIP_RENDER_BUDGET", None)


if __name__ == "__main__":
    unittest.main()
