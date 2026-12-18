"""Stop headings end cleanly, retitled trip pages carry city and phrase, and the
stored Japan page repair. No network."""
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-headings-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import page_repairs  # noqa: E402
import trip_view  # noqa: E402

JAPAN = "best-walkable-cities-to-explore-in-japan-202612020501-c5eb"


def dangling(heading):
    words = heading.rstrip(" ,;:-").split()
    last = re.sub(r"[^a-z']", "", words[-1].lower()) if words else ""
    if len(words) == 2 and last in {"in", "out", "up", "off", "back", "down", "over", "on"}:
        return False  # "Check in", "Settle in": a whole phrase
    return bool(words) and last in trip_view.HEADING_DANGLING


class StopHeadingTests(unittest.TestCase):
    def test_known_cut_off_headings_now_end_cleanly(self):
        cases = {
            "The pool when it is calmer than a crowded spa. Next.": "The pool",
            "Walk from Centraal Station down Damrak only as far as the Dam, then turn around.":
                "Walk from Centraal Station down Damrak",
            "JBR beach or Marina Beach as soon as the heat drops.": "JBR beach or Marina Beach",
            "Dinner in the pueblo if you can face the ride: tacos, a walk, an early return.": "Dinner in the pueblo",
            "Check in, learn the kitchen, buy bread and fruit at a bakery and a Sklavenitis.": "Check in, learn the kitchen",
            "Down to town only if you need to do the laundry before dinner.": "Down to town",
        }
        for text, expected in cases.items():
            self.assertEqual(trip_view._short_clause(text), expected, text)

    def test_short_sentences_are_kept_whole(self):
        self.assertEqual(trip_view._short_clause("Check in."), "Check in")
        self.assertEqual(trip_view._short_clause("Dotonbori after dark."), "Dotonbori after dark")

    def test_abbreviation_does_not_end_the_sentence(self):
        self.assertEqual(
            trip_view._short_clause("Walk to St. Paul's Cathedral and back along the river before lunch."),
            "Walk to St. Paul's Cathedral and back",
        )

    def test_headings_stay_within_the_card_limits(self):
        text = "Walk from the old harbour past the fish market and up the long hill to the fortress gate at dusk."
        heading = trip_view._short_clause(text)
        self.assertLessEqual(len(heading), 52)
        self.assertLessEqual(len(heading.split()), 8)
        self.assertFalse(dangling(heading), heading)

    def test_no_stop_heading_on_any_trip_ends_with_a_dangling_word(self):
        import app
        checked = 0
        for slug in app.curated_slugs():
            trip = app.load_curated(slug)
            for day in trip.get("itinerary") or []:
                for raw in trip_view.day_plan_stops(day):
                    heading = trip_view._short_clause(raw["text"])
                    checked += 1
                    self.assertTrue(heading, f"{slug}: {raw['text']}")
                    whole = trip_view._first_sentence_of(raw["text"]).rstrip(" ,;:-") == heading
                    # "Check in" and "Breakfast in" are whole sentences. A cut phrase must not dangle.
                    if not whole:
                        self.assertFalse(dangling(heading), f"{slug}: {heading!r} from {raw['text']!r}")
                    self.assertLessEqual(len(heading), 52, f"{slug}: {heading!r}")
        self.assertGreater(checked, 1000)


