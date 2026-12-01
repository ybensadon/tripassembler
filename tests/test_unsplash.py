"""Unsplash photo lookups: failures, misses, pings, and curated city heroes. No network."""
import logging
import os
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-unsplash-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
sys.path.insert(0, ROOT)

import city_guides  # noqa: E402
import trip_photos  # noqa: E402
import trip_view  # noqa: E402

KEY = "test-secret-key-123"


def api_result(photo_id="abc123"):
    return {"results": [{
        "id": photo_id,
        "width": 4000,
        "height": 2600,
        "alt_description": "A street",
        "urls": {"raw": f"https://images.unsplash.com/photo-{photo_id}?ixid=AAA&ixlib=rb-4.0.3"},
        "links": {"download_location": f"https://api.unsplash.com/photos/{photo_id}/download?ixid=AAA"},
        "user": {"name": "Su San Lee", "links": {"html": "https://unsplash.com/@blackodc"}},
    }]}


class UnsplashTests(unittest.TestCase):
    def setUp(self):
        self.cache = os.path.join(tempfile.mkdtemp(dir=TMP), "unsplash.sqlite")
        os.environ["UNSPLASH_CACHE"] = self.cache
        os.environ["UNSPLASH_ACCESS_KEY"] = KEY
        self.original_get = trip_photos._get_json
        self.original_download = trip_photos._download_fn
        self.saved_state = dict(trip_photos._state)
        trip_photos._state.update({"paused_until": 0.0, "pinged": set(), "announced": True, "calls": [], "remaining": None})
        self.calls = []
        self.pings = []
        self.responses = []

        def fake_get(url, headers):
            self.calls.append(url)
            if self.responses:
                result = self.responses.pop(0)
            elif "/search/photos" in url:
                result = api_result()
            else:
                photo_id = url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
                result = api_result(photo_id)["results"][0]
            if isinstance(result, Exception):
                raise result
            return result

        def fake_download(url):
            self.pings.append(url)
            return True

        trip_photos._get_json = fake_get
        trip_photos._download_fn = fake_download

    def tearDown(self):
        trip_photos._get_json = self.original_get
        trip_photos._download_fn = self.original_download
        trip_photos._state.clear()
        trip_photos._state.update(self.saved_state)
        os.environ.pop("UNSPLASH_ACCESS_KEY", None)
        os.environ.pop("UNSPLASH_CACHE", None)

    def test_failed_call_is_not_cached_logs_once_without_key_and_pauses(self):
        self.responses = [trip_photos.UnsplashError(403, "0")]
        with self.assertLogs("tripassembler.photos", level=logging.WARNING) as logs:
            self.assertIsNone(trip_photos.search_photo("Nara, Japan"))
            # Paused: no second call while the rate limit resets.
            self.assertIsNone(trip_photos.search_photo("Nara, Japan"))
            self.assertIsNone(trip_photos.search_photo("Osaka, Japan"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("HTTP 403", logs.output[0])
        self.assertIn("remaining 0", logs.output[0])
        self.assertNotIn(KEY, logs.output[0])
        conn = sqlite3.connect(self.cache)
        rows = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        conn.close()
        self.assertEqual(rows, 0)
        # After the pause the same query is tried again and succeeds.
        trip_photos._state["paused_until"] = 0.0
        photo = trip_photos.search_photo("Nara, Japan")
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(trip_photos.usable_photo(photo))
        self.assertIn("ixid=AAA", photo["src"])

    def test_exceptions_and_bad_json_are_failures_not_misses(self):
        self.responses = [TimeoutError("slow")]
        with self.assertLogs("tripassembler.photos", level=logging.WARNING) as logs:
            self.assertIsNone(trip_photos.search_photo("Nara, Japan"))
        self.assertIn("TimeoutError", logs.output[0])
        trip_photos._state["paused_until"] = 0.0
        self.responses = [None]
        with self.assertLogs("tripassembler.photos", level=logging.WARNING):
            self.assertIsNone(trip_photos.search_photo("Nara, Japan"))
        trip_photos._state["paused_until"] = 0.0
        self.assertIsNotNone(trip_photos.search_photo("Nara, Japan"))
        self.assertEqual(len(self.calls), 3)

    def test_real_empty_result_is_a_miss_that_expires_after_24h(self):
        self.responses = [{"results": []}]
        self.assertIsNone(trip_photos.search_photo("Nowhere at all"))
        self.assertIsNone(trip_photos.search_photo("Nowhere at all"))
        self.assertEqual(len(self.calls), 1)
        conn = sqlite3.connect(self.cache)
        conn.execute("UPDATE photos SET stored_at = ?", (time.time() - 25 * 3600,))
        conn.commit()
        conn.close()
        self.assertIsNotNone(trip_photos.search_photo("Nowhere at all"))
        self.assertEqual(len(self.calls), 2)

    def test_misses_written_by_old_code_are_ignored(self):
        conn = trip_photos._connect()
        conn.execute(
            "INSERT INTO photos (query, payload, stored_at) VALUES (?, 'null', ?)",
            ("kyoto, japan", time.time()),
        )
        conn.commit()
        conn.close()
        self.assertIsNotNone(trip_photos.search_photo("Kyoto, Japan"))
        self.assertEqual(len(self.calls), 1)

    def test_download_ping_fires_once_per_photo_and_keeps_key_on_api_host(self):
        photo = trip_photos.search_photo("Nara, Japan")
        self.assertTrue(trip_photos.trigger_download(photo))
        self.assertFalse(trip_photos.trigger_download(photo))
        trip_photos._state["pinged"] = set()  # new process, same disk cache
        self.assertFalse(trip_photos.trigger_download(photo))
        self.assertEqual(len(self.pings), 1)
        self.assertTrue(self.pings[0].startswith("https://api.unsplash.com/photos/abc123/download?ixid=AAA&client_id="))
        bad = dict(photo, photo_id="evil", download_location="https://example.com/download")
        self.assertFalse(trip_photos.trigger_download(bad))
        self.assertEqual(len(self.pings), 1)

    def test_usable_photo_accepts_curated_cdn_urls_only(self):
        item = city_guides.photo("kyoto-street")
        src = city_guides.photo_src(item, width=1600)
        self.assertNotIn("ixid=", src)
        self.assertTrue(trip_photos.usable_photo({"src": src}))
        self.assertFalse(trip_photos.usable_photo({"src": "https://images.unsplash.com/profile-123?w=1600"}))
        self.assertFalse(trip_photos.usable_photo({"src": "https://images.unsplash.com/photo-1624253321171-1be53e12f5f4?w=200"}))
        self.assertFalse(trip_photos.usable_photo({"src": "http://images.unsplash.com/photo-1624253321171-1be53e12f5f4?w=1600"}))

    def test_kyoto_hero_is_the_curated_pick_not_a_search(self):
        assembly = {"title": "Kyoto garden hotels", "location": "Kyoto, Japan", "summary": "Gardens."}
        hero = trip_view.hero_html(assembly, [], {}, [], slug="kyoto-luxury-garden-hotels")
        kyoto = city_guides.photo("kyoto")
        hakone = city_guides.photo("hakone")
        self.assertIn(f"images.unsplash.com/photo-{kyoto['id']}", hero)
        self.assertNotIn(hakone["id"], hero)
        self.assertIn("trip-hero has-photo", hero)
        self.assertIn(kyoto["name"], hero)
        self.assertIn(f"https://unsplash.com/@{kyoto['handle']}?utm_source=tripassembler&amp;utm_medium=referral", hero)
        self.assertIn('https://unsplash.com/?utm_source=tripassembler&amp;utm_medium=referral">Unsplash</a>', hero)
        self.assertFalse(any("search/photos" in url for url in self.calls))
        kyoto_id = trip_photos.photo_id_from_page(kyoto["page"])
        self.assertEqual(kyoto_id, "E_eWwM29wfU")
        self.assertEqual(self.calls, [f"https://api.unsplash.com/photos/{kyoto_id}"])
        self.assertEqual(len(self.pings), 1)
        self.assertTrue(self.pings[0].startswith(
            f"https://api.unsplash.com/photos/{kyoto_id}/download?ixid=AAA&client_id="
        ))
        # A generated Kyoto trip uses the city pick too.
        other = trip_view.hero_html(assembly, [], {}, [], slug="kyoto-two-nights-202612010101-abcd")
        city = city_guides.city_card_photo("kyoto")
        self.assertIn(f"images.unsplash.com/photo-{city['id']}", other)
        city_id = trip_photos.photo_id_from_page(city["page"])
        self.assertEqual(len(self.calls), 2)
        self.assertIn(f"https://api.unsplash.com/photos/{city_id}", self.calls)
        self.assertEqual(len(self.pings), 2)

    def test_curated_hero_works_without_a_key(self):
        os.environ.pop("UNSPLASH_ACCESS_KEY", None)
        hero = trip_view.hero_html({"title": "Paris", "location": "Paris, France"}, [], {}, [], slug="paris-on-foot-marais-pantheon")
        self.assertIn("images.unsplash.com/photo-", hero)
        self.assertIn("utm_source=tripassembler", hero)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.pings, [])

    def test_city_without_curated_photo_searches_unsplash(self):
        hero = trip_view.hero_html({"title": "Nara", "location": "Nara, Japan"}, [], {}, [], slug="nara-deer-park")
        self.assertIn("images.unsplash.com/photo-abc123", hero)
        self.assertIn("ixid=AAA", hero)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("query=Nara%2C+Japan", self.calls[0])

    def test_stops_without_coordinates_do_not_spend_searches(self):
        stop = {"name": "Back to the hotel", "text": "Back to the hotel."}
        self.assertIsNone(trip_view._photo_for(stop, {}, None, "Kyoto"))
        self.assertEqual(self.calls, [])
        placed = {"name": "Kiyomizu-dera", "text": "Kiyomizu-dera early.", "coords": (34.99, 135.78)}
        self.assertIsNotNone(trip_view._photo_for(placed, {}, None, "Kyoto"))
        self.assertEqual(len(self.calls), 1)

    def test_real_http_call_raises_with_status_and_sends_user_agent(self):
        import httpx
        seen = {}

        def handler(request):
            seen["ua"] = request.headers.get("User-Agent", "")
            return httpx.Response(403, headers={"X-Ratelimit-Remaining": "0"}, text="Rate Limit Exceeded")

        real_client = httpx.Client

        def client(**kwargs):
            return real_client(transport=httpx.MockTransport(handler), **kwargs)

        trip_photos.httpx.Client = client
        trip_photos._get_json = self.original_get
        try:
            with self.assertLogs("tripassembler.photos", level=logging.WARNING) as logs:
                self.assertIsNone(trip_photos.search_photo("Nara, Japan"))
        finally:
            trip_photos.httpx.Client = real_client
        self.assertIn("TripAssembler", seen["ua"])
        self.assertIn("HTTP 403", logs.output[0])
        self.assertIn("remaining 0", logs.output[0])
        self.assertNotIn(KEY, "".join(logs.output))

    def test_stop_searches_keep_a_reserve_of_the_hourly_limit(self):
        os.environ["UNSPLASH_HOURLY_LIMIT"] = "20"
        try:
            now = time.time()
            trip_photos._state["calls"] = [now] * (20 - trip_photos.STOP_RESERVE)
            self.assertIsNone(trip_photos.search_photo("Some stop, Nara", reserve=trip_photos.STOP_RESERVE))
            self.assertEqual(self.calls, [])
            self.assertIsNotNone(trip_photos.search_photo("Nara, Japan"))
            self.assertEqual(len(self.calls), 1)
            # Unsplash's own header wins when it is lower than our count.
            trip_photos._state["calls"] = []
            trip_photos._state["remaining"] = (0, time.time())
            self.assertEqual(trip_photos.calls_left(), 0)
            self.assertIsNone(trip_photos.search_photo("Osaka, Japan"))
            self.assertEqual(len(self.calls), 1)
        finally:
            os.environ.pop("UNSPLASH_HOURLY_LIMIT", None)

    def test_budget_window_skips_searches_and_pings_without_caching(self):
        import net_budget
        with net_budget.window(0) as window:
            self.assertIsNone(trip_photos.search_photo("Nara, Japan"))
        self.assertEqual(self.calls, [])
        self.assertIn("unsplash", window.skipped)
        self.assertIsNotNone(trip_photos.search_photo("Nara, Japan"))
        self.assertEqual(len(self.calls), 1)

    def test_refused_ping_logs_status_and_pauses(self):
        photo = trip_photos.search_photo("Nara, Japan")

        def refuse(url):
            raise trip_photos.UnsplashError(403, "0")

        trip_photos._download_fn = refuse
        with self.assertLogs("tripassembler.photos", level=logging.WARNING) as logs:
            self.assertFalse(trip_photos.trigger_download(photo))
        self.assertIn("HTTP 403", logs.output[0])
        self.assertNotIn(KEY, logs.output[0])
        self.assertTrue(trip_photos.paused())

    def test_curated_download_location_is_cached_forever_and_pinged_once(self):
        item = city_guides.photo("kyoto")
        photo_id = trip_photos.photo_id_from_page(item["page"])
        src = city_guides.photo_src(item, width=1600)
        first = trip_photos.curated_photo(item, src, city_guides.photographer_url(item), city_guides.unsplash_url())
        self.assertEqual(first["photo_id"], photo_id)
        self.assertEqual(
            first["download_location"],
            f"https://api.unsplash.com/photos/{photo_id}/download?ixid=AAA",
        )
        self.assertEqual(first["src"], src)
        self.assertEqual(self.calls, [f"https://api.unsplash.com/photos/{photo_id}"])
        self.assertTrue(trip_photos.trigger_download(first))
        self.assertFalse(trip_photos.trigger_download(first))
        # Age the cache row past the 7-day search TTL; the id lookup must stay.
        conn = sqlite3.connect(self.cache)
        conn.execute("UPDATE photos SET stored_at = ?", (time.time() - 30 * 24 * 3600,))
        conn.commit()
        conn.close()
        again = trip_photos.curated_photo(item, src, city_guides.photographer_url(item), city_guides.unsplash_url())
        self.assertEqual(again["download_location"], first["download_location"])
        self.assertEqual(len(self.calls), 1)
        trip_photos._state["pinged"] = set()  # new process, same disk cache
        self.assertFalse(trip_photos.trigger_download(again))
        self.assertEqual(len(self.pings), 1)
        self.assertIn("ixid=AAA", self.pings[0])
        self.assertNotIn(KEY, "".join(self.calls))

    def test_curated_lookup_failure_is_not_cached_and_retries_after_pause(self):
        item = city_guides.photo("kyoto")
        src = city_guides.photo_src(item, width=1600)
        self.responses = [trip_photos.UnsplashError(403, "0")]
        with self.assertLogs("tripassembler.photos", level=logging.WARNING) as logs:
            photo = trip_photos.curated_photo(item, src, city_guides.photographer_url(item), city_guides.unsplash_url())
            again = trip_photos.curated_photo(item, src, city_guides.photographer_url(item), city_guides.unsplash_url())
        self.assertEqual(photo["download_location"], "")
        self.assertEqual(again["download_location"], "")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("HTTP 403", logs.output[0])
        self.assertNotIn(KEY, logs.output[0])
        conn = sqlite3.connect(self.cache)
        rows = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
        conn.close()
        self.assertEqual(rows, 0)
        trip_photos._state["paused_until"] = 0.0
        recovered = trip_photos.curated_photo(item, src, city_guides.photographer_url(item), city_guides.unsplash_url())
        self.assertTrue(recovered["download_location"].startswith("https://api.unsplash.com/"))
        self.assertEqual(len(self.calls), 2)

    def test_curated_lookup_and_ping_respect_budget_and_hourly_limit(self):
        import net_budget
        item = city_guides.photo("kyoto")
        src = city_guides.photo_src(item, width=1600)
        with net_budget.window(0) as window:
            photo = trip_photos.curated_photo(item, src, city_guides.photographer_url(item), city_guides.unsplash_url())
            self.assertFalse(trip_photos.trigger_download(photo))
        self.assertEqual(photo["download_location"], "")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.pings, [])
        self.assertIn("unsplash", window.skipped)
        # No window: lookup and ping run, then both are cached.
        photo = trip_photos.curated_photo(item, src, city_guides.photographer_url(item), city_guides.unsplash_url())
        self.assertTrue(photo["download_location"])
        self.assertTrue(trip_photos.trigger_download(photo))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.pings), 1)
        os.environ["UNSPLASH_HOURLY_LIMIT"] = "20"
        try:
            trip_photos._state["calls"] = [time.time()] * 20
            trip_photos._state["pinged"] = set()
            other = city_guides.photo("paris")
            other_src = city_guides.photo_src(other, width=1600)
            stalled = trip_photos.curated_photo(other, other_src, city_guides.photographer_url(other), city_guides.unsplash_url())
            self.assertEqual(stalled["download_location"], "")
            self.assertEqual(len(self.calls), 1)
            self.assertFalse(trip_photos.trigger_download(dict(photo, photo_id="fresh-id-12", download_location=photo["download_location"])))
            self.assertEqual(len(self.pings), 1)
        finally:
            os.environ.pop("UNSPLASH_HOURLY_LIMIT", None)


if __name__ == "__main__":
    unittest.main()
