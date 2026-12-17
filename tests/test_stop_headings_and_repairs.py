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


if __name__ == "__main__":
    unittest.main()