class RetitledTripTests(unittest.TestCase):
    TITLES = {
        "paris-shared-palace-pools": ("Paris", "Hotels with a Pool"),
        "rome-monte-mario-or-shared-spa-pool": ("Rome", "Hotels with a Pool"),
        "london-central-premier-inns": ("London", "Budget Hotels"),
        "london-river-park-mayfair-luxury": ("London", "Thames"),
        "barcelona-gothic-quarter-walkable": ("Barcelona", "Walkable"),
        "amsterdam-hotels-with-a-pool": ("Amsterdam", "Hotels with a Pool"),
    }

    def test_title_has_city_and_search_phrase_and_fits(self):
        import app
        for slug, (city, phrase) in self.TITLES.items():
            trip = app.load_curated(slug)
            title = trip["title"]
            self.assertIn(city, title, slug)
            self.assertIn(phrase, title, slug)
            self.assertLessEqual(len(title), 60, slug)
            self.assertIn("hotel", title.casefold(), slug)
            self.assertNotIn("Humberto", json.dumps(trip), slug)
            description = trip["meta_description"]
            self.assertTrue(140 <= len(description) <= 155, (slug, len(description)))
            self.assertIn(city, description, slug)

    def test_trip_title_matches_its_listed_constraint_copy(self):
        import app
        # london-river-park-mayfair-luxury left this list in the Dec 17 refresh: its
        # constraints are now trip details, not a copy of the title.
        for slug in ("paris-shared-palace-pools", "rome-monte-mario-or-shared-spa-pool",
                     "london-central-premier-inns",
                     "amsterdam-hotels-with-a-pool"):
            trip = app.load_curated(slug)
            self.assertEqual(trip["constraints"][0], trip["title"], slug)

    def test_where_to_stay_source_title_follows_the_trip(self):
        import app
        path = os.path.join(ROOT, "content", "programmatic", "where-to-stay", "london-for-couples.json")
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        title = app.load_curated("london-river-park-mayfair-luxury")["title"]
        sources = [hotel["source"] for hotel in data["hotels"] if hotel["source"]["trip"] == "london-river-park-mayfair-luxury"]
        self.assertTrue(sources)
        for source in sources:
            self.assertEqual(source["title"], title)


JAPAN_PAGE = (
    '<html><head><title>Best Walkable Cities to Explore in Japan | TripAssembler</title>'
    '<meta property="og:title" content="Best Walkable Cities to Explore in Japan | TripAssembler">'
    '<script type="application/ld+json">{"name": "Best Walkable Cities to Explore in Japan"}</script></head><body>'
    '<h1 class="trip-title">Best Walkable Cities to Explore in Japan</h1>'
    '<section class="day" id="day-4"><ol class="day-stops"><li class="stop" id="stop-13"><article><h3>Ueno</h3></article></li></ol></section>'
    '<section class="day" id="route-stops"><div class="day-head"><h2>Also on the route</h2></div><ol class="day-stops">'
    '<li class="stop" id="stop-14"><article><h3>Humberto Delgado Airport</h3><p>Humberto Delgado Airport, Lisbon, Portugal</p>'
    '<a href="https://www.google.com/maps/search/?api=1&amp;query=Humberto+Delgado+Airport,Lisbon,Portugal">Open in Maps</a></article></li></ol></section>'
    '<p class="map-links"><a href="https://www.google.com/maps/dir/?api=1&amp;origin=Narita&amp;destination=Ueno+Park,Tokyo,Japan'
    '&amp;waypoints=Humberto+Delgado+Airport,Lisbon,Portugal|Shibuya+Crossing,Tokyo,Japan|Akihabara,Tokyo,Japan">Open route</a></p>'
    '</body></html>'
)


class JapanPageRepairTests(unittest.TestCase):
    def test_repair_removes_the_lisbon_airport_and_retitles(self):
        fixed, changed = page_repairs.repair_document(JAPAN, JAPAN_PAGE)
        self.assertTrue(changed)
        self.assertNotIn("Humberto", fixed)
        self.assertNotIn("Lisbon", fixed)
        self.assertNotIn("Also on the route", fixed)
        self.assertNotIn("Cities to Explore in Japan", fixed)
        self.assertEqual(fixed.count("Best Walkable Neighborhoods to Explore in Tokyo"), 4)
        self.assertIn("waypoints=Shibuya+Crossing,Tokyo,Japan|Akihabara,Tokyo,Japan", fixed)
        self.assertIn('<li class="stop" id="stop-13">', fixed)

    def test_repair_is_idempotent_and_scoped_to_its_slug(self):
        fixed, _ = page_repairs.repair_document(JAPAN, JAPAN_PAGE)
        again, changed = page_repairs.repair_document(JAPAN, fixed)
        self.assertFalse(changed)
        self.assertEqual(again, fixed)
        other, changed = page_repairs.repair_document("some-other-trip-202612010101-abcd", JAPAN_PAGE)
        self.assertFalse(changed)
        self.assertEqual(other, JAPAN_PAGE)

    def test_startup_repair_updates_the_stored_page_and_index_title(self):
        import app
        os.makedirs(app.PAGES_DIR, exist_ok=True)
        path = os.path.join(app.PAGES_DIR, JAPAN + ".html")
        before_index = app.load_index()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(JAPAN_PAGE)
        app.save_index([{"slug": JAPAN, "title": "Best Walkable Cities to Explore in Japan", "visibility": "public"}])
        try:
            self.assertEqual(app.apply_page_repairs(), 1)
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotIn("Humberto", text)
            self.assertIn("Best Walkable Neighborhoods to Explore in Tokyo", text)
            entry = [item for item in app.load_index() if item["slug"] == JAPAN][0]
            self.assertEqual(entry["title"], "Best Walkable Neighborhoods to Explore in Tokyo")
            self.assertEqual(app.apply_page_repairs(), 0)
        finally:
            os.remove(path)
            app.save_index(before_index)


