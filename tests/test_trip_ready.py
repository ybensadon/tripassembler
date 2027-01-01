"""Fresh-trip state, Ready to book, Change details and Make it mine. No network."""
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-ready-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import app
import trip_ready
import trip_view

PLAN = {
    "title": "A long weekend in Reykjavik",
    "location": "Reykjavik, Iceland",
    "summary": "Walkable harbor days.",
    "constraints": ["Walkable", "Kitchen"],
    "length_label": "4 nights",
    "budget": {"lodging_per_night": "$150-300"},
    "hotels": [
        {"name": "Hotel Borg", "url": "https://www.hotelborg.is/", "area": "Old Town"},
        {"name": "Nowhere Special", "url": "https://www.google.com/maps/search/?api=1&query=Nowhere+Special"},
    ],
    "itinerary": [
        {"day": 1, "title": "Harbor and Harpa", "description": "Walk the old harbor. Then Harpa at dusk."},
        {"day": 2, "title": "Hallgrimskirkja", "description": "Climb the tower."},
    ],
    "attractions": [{"name": "Harpa", "why": "Concert hall"}],
    "getting_there": {
        "best_airports": [{"code": "KEF", "name": "Keflavik International Airport"}],
        "ground_transfer": {"mode": "Flybus", "time": "45 min"},
    },
}


