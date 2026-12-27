"""Trip form without a required From, road-trip starts, old drafts, and /flights."""
import os
import re
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-form-")
os.environ["PAGES_DIR"] = os.path.join(TMP, "pages")
os.environ["INDEX_FILE"] = os.path.join(TMP, "index.json")
os.environ["WIKI_CACHE"] = os.path.join(TMP, "wiki.json")
os.environ["OPENAI_API_KEY"] = "test-key"
os.environ["BASE_URL"] = "https://www.tripassembler.com"
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import trip_form  # noqa: E402
import trip_quality as tq  # noqa: E402
import trip_ready  # noqa: E402

GOOD = {
    "origin": "Boston",
    "where": "Lisbon, Portugal",
    "budget": "$180-250/night",
    "who": "Couple",
    "must": "Walkable, Quiet",
    "when": "6 nights in May",
    "travel_mode": "either",
}


class SummaryAndQualityTests(unittest.TestCase):
    def test_summary_sentences_match_the_approved_copy(self):
        filled = trip_form.summary_sentence({
            "where": "Kyoto, Japan",
            "when": "7 nights",
            "who": "Couple",
            "trip_style": "one_base",
            "pace": "Relaxed pace",
            "interests": "Food, Museums",
            "budget_level": "comfortable",
            "spend_more": "food",
        })
        self.assertEqual(
            filled,
            "About a week in Kyoto, Japan for 2 adults, from one base, at a relaxed pace, "
            "with food and museums, on a comfortable budget, spending more on food.",
        )
        road = trip_form.summary_sentence({
            "where": "Lagos", "origin": "Accra", "travel_mode": "drive",
        })
        self.assertEqual(road, "A road trip from Accra to Lagos, with stops along the way.")
        self.assertEqual(trip_form.summary_sentence({}), trip_form.EMPTY_SUMMARY)
        total = trip_form.summary_sentence({
            "where": "Kyoto, Japan", "budget_total": "2500", "budget_currency": "USD",
        })
        self.assertEqual(total, "A trip to Kyoto, Japan, with a total budget of 2,500 USD.")
        self.assertTrue(total.startswith("A trip to "))

    def test_missing_origin_is_not_rejected(self):
        fields = dict(GOOD)
        fields["origin"] = ""
        verdict = tq.classify_fields(fields, {})
        self.assertNotEqual(verdict["tier"], tq.REJECTED)
        self.assertNotIn("not_a_place", verdict["reasons"])

    def test_road_trip_without_a_start_is_rejected(self):
        fields = dict(GOOD, origin="", trip_style="road_trip_home", travel_mode="drive")
        verdict = tq.classify_fields(fields, {})
        self.assertEqual(verdict["reasons"], ["not_a_place"])

    def test_old_draft_with_from_still_classifies(self):
        verdict = tq.classify_fields(dict(GOOD, travel_mode="either", flight_priority="fewest_stops"), {})
        self.assertEqual(verdict["tier"], tq.PUBLIC)
        same = tq.classify_fields(dict(GOOD, origin="Lisbon", where="Lisbon, Portugal"), {})
        self.assertEqual(same["reasons"], ["same_origin_destination"])


class StopsSummaryTests(unittest.TestCase):
    def test_results_summary_never_uses_a_bare_any(self):
        import flights
        self.assertEqual(
            flights.STOPS_SUMMARY,
            {"any": "Any stops", "nonstop": "Nonstop only", "1": "1 stop at most"},
        )
        for stops, label in flights.STOPS_SUMMARY.items():
            state = flights.normalize_query({
                "search": "1", "from": "SFO", "to": "Kyoto, Japan",
                "depart": "2027-04-10", "return": "2027-04-17", "stops": stops,
            })
            html_out = flights.results_html(state)
            self.assertIn(label, html_out)
            self.assertNotRegex(html_out, r"· Any(?! stops)")


class GoogleFlightsUrlTests(unittest.TestCase):
    def test_plain_route_stays_the_historical_link(self):
        url = trip_ready.google_flights_url("SFO", "Kyoto")
        self.assertEqual(
            url,
            "https://www.google.com/travel/flights?q=Flights+from+SFO+to+Kyoto",
        )

    def test_dates_passengers_and_cabin_that_were_checked(self):
        url = trip_ready.google_flights_url(
            "SFO", "KIX",
            depart="2027-04-10", return_date="2027-04-17",
            adults=2, cabin="business",
        )
        self.assertIn("on+2027-04-10", url)
        self.assertIn("through+2027-04-17", url)
        self.assertIn("2+adults", url)
        self.assertIn("business+class", url)
        self.assertNotIn("premium", url.lower())

    def test_one_way_and_children(self):
        url = trip_ready.google_flights_url(
            "JFK", "CDG", depart="2027-05-02", one_way=True, adults=2, children=1, cabin="first",
        )
        self.assertIn("One+way+flights+from+JFK+to+CDG", url)
        self.assertIn("on+2027-05-02", url)
        self.assertNotIn("through", url)
        self.assertIn("2+adults", url)
        self.assertIn("1+child", url)
        self.assertIn("first+class", url)

    def test_premium_economy_is_left_out(self):
        url = trip_ready.google_flights_url("SFO", "LHR", cabin="premium economy")
        self.assertNotIn("premium", url.lower())
        self.assertNotIn("economy", url.lower())


class AssembleAndFlightsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        cls.app = app
        cls.client = TestClient(app.app)

    def setUp(self):
        self.app.JOBS.clear()
        self.app.LIMITER.reset()

    def _post(self, **fields):
        data = {"form_ts": self.app.issue_form_token(time.time() - 30), "formEngagedMs": "20000"}
        data.update(fields)
        return self.client.post("/assemble", data=data, follow_redirects=False)

    def test_no_from_submission_is_accepted(self):
        async def hold(**kwargs):
            return type("R", (), {"choices": [type("C", (), {"message": type("M", (), {"content": "{}"})()})()]})()

        class Hold:
            def __init__(self):
                self.calls = []
                parent = self

                class Completions:
                    async def create(inner, **kwargs):
                        parent.calls.append(kwargs)
                        return await hold(**kwargs)

                class Chat:
                    completions = Completions()

                self.chat = Chat()

        client = Hold()
        saved = self.app.client
        self.app.client = client
        try:
            response = self._post(where="Lisbon, Portugal", who="Couple", when="4 nights", must="Walkable")
            self.assertEqual(response.status_code, 303, response.text[:300])
            deadline = time.time() + 4
            while time.time() < deadline and not client.calls:
                time.sleep(0.03)
            self.assertTrue(client.calls)
            request = client.calls[0]["messages"][0]["content"].split("Trip request:", 1)[-1]
            self.assertNotIn("Flight priority", request)
            self.assertNotIn("Flying or driving from", request)
        finally:
            self.app.client = saved

    def test_road_trip_requires_the_drive_start(self):
        missing = self._post(where="Lagos", trip_style="road_trip_home")
        self.assertEqual(missing.status_code, 400)
        self.assertIn("drive starts", missing.text.lower())
        self.assertEqual(self.app.JOBS, {})
        home = self.client.get("/", params={"origin": "Accra", "where": "Lagos", "travel_mode": "drive"})
        self.assertEqual(home.status_code, 200)
        self.assertIn('name="origin" value="Accra"', home.text)
        self.assertIn("road_trip_home", home.text)
        old = self.client.get("/", params={"origin": "New York", "where": "Lisbon, Portugal", "travel_mode": "either"})
        self.assertEqual(old.status_code, 200)
        self.assertIn('value="Lisbon, Portugal"', old.text)
        self.assertNotIn('value="New York"', old.text)

    def test_flights_page_and_results(self):
        bare = self.client.get("/flights")
        self.assertEqual(bare.status_code, 200)
        self.assertIn("Search <em>flights</em>", bare.text)
        self.assertIn('href="/flights" aria-current="page"', bare.text)
        self.assertNotIn("No account or email needed.", bare.text)
        self.assertNotIn("$", bare.text.split("<main", 1)[-1].split("</main>", 1)[0])
        results = self.client.get("/flights", params={
            "search": "1",
            "from": "San Francisco (SFO)",
            "to": "Kyoto, Japan",
            "depart": "2027-04-10",
            "return": "2027-04-17",
            "adults": "2",
            "cabin": "economy",
            "kind": "round",
            "trip": "kyoto-luxury-garden-hotels",
        })
        self.assertEqual(results.status_code, 200)
        text = results.text
        self.assertIn("ITM", text)
        self.assertIn("Kansai International Airport", text)
        self.assertIn("about 56 min", text)
        self.assertIn("OurAirports", text)
        self.assertIn("OSRM", text)
        self.assertIn("Search Google Flights", text)
        self.assertIn("doesn", text.lower())  # doesn't show live fares
        self.assertIn("US West Coast to KIX", text)
        self.assertIn("Back to your Kyoto trip", text)
        href = re.search(r'href="(https://www.google.com/travel/flights\?[^"]+)"', text)
        self.assertIsNotNone(href)
        link = href.group(1)
        self.assertIn("2027-04-10", link)
        self.assertIn("2027-04-17", link)
        self.assertIn("2+adults", link.replace("%20", "+").replace(" ", "+"))
        self.assertNotIn("tfs=", link)
        bad = self.client.get("/flights", params={"search": "1", "to": "Kyoto"})
        self.assertEqual(bad.status_code, 200)
        self.assertIn("Add a city or airport to leave from.", bad.text)
        self.assertNotIn("Search Google Flights", bad.text)


if __name__ == "__main__":
    unittest.main()