class PromptExampleLeakTests(unittest.TestCase):
    def test_prompt_no_longer_shows_a_real_airport_to_copy(self):
        import app
        self.assertNotIn("Humberto", app.PROMPT)
        self.assertNotIn('"code": "LIS"', app.PROMPT)
        self.assertNotIn("SFO-LIS", app.PROMPT)

    def test_a_copied_example_airport_is_dropped_from_the_route(self):
        import app
        places = [
            {"name": "Humberto Delgado Airport", "city": "Lisbon", "country": "Portugal"},
            {"name": "Shibuya Crossing", "city": "Tokyo", "country": "Japan"},
        ]
        tokyo = [item["label"] for item in app._clean_records(places, "Tokyo, Japan")]
        self.assertFalse(any("Humberto" in label for label in tokyo), tokyo)
        self.assertEqual(len(tokyo), 1)
        lisbon = [item["label"] for item in app._clean_records(places[:1], "Lisbon, Portugal")]
        self.assertEqual(len(lisbon), 1)


TOKYO_COUPLES_SLUG = "best-walkable-hotels-in-tokyo-for-couples-202612052222-fd1e"
TOKYO_KYOTO_FAMILY_SLUG = "family-friendly-tokyo-and-kyoto-itinerary-202612080254-8a9f"
CHICAGO_SLUG = "best-wheelchair-accessible-hotels-in-chicago-202612022154-3463"
TOKYO_FOOD_SLUG = "best-walkable-hotels-in-tokyo-for-food-lovers-202612010117-99cc"
TOKYO_WALK_SLUG = "best-walkable-hotels-in-tokyo-202612040242-f582"

TOKYO_COUPLES_PAGE = (
    '<html><head><title>Best Walkable Hotels in Tokyo for Couples | TripAssembler</title></head><body>'
    '<h1 class="trip-title">Best Walkable Hotels in Tokyo for Couples</h1>'
    '<p><strong>Location:</strong> Tokyo, Japan</p>'
    '<section class="day" id="day1"><details class="day-fold" open><ol class="day-stops">'
    '<li class="stop" id="stop-3"><h3>Shinjuku</h3></li></ol></details></section>'
    '<section class="day" id="route-stops"><details class="day-fold"><summary class="day-head">'
    '<span class="day-kicker">Route</span><h2>Also on the route</h2></summary><div class="day-body">'
    '<ol class="day-stops"><li class="stop" id="stop-32"><article class="stop-card is-plain">'
    '<div class="stop-title-row"><h3>Humberto Delgado Airport</h3></div>'
    '<p>Humberto Delgado Airport, Tokyo, Japan</p>'
    '<a class="maps-link" href="https://www.google.com/maps/search/?api=1&amp;query=Humberto+Delgado+Airport,Tokyo,Japan">Open in Maps</a>'
    '</article></li></ol></div></details></section>'
    '<p class="map-links"><a href="https://www.google.com/maps/dir/?api=1&amp;origin=Narita+International+Airport+%28NRT%29'
    '&amp;destination=Roppongi,Tokyo,Japan&amp;waypoints=Humberto+Delgado+Airport,Tokyo,Japan|Shinjuku,Tokyo,Japan|Ginza,Tokyo,Japan">'
    'Open route in Google Maps</a></p>'
    '<script type="application/json" id="trip-map-data">{"points": ['
    '{"n": 3, "label": "Shinjuku, Tokyo, Japan", "lat": 35.701, "lng": 139.709, "day": 1, "hotel": false}, '
    '{"n": 32, "label": "Humberto Delgado Airport, Tokyo, Japan", "lat": 35.76527778, "lng": 140.38555556, "day": null, "hotel": false}'
    ']}</script>'
    '<script type="application/json" id="trip-ready-data">{"links": ['
    '{"url": "https://www.google.com/maps/dir/?api=1\\u0026origin=Narita+International+Airport+%28NRT%29'
    '\\u0026destination=Roppongi,Tokyo,Japan\\u0026waypoints=Humberto+Delgado+Airport,Tokyo,Japan|Shinjuku,Tokyo,Japan"}]}</script>'
    '</body></html>'
)

