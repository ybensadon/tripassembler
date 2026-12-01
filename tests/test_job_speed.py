"""New trips finish sooner: streamed generation, parallel enrichment, map pins in the background. No network."""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-speed-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
sys.path.insert(0, ROOT)

import httpx  # noqa: E402

import net_budget  # noqa: E402,F401
import trip_geo  # noqa: E402


def _app():
    """Import app on first use so other test modules can set its paths first."""
    import app

    return app


class _Delta:
    def __init__(self, content):
        self.content = content


class _StreamChoice:
    def __init__(self, content):
        self.delta = _Delta(content)


class _Chunk:
    def __init__(self, content):
        self.choices = [_StreamChoice(content)]


class FakeStream:
    def __init__(self, pieces, pause=0.0):
        self.pieces = list(pieces)
        self.pause = pause
        self.closed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for piece in self.pieces:
            if self.pause:
                await asyncio.sleep(self.pause)
            yield _Chunk(piece)

    async def close(self):
        self.closed = True


class StreamingClient:
    def __init__(self, stream):
        self.calls = []
        self.stream = stream
        outer = self

        class Completions:
            async def create(inner, **kwargs):
                outer.calls.append(kwargs)
                return outer.stream

        class Chat:
            completions = Completions()

        self.chat = Chat()


def _empty_wiki(*args, **kwargs):
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})), timeout=3.0
    )


class GenerationStreamTests(unittest.TestCase):
    def setUp(self):
        app = _app()
        self.original = app.client

    def tearDown(self):
        app = _app()
        app.client = self.original

    def test_streamed_answer_is_joined_and_parsed(self):
        app = _app()
        text = json.dumps({"title": "Lisbon walk", "location": "Lisbon, Portugal"})
        stream = FakeStream([text[:10], text[10:25], text[25:]])
        app.client = StreamingClient(stream)
        assembly = asyncio.run(app.generate_assembly("Where: Lisbon"))
        self.assertEqual(assembly["title"], "Lisbon walk")
        call = app.client.calls[0]
        self.assertTrue(call["stream"])
        # The timeout is an idle limit between chunks, not a cap on the whole answer.
        self.assertEqual(call["timeout"], app.LLM_IDLE_TIMEOUT_SECONDS)
        self.assertTrue(stream.closed)

    def test_whole_generation_still_has_a_deadline(self):
        app = _app()
        app.client = StreamingClient(FakeStream(["{", "}"], pause=0.5))
        saved = app.LLM_DEADLINE_SECONDS
        app.LLM_DEADLINE_SECONDS = 0.2
        try:
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(app.generate_assembly("Where: Lisbon"))
        finally:
            app.LLM_DEADLINE_SECONDS = saved

    def test_client_does_not_regenerate_twice(self):
        app = _app()
        self.assertLessEqual(app.LLM_MAX_RETRIES, 1)

    def test_prompt_no_longer_asks_for_duplicate_activities(self):
        app = _app()
        self.assertIn('"morning"', app.PROMPT)
        self.assertNotIn('"activities"', app.PROMPT)
        self.assertNotIn('"activity_urls"', app.PROMPT)