class ReadyToBookTest(unittest.TestCase):
    def test_items_only_use_plan_links_and_built_searches(self):
        items = trip_ready.book_items(
            PLAN, "https://www.google.com/maps/dir/?api=1&origin=Harpa&destination=Hallgrimskirkja",
            origin="Boston", mode="fly", airport={"code": "KEF", "name": "Keflavik", "label": "Keflavik (KEF)"},
        )
        by_title = {item["title"]: item for item in items}
        self.assertEqual(by_title["Hotel Borg"]["url"], "https://www.hotelborg.is/")
        self.assertEqual(by_title["Hotel Borg"]["label"], "Check availability")
        self.assertTrue(by_title["Nowhere Special"]["url"].startswith("https://www.google.com/search?"))
        flights = [item for item in items if item["group"] == "getting"]
        self.assertEqual(len(flights), 1)
        self.assertTrue(flights[0]["url"].startswith("https://www.google.com/travel/flights?q=Flights+from+Boston+to+KEF"))
        self.assertFalse([item for item in items if item["group"] == "do"])
        self.assertEqual([item["group"] for item in items][-1], "map")
        for item in items:
            self.assertRegex(item["url"], r"^https://(www\.hotelborg\.is|www\.google\.com)/")

    def test_drive_uses_directions_not_flights(self):
        items = trip_ready.book_items(PLAN, "", origin="Akureyri", mode="drive")
        getting = [item for item in items if item["group"] == "getting"]
        self.assertEqual(len(getting), 1)
        self.assertIn("travelmode=driving", getting[0]["url"])

    def test_known_ticket_link_is_kept_and_bad_urls_dropped(self):
        plan = dict(PLAN, attractions=[
            {"name": "Blue Lagoon", "ticket_url": "https://www.bluelagoon.com/"},
            {"name": "Fake", "ticket_url": "javascript:alert(1)"},
        ])
        items = trip_ready.book_items(plan, "")
        do = [item for item in items if item["group"] == "do"]
        self.assertEqual([item["title"] for item in do], ["Blue Lagoon"])

    def test_card_html_has_disclosure_checkboxes_and_copy_all(self):
        html_out = trip_ready.book_card_html(trip_ready.book_items(PLAN, "", origin="Boston", mode="fly"))
        self.assertIn('id="book"', html_out)
        self.assertNotIn("book-disclosure", html_out)
        self.assertNotIn("put together with AI", html_out)
        self.assertNotIn("haven't visited", html_out)
        self.assertNotIn("visits or tests", html_out)
        self.assertGreaterEqual(html_out.count('class="book-check"'), 3)
        self.assertIn("Copy links", html_out)
        self.assertIn('aria-label="Copy all links"', html_out)
        self.assertEqual(trip_ready.book_card_html([]), "")

    def test_page_has_ready_panel_book_tab_and_data(self):
        assembly = json.loads(json.dumps(PLAN))
        app.apply_traveler(assembly, {
            "origin": "Boston", "where": "Reykjavik, Iceland", "travel_mode": "fly", "who": "Couple",
            "budget": "$150-300/night", "must": "Walkable", "when": "5 nights in June",
        })
        self.assertEqual(assembly["traveler"]["who"], "Couple")
        self.assertEqual(assembly["traveler"]["when"], "5 nights in June")
        page = app.build_trip_html(assembly, [], "a-long-weekend-in-reykjavik-202612051200-abcd")
        self.assertIn('id="trip-ready"', page)
        self.assertRegex(page, r'<section class="card ready-panel" id="trip-ready"[^>]* hidden')
        self.assertIn('href="#book">Book</a>', page)
        stays = page.index('id="stays"')
        book = page.index('id="book"')
        self.assertLess(stays, book)
        self.assertIn('id="trip-ready-script"', page)
        data = trip_ready.read_page_data(page)
        self.assertEqual(data["days"][0]["title"], "Harbor and Harpa")
        self.assertEqual(data["days"][0]["summary"], "Walk the old harbor.")
        self.assertTrue(any(item["title"] == "Hotel Borg" for item in data["book"]))
        self.assertIn('class="make-mine" href="/?where=Reykjavik', page)
        self.assertEqual(page.count('id="book"'), 1)
        self.assertEqual(page.count('id="trip-ready"'), 1)
        # The visitor's own details are not printed into the public page.
        self.assertNotIn("5 nights in June", page)
        self.assertNotIn("Couple", page.split('id="trip-ready-data"')[0].split("<main")[0])

    def test_make_it_mine_prefills_from_the_plan(self):
        href = trip_ready.plan_href(PLAN)
        self.assertTrue(href.startswith("/?where=Reykjavik%2C+Iceland"))
        self.assertIn("budget=%24150-300%2Fnight", href)
        self.assertIn("must=Walkable%2C+Kitchen", href)
        self.assertIn("when=4+nights", href)
        self.assertTrue(href.endswith("#plan"))
        self.assertNotIn("origin=", href.split("#")[0])

    def test_assembling_done_redirect_opens_ready_state(self):
        job_id = "ab" * 8
        app.JOBS[job_id] = {"status": "done", "redirect": "/pages/x-202612051200-abcd.html", "error": "",
                            "fields": {}, "created": __import__("time").time()}
        try:
            from fastapi.testclient import TestClient
            response = TestClient(app.app).get(f"/assembling/{job_id}", follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["location"], "/pages/x-202612051200-abcd.html?new=1")
        finally:
            app.JOBS.pop(job_id, None)
        self.assertIn('"?new=1"', app.progress_script_html("ab" * 8, {}))

    def test_restore_draft_no_longer_bails_when_where_is_prefilled(self):
        with open(os.path.join(ROOT, "static", "home.html"), encoding="utf-8") as handle:
            home = handle.read()
        body = home[home.index("function restoreDraft()"):]
        body = body[: body.index("\n  }\n") + 4]
        self.assertNotIn("if (any) return;", body)
        self.assertIn("portable[name]", body)