TOKYO_KYOTO_FAMILY_PAGE = (
    '<html><head><title>Family-Friendly Tokyo and Kyoto Itinerary | TripAssembler</title></head><body>'
    '<h1 class="trip-title">Family-Friendly Tokyo and Kyoto Itinerary</h1>'
    '<p><strong>Location:</strong> Tokyo and Kyoto, Japan</p>'
    '<section class="day" id="day1"><details class="day-fold" open><div class="day-body"><ol class="day-stops">'
    '<li class="stop" id="stop-1"><article><h3>Narita International Airport (NRT)</h3></article></li>'
    '<li class="stop" id="stop-2"><article class="stop-card is-plain">'
    '<div class="stop-title-row"><h3>Humberto Delgado Airport (LIS)</h3></div>'
    '<a class="maps-link" href="https://www.google.com/maps/search/?api=1&amp;query=Humberto+Delgado+Airport+%28LIS%29,Tokyo,Japan">Open in Maps</a>'
    '</article></li>'
    '<li class="stop" id="stop-3"><article><h3>Shinjuku Gyoen</h3></article></li>'
    '</ol></div></details></section>'
    '<p class="map-links"><a href="https://www.google.com/maps/dir/?api=1&amp;origin=Narita+International+Airport+%28NRT%29'
    '&amp;destination=Gion+District,Kyoto,Japan&amp;waypoints=Humberto+Delgado+Airport+%28LIS%29,Tokyo,Japan|Shinjuku+Gyoen,Tokyo,Japan">'
    'Open route in Google Maps</a></p>'
    '<script type="application/json" id="trip-ready-data">{"links": ['
    '{"url": "https://www.google.com/maps/dir/?api=1\\u0026origin=Narita+International+Airport+%28NRT%29'
    '\\u0026destination=Gion+District,Kyoto,Japan\\u0026waypoints=Humberto+Delgado+Airport+%28LIS%29,Tokyo,Japan|Shinjuku+Gyoen,Tokyo,Japan"}]}</script>'
    '</body></html>'
)

LISBON_GENUINE_PAGE = (
    '<html><head><title>Best Quiet Hotels in Lisbon for Couples | TripAssembler</title></head><body>'
    '<h1 class="trip-title">Best Quiet Hotels in Lisbon for Couples</h1>'
    '<p><strong>Location:</strong> Lisbon, Portugal</p>'
    '<section class="day" id="day1"><ol class="day-stops">'
    '<li class="stop" id="stop-1"><article><h3>Humberto Delgado Airport</h3>'
    '<p>Humberto Delgado Airport, Lisbon, Portugal</p></article></li>'
    '</ol></section>'
    '<p class="map-links"><a href="https://www.google.com/maps/dir/?api=1&amp;origin=Humberto+Delgado+Airport,Lisbon,Portugal'
    '&amp;destination=Alfama,Lisbon,Portugal&amp;waypoints=Humberto+Delgado+Airport,Lisbon,Portugal|Chiado,Lisbon,Portugal">Open route</a></p>'
    '<script type="application/json" id="trip-map-data">{"points": ['
    '{"n": 1, "label": "Humberto Delgado Airport, Lisbon, Portugal", "lat": 38.774, "lng": -9.134, "day": 1, "hotel": false}'
    ']}</script>'
    '</body></html>'
)


