"""Buenos Aires map pins stay in Argentina, including when an old cache says Sicily."""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import httpx  # noqa: E402

SICILY = (38.1157, 13.3615)
PALERMO_BA = (-34.588, -58.43)
BOSQUES_BA = (-34.5706, -58.415)


def _app():
    os.environ.setdefault("OPENAI_API_KEY", "test-key")
    os.environ.pop("UNSPLASH_ACCESS_KEY", None)
    import app
    import trip_geo
    return app, trip_geo


def _map_points(page):
    import re
    match = re.search(r'id="trip-map-data">(.*?)</script>', page, re.S)
    if not match:
        return []
    return json.loads(match.group(1)).get("points") or []


class RedirectAndCountryTests(unittest.TestCase):
    def test_wikipedia_redirect_is_followed_and_a_shared_word_is_not(self):
        app, _trip_geo = _app()
        saved = dict(app._coord_cache)
        try:
            app._remember_coordinates({
                "query": {
                    "redirects": [{"from": "Bosques de Palermo", "to": "Parque Tres de Febrero"}],
                    "pages": {
                        "1": {
                            "title": "Parque Tres de Febrero",
                            "coordinates": [{"lat": BOSQUES_BA[0], "lon": BOSQUES_BA[1]}],
                        },
                        "2": {
                            "title": "Palermo",
                            "coordinates": [{"lat": SICILY[0], "lon": SICILY[1]}],
                        },
                    },
                },
            }, ["Bosques de Palermo", "Palermo"])
            bosques = app._coord_cache["bosques de palermo"]
            palermo = app._coord_cache["palermo"]
            self.assertAlmostEqual(bosques["lat"], BOSQUES_BA[0], places=3)
            self.assertAlmostEqual(palermo["lat"], SICILY[0], places=3)

            app._remember_coordinates({
                "query": {"pages": {"1": {
                    "title": "Palermo",
                    "coordinates": [{"lat": SICILY[0], "lon": SICILY[1]}],
                }}},
            }, ["Bosques de Palermo"])
            self.assertIsNone(app._coord_cache["bosques de palermo"])
        finally:
            app._coord_cache.clear()
            app._coord_cache.update(saved)

    def test_cached_sicily_coordinate_is_kept_for_italy_and_skipped_for_argentina(self):
        app, trip_geo = _app()
        app._coord_loaded = True
        app._coord_cache["palermo"] = {"lat": SICILY[0], "lng": SICILY[1]}
        self.assertIsNone(app._cached_coordinate("Palermo", {"ar"}))
        kept = app._cached_coordinate("Palermo", {"it"})
        self.assertEqual(kept, SICILY)
        self.assertEqual(app._coord_cache["palermo"]["lat"], SICILY[0])
        self.assertTrue(trip_geo.in_countries(PALERMO_BA, {"ar"}))
        self.assertFalse(trip_geo.in_countries(SICILY, {"ar"}))