class EnrichmentTests(unittest.TestCase):
    def test_photos_coordinates_and_hotels_run_together(self):
        app = _app()
        saved = (app.attach_images, app.attach_coordinates, app.attach_hotel_images)

        async def slow(*args, **kwargs):
            await asyncio.sleep(0.4)

        app.attach_images = app.attach_coordinates = app.attach_hotel_images = slow
        try:
            started = time.perf_counter()
            skipped = asyncio.run(app.enrich_new_trip({"hotels": []}, [], "x"))
            elapsed = time.perf_counter() - started
        finally:
            app.attach_images, app.attach_coordinates, app.attach_hotel_images = saved
        self.assertFalse(skipped)
        self.assertLess(elapsed, 1.0)

    def test_one_failing_step_does_not_fail_the_trip(self):
        app = _app()
        saved = app.attach_hotel_images

        async def boom(*args, **kwargs):
            raise RuntimeError("hotel site down")

        app.attach_hotel_images = boom
        original_wiki = app.wiki_client
        app.wiki_client = _empty_wiki
        try:
            asyncio.run(app.enrich_new_trip({"hotels": [], "location": "Lisbon, Portugal"}, [], "x"))
        finally:
            app.attach_hotel_images = saved
            app.wiki_client = original_wiki

    def test_slow_geocoder_finishes_after_the_page_is_up(self):
        app = _app()
        lookups = []

        def fetch(params):
            lookups.append(params["q"])
            return [{"lat": "38.71", "lon": "-9.14"}]

        cache = os.path.join(tempfile.mkdtemp(dir=TMP), "geo.sqlite")
        os.environ["GEOCODE_CACHE"] = cache
        os.environ["TRIP_JOB_GEOCODE_BUDGET"] = "0.5"
        geo = trip_geo.NominatimGeocoder(fetch=fetch)
        geo.min_interval = 0.3
        original_geo = trip_geo.active_geocoder()
        original_wiki = app.wiki_client
        saved_fetch = app.FETCH_HOTEL_IMAGES
        trip_geo.use_geocoder(geo)
        app.wiki_client = _empty_wiki
        app.FETCH_HOTEL_IMAGES = False
        assembly = {
            "title": "Walkable Lisbon",
            "location": "Lisbon, Portugal",
            "hotels": [{"name": f"Hotel Number {n}", "area": "Baixa"} for n in range(3)],
            "map_places": [
                {"name": name, "city": "Lisbon", "country": "Portugal"}
                for name in ("Alfama Lookout", "Baixa Arch", "Chiado Square")
            ],
        }
        records = app.route_records(
            assembly, app._clean_records(assembly["map_places"], assembly["location"])
        )
        slug = "walkable-lisbon-speed-test"
        try:
            started = time.perf_counter()
            skipped = asyncio.run(app.enrich_new_trip(assembly, records, slug))
            elapsed = time.perf_counter() - started
            self.assertTrue(skipped)
            self.assertLess(elapsed, 2.0)
            first = len(lookups)
            self.assertLess(first, 6)
            app.persist_assembly(assembly, records, slug=slug)
            path = os.path.join(app.PAGES_DIR, slug + ".html")
            before = open(path, encoding="utf-8").read()
            os.environ.pop("TRIP_JOB_GEOCODE_BUDGET", None)
            asyncio.run(app.finish_new_trip(assembly, records, slug))
            self.assertEqual(len(lookups), 6)
            self.assertTrue(all(trip_geo.lat_lng(hotel) for hotel in assembly["hotels"]))
            after = open(path, encoding="utf-8").read()
            self.assertNotEqual(before, after)
            self.assertNotIn("38.71", before)
            self.assertIn("38.71", after)
            self.assertTrue(all(trip_geo.lat_lng(record) for record in records))
            # The rewrite does not add a second index entry.
            slugs = [item["slug"] for item in app.load_index()]
            self.assertEqual(slugs.count(slug), 1)
        finally:
            trip_geo.use_geocoder(original_geo)
            app.wiki_client = original_wiki
            app.FETCH_HOTEL_IMAGES = saved_fetch
            os.environ.pop("GEOCODE_CACHE", None)
            os.environ.pop("TRIP_JOB_GEOCODE_BUDGET", None)

    def test_budget_setting(self):
        app = _app()
        os.environ["TRIP_JOB_GEOCODE_BUDGET"] = "none"
        try:
            self.assertIsNone(app.job_geocode_budget())
            os.environ["TRIP_JOB_GEOCODE_BUDGET"] = "junk"
            self.assertEqual(app.job_geocode_budget(), 4.0)
        finally:
            os.environ.pop("TRIP_JOB_GEOCODE_BUDGET", None)
        self.assertEqual(app.job_geocode_budget(), 4.0)


if __name__ == "__main__":
    unittest.main()