class StrayLisbonAirportRepairTests(unittest.TestCase):
    def test_all_five_flagged_slugs_are_registered_in_repairs(self):
        for slug in (
            TOKYO_FOOD_SLUG,
            CHICAGO_SLUG,
            TOKYO_WALK_SLUG,
            TOKYO_COUPLES_SLUG,
            TOKYO_KYOTO_FAMILY_SLUG,
        ):
            self.assertIn(slug, page_repairs.REPAIRS)

    def test_foldable_route_section_and_map_pin_and_ready_data_are_cleaned(self):
        fixed, changed = page_repairs.repair_document(TOKYO_COUPLES_SLUG, TOKYO_COUPLES_PAGE)
        self.assertTrue(changed)
        self.assertNotIn("Humberto", fixed)
        self.assertNotIn("Also on the route", fixed)
        self.assertIn("waypoints=Shinjuku,Tokyo,Japan|Ginza,Tokyo,Japan", fixed)
        map_match = re.search(r'<script type="application/json" id="trip-map-data">(.*?)</script>', fixed, re.S)
        points = json.loads(map_match.group(1))["points"]
        self.assertEqual([p["label"] for p in points], ["Shinjuku, Tokyo, Japan"])
        ready_match = re.search(r'<script type="application/json" id="trip-ready-data">(.*?)</script>', fixed, re.S)
        ready = json.loads(ready_match.group(1))
        self.assertNotIn("Humberto", ready["links"][0]["url"])
        self.assertIn("waypoints=Shinjuku,Tokyo,Japan", ready["links"][0]["url"])
        again, changed_again = page_repairs.repair_document(TOKYO_COUPLES_SLUG, fixed)
        self.assertFalse(changed_again)
        self.assertEqual(again, fixed)

    def test_day_stop_with_iata_code_and_encoded_waypoint_is_cleaned(self):
        fixed, changed = page_repairs.repair_document(TOKYO_KYOTO_FAMILY_SLUG, TOKYO_KYOTO_FAMILY_PAGE)
        self.assertTrue(changed)
        self.assertNotIn("Humberto", fixed)
        self.assertNotIn("(LIS)", fixed)
        self.assertIn("Narita International Airport (NRT)", fixed)
        self.assertIn("Shinjuku Gyoen", fixed)
        self.assertIn("waypoints=Shinjuku+Gyoen,Tokyo,Japan", fixed)
        ready_match = re.search(r'<script type="application/json" id="trip-ready-data">(.*?)</script>', fixed, re.S)
        ready = json.loads(ready_match.group(1))
        self.assertNotIn("Humberto", ready["links"][0]["url"])
        self.assertIn("waypoints=Shinjuku+Gyoen,Tokyo,Japan", ready["links"][0]["url"])

    def test_serve_time_strip_cleans_unlisted_non_lisbon_pages_but_keeps_lisbon_trips(self):
        import app
        cleaned = app.finish_served_page("unlisted-tokyo-trip-202612050000-abcd", TOKYO_COUPLES_PAGE)
        self.assertNotIn("Humberto", cleaned)
        self.assertIn("Shinjuku", cleaned)

        lisbon_out, lisbon_changed = page_repairs.strip_prompt_example_leaks(
            LISBON_GENUINE_PAGE,
            location="Lisbon, Portugal",
            slug="best-quiet-hotels-in-lisbon-for-couples-202612010423-f57f",
        )
        self.assertFalse(lisbon_changed)
        self.assertEqual(lisbon_out, LISBON_GENUINE_PAGE)
        served_lisbon = app.finish_served_page(
            "best-quiet-hotels-in-lisbon-for-couples-202612010423-f57f",
            LISBON_GENUINE_PAGE,
        )
        self.assertIn("Humberto Delgado Airport", served_lisbon)

    def test_arrival_airport_drops_prompt_example_leak_for_non_lisbon_trips(self):
        import app
        leaked_tokyo = {
            "location": "Tokyo, Japan",
            "getting_there": {
                "best_airports": [
                    {"code": "LIS", "name": "Humberto Delgado Airport"},
                    {"code": "HND", "name": "Tokyo Haneda Airport"},
                ]
            },
        }
        self.assertEqual(app.arrival_airport(leaked_tokyo)["code"], "HND")
        lisbon_trip = {
            "location": "Lisbon, Portugal",
            "getting_there": {
                "best_airports": [{"code": "LIS", "name": "Humberto Delgado Airport"}]
            },
        }
        self.assertEqual(app.arrival_airport(lisbon_trip)["code"], "LIS")


if __name__ == "__main__":
    unittest.main()