class BuenosAiresPinTests(unittest.TestCase):
    def setUp(self):
        self.app, self.trip_geo = _app()
        self.tmp = tempfile.mkdtemp(prefix="palermo-map-")
        self.coord_path = os.path.join(self.tmp, "coord_cache.json")
        self.geo_path = os.path.join(self.tmp, "geocode.sqlite")
        self._saved_coord_env = os.environ.get("COORD_CACHE")
        self._saved_geo_env = os.environ.get("GEOCODE_CACHE")
        self._saved_cache = dict(self.app._coord_cache)
        self._saved_loaded = self.app._coord_loaded
        self._saved_wiki = self.app.wiki_client
        self._saved_geocoder = self.trip_geo.active_geocoder()
        os.environ["COORD_CACHE"] = self.coord_path
        os.environ["GEOCODE_CACHE"] = self.geo_path

    def tearDown(self):
        self.app._coord_cache.clear()
        self.app._coord_cache.update(self._saved_cache)
        self.app._coord_loaded = self._saved_loaded
        self.app.wiki_client = self._saved_wiki
        self.trip_geo.use_geocoder(self._saved_geocoder)
        if self._saved_coord_env is None:
            os.environ.pop("COORD_CACHE", None)
        else:
            os.environ["COORD_CACHE"] = self._saved_coord_env
        if self._saved_geo_env is None:
            os.environ.pop("GEOCODE_CACHE", None)
        else:
            os.environ["GEOCODE_CACHE"] = self._saved_geo_env

    def _assembly(self):
        return {
            "title": "A week in Buenos Aires",
            "location": "Buenos Aires, Argentina",
            "itinerary": [{
                "day": 1,
                "title": "Parks and neighborhoods",
                "morning": "Bosques de Palermo.",
                "afternoon": "Walk Palermo, Buenos Aires.",
            }],
            "map_places": [
                {"name": "Bosques de Palermo", "city": "Buenos Aires", "country": "Argentina"},
                {"name": "Palermo", "city": "Buenos Aires", "country": "Argentina"},
            ],
            "_geocodes": {
                "palermo": {"lat": SICILY[0], "lng": SICILY[1]},
                "bosques de palermo": {"lat": SICILY[0], "lng": SICILY[1]},
            },
        }

    def _install_caches(self, queries, titles=()):
        payload = {
            "palermo": {"lat": SICILY[0], "lng": SICILY[1]},
            "bosques de palermo": {"lat": SICILY[0], "lng": SICILY[1]},
        }
        for title in titles:
            payload[self.app._norm_title(title)] = {"lat": SICILY[0], "lng": SICILY[1]}
        with open(self.coord_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        self.app._coord_loaded = False
        self.app._coord_cache = {}
        conn = sqlite3.connect(self.geo_path)
        conn.execute(
            "CREATE TABLE geocodes (query TEXT PRIMARY KEY, lat REAL, lng REAL, found INTEGER NOT NULL)"
        )
        for query in queries:
            conn.execute(
                "INSERT INTO geocodes (query, lat, lng, found) VALUES (?, ?, ?, 1)",
                (query.casefold(), SICILY[0], SICILY[1]),
            )
        conn.commit()
        conn.close()

    def test_buenos_aires_stops_never_pin_outside_argentina(self):
        app, trip_geo = self.app, self.trip_geo
        assembly = self._assembly()
        records = app._clean_records(assembly["map_places"], assembly["location"])
        queries = trip_view_queries(assembly, records)
        self.assertTrue(queries)
        self._install_caches(queries, self.app._coord_titles(assembly, records))
        calls = []

        def fetch(params):
            calls.append(params["q"])
            text = params["q"].casefold()
            if "bosques" in text:
                return [{"lat": str(BOSQUES_BA[0]), "lon": str(BOSQUES_BA[1])}]
            return [{"lat": str(PALERMO_BA[0]), "lon": str(PALERMO_BA[1])}]

        geo = trip_geo.NominatimGeocoder(fetch=fetch)
        geo.min_interval = 0
        trip_geo.use_geocoder(geo)
        wiki_calls = []

        def wiki_client(*args, **kwargs):
            wiki_calls.append(args)

            def handler(request):
                raise AssertionError("Wikipedia was called: " + str(request.url))

            return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=3.0)

        app.wiki_client = wiki_client
        asyncio.run(app.attach_coordinates(assembly, records))
        self.assertEqual(wiki_calls, [])
        self.assertTrue(calls, "out-of-country geocode cache entries were reused")
        for record in records:
            pair = trip_geo.lat_lng(record)
            self.assertIsNotNone(pair, record)
            self.assertTrue(trip_geo.in_countries(pair, {"ar"}), record)
            self.assertLess(pair[0], 0)
        page = app.build_trip_html(assembly, records, "buenos-aires-palermo")
        points = _map_points(page)
        self.assertTrue(points)
        for point in points:
            pair = (point["lat"], point["lng"])
            self.assertTrue(trip_geo.in_countries(pair, {"ar"}), point)
            self.assertLess(pair[0], 0)
        # The Sicily entries remain for an Italy trip; they were only skipped on read.
        self.assertEqual(app._coord_cache["palermo"]["lat"], SICILY[0])

    def test_geocode_cache_read_drops_a_foreign_hit(self):
        _app, trip_geo = self.app, self.trip_geo
        self._install_caches(["Palermo, Buenos Aires, Argentina"])
        calls = []

        def fetch(params):
            calls.append(dict(params))
            return [{"lat": str(PALERMO_BA[0]), "lon": str(PALERMO_BA[1])}]

        geo = trip_geo.NominatimGeocoder(fetch=fetch)
        geo.min_interval = 0
        found = geo.locate_many(
            ["Palermo, Buenos Aires, Argentina"],
            {"country": "ar", "location": "Buenos Aires, Argentina"},
        )
        self.assertEqual(calls[0]["countrycodes"], "ar")
        self.assertEqual(found["Palermo, Buenos Aires, Argentina"], PALERMO_BA)
        again = geo.locate_many(
            ["Palermo, Buenos Aires, Argentina"],
            {"country": "ar"},
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(again["Palermo, Buenos Aires, Argentina"], PALERMO_BA)

    def test_stored_page_drops_a_sicily_pin(self):
        app, trip_geo = self.app, self.trip_geo
        document = (
            "<p><strong>Location:</strong> Buenos Aires, Argentina</p>"
            '<script type="application/json" id="trip-map-data">'
            + json.dumps({"points": [
                {"label": "Palermo", "lat": SICILY[0], "lng": SICILY[1]},
                {"label": "Bosques de Palermo", "lat": BOSQUES_BA[0], "lng": BOSQUES_BA[1]},
            ]})
            + "</script>"
        )
        fixed = app.fix_stored_foreign_map_pins(document)
        points = _map_points(fixed)
        self.assertEqual([point["label"] for point in points], ["Bosques de Palermo"])
        self.assertTrue(trip_geo.in_countries((points[0]["lat"], points[0]["lng"]), {"ar"}))
        self.assertEqual(app.fix_stored_foreign_map_pins(fixed), fixed)


def trip_view_queries(assembly, records):
    import trip_view
    return trip_view.geocode_queries(assembly, records)


class AutosuggestTests(unittest.TestCase):
    def test_a_place_pick_sets_city_and_country_until_the_text_changes(self):
        app, _trip_geo = _app()
        fields = {
            "where": "Buenos Aires, Argentina",
            "origin": "New York, United States",
            "travel_mode": "fly",
            "flight_priority": "fewest_stops",
        }
        picked = app.selected_place_fields(
            fields,
            "Buenos Aires, Argentina", "-34.6037", "-58.3816",
            "New York, United States", "40.7128", "-74.0060",
        )
        self.assertEqual(picked["dest_place"], "Buenos Aires, Argentina")
        self.assertEqual(picked["dest_lat"], -34.6037)
        self.assertEqual(picked["origin_place"], "New York, United States")
        fields.update(picked)
        assembly = {"location": "Palermo", "getting_there": {}}
        app.apply_traveler(assembly, fields)
        self.assertEqual(assembly["location"], "Buenos Aires, Argentina")
        self.assertEqual(assembly["_destination"]["lng"], -58.3816)
        self.assertEqual(assembly["_origin_place"]["label"], "New York, United States")

        edited = dict(fields)
        edited["where"] = "Cordoba, Argentina"
        dropped = app.selected_place_fields(
            edited,
            edited.get("dest_place"), edited.get("dest_lat"), edited.get("dest_lng"),
            edited.get("origin_place"), edited.get("origin_lat"), edited.get("origin_lng"),
        )
        self.assertNotIn("dest_place", dropped)
        self.assertEqual(dropped["origin_place"], "New York, United States")
        edited_assembly = {"location": "Palermo", "getting_there": {}}
        app.apply_traveler(edited_assembly, {**edited, **dropped})
        self.assertEqual(edited_assembly["location"], "Palermo")
        self.assertNotIn("_destination", edited_assembly)

    def test_home_form_keeps_its_layout_and_offers_suggestions(self):
        app, _trip_geo = _app()
        from fastapi.testclient import TestClient
        with TestClient(app.app) as client:
            page = client.get("/").text
            css = client.get("/site.css").text
        self.assertIn('id="whereSuggest"', page)
        self.assertIn('name="dest_place"', page)
        self.assertIn('id="originSuggest"', page)
        self.assertIn("place-suggest-script", page)
        self.assertIn(".place-suggest", css)
        self.assertIn(".hp-field { position: relative;", css)
        form = page.split('<form id="plan"', 1)[1].split("</form>", 1)[0]
        front = form.split('<details class="hp-more"', 1)[0]
        self.assertIn('name="where"', front)
        self.assertIn('name="dest_place"', front)
        self.assertNotIn('name="budget"', front)


if __name__ == "__main__":
    unittest.main()