class EmailTripTest(unittest.TestCase):
    SLUG = "a-long-weekend-in-reykjavik-202612051300-beef"

    def setUp(self):
        from fastapi.testclient import TestClient
        self.client = TestClient(app.app)
        app.EMAIL_LIMITS.reset()
        os.makedirs(app.PAGES_DIR, exist_ok=True)
        assembly = json.loads(json.dumps(PLAN))
        app.apply_traveler(assembly, {"origin": "Boston", "where": "Reykjavik, Iceland", "travel_mode": "fly"})
        with open(os.path.join(app.PAGES_DIR, self.SLUG + ".html"), "w", encoding="utf-8") as handle:
            handle.write(app.build_trip_html(assembly, [], self.SLUG))
        self.sent = []

        async def fake_send(http, to, subject, html_body, text_body, unsubscribe_url):
            self.sent.append({"to": to, "subject": subject, "html": html_body, "text": text_body, "unsub": unsubscribe_url})
            return True

        self._real_send = trip_ready.send_email
        trip_ready.send_email = fake_send
        self._env = os.environ.pop("RESEND_API_KEY", None)

    def tearDown(self):
        trip_ready.send_email = self._real_send
        os.environ.pop("RESEND_API_KEY", None)
        if self._env is not None:
            os.environ["RESEND_API_KEY"] = self._env

    def post(self, body):
        return self.client.post(f"/api/trips/{self.SLUG}/email", json=body)

    def test_off_without_a_key_and_form_hidden(self):
        page = self.client.get(f"/pages/{self.SLUG}.html").text
        self.assertNotIn('<form class="ready-email"', page)
        self.assertNotIn("<!--ta-email-->", page)
        self.assertEqual(self.post({"email": "a@example.com", "consent": True}).status_code, 404)
        self.assertEqual(self.sent, [])

    def test_sends_one_email_with_link_days_and_booking_list(self):
        os.environ["RESEND_API_KEY"] = "re_test_placeholder"
        page = self.client.get(f"/pages/{self.SLUG}.html").text
        self.assertIn('<form class="ready-email"', page)
        self.assertEqual(self.post({"email": "nope", "consent": True}).status_code, 400)
        self.assertEqual(self.post({"email": "a@example.com"}).status_code, 400)
        response = self.post({"email": "a@example.com", "consent": True})
        self.assertEqual(response.json(), {"ok": True, "error": ""})
        self.assertEqual(len(self.sent), 1)
        mail = self.sent[0]
        self.assertEqual(mail["to"], "a@example.com")
        self.assertIn(f"https://www.tripassembler.com/pages/{self.SLUG}.html", mail["text"])
        self.assertIn("Day 1: Harbor and Harpa", mail["text"])
        self.assertIn("https://www.hotelborg.is/", mail["text"])
        self.assertNotIn("put together with AI", mail["text"])
        self.assertNotIn("put together with AI", mail["html"])
        self.assertNotIn("haven't visited", mail["text"])
        self.assertNotIn("haven't visited", mail["html"])
        self.assertIn("Unsubscribe", mail["html"])
        self.assertRegex(mail["unsub"], r"/email/unsubscribe\?t=[a-f0-9]{32}$")
        # Honeypot: pretend success, send nothing.
        self.assertTrue(self.post({"email": "b@example.com", "consent": True, "website": "x"}).json()["ok"])
        self.assertEqual(len(self.sent), 1)

    def test_unsubscribe_blocks_later_sends_and_limits_apply(self):
        os.environ["RESEND_API_KEY"] = "re_test_placeholder"
        self.post({"email": "c@example.com", "consent": True})
        token = self.sent[0]["unsub"].rsplit("=", 1)[-1]
        page = self.client.post(f"/email/unsubscribe?t={token}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("noindex", page.headers["x-robots-tag"])
        self.assertEqual(self.post({"email": "C@example.com", "consent": True}).status_code, 403)
        for _ in range(3):
            self.post({"email": "d@example.com", "consent": True})
        self.assertEqual(self.post({"email": "d@example.com", "consent": True}).status_code, 429)

    def test_unknown_trip(self):
        os.environ["RESEND_API_KEY"] = "re_test_placeholder"
        response = self.client.post("/api/trips/not-a-trip-202612051300-0000/email", json={"email": "a@example.com", "consent": True})
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
