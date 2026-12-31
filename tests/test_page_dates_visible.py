"""datePublished / dateModified JSON-LD and visible Created dates on content pages. No network."""
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-page-dates-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import page_dates  # noqa: E402
import programmatic  # noqa: E402
import app  # noqa: E402

LD = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
VISIBLE = re.compile(
    r'<p class="[\w-]*updated[\w-]*"><time datetime="(\d{4}-\d{2}-\d{2})">Created ([^<]+)</time></p>'
)
H1_THEN_CREATED = re.compile(
    r"</h1>\s*" + VISIBLE.pattern,
    re.I,
)
UPDATED_LINE = re.compile(r">Updated [A-Z][a-z]+ \d{1,2}, \d{4}<")
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def ld_nodes(text):
    nodes = []
    for match in LD.finditer(text):
        data = json.loads(match.group(1))
        nodes.extend(data.get("@graph", [data]) if isinstance(data, dict) else data)
    return [node for node in nodes if isinstance(node, dict)]


def dated_nodes(text):
    return [node for node in ld_nodes(text) if "dateModified" in node or "datePublished" in node]


class StaticPageDateTests(unittest.TestCase):
    def assert_jsonld(self, text, published, modified):
        nodes = dated_nodes(text)
        self.assertTrue(nodes, "no JSON-LD dates")
        self.assertTrue(any(n.get("dateModified") == modified for n in nodes), nodes)
        if published:
            self.assertTrue(any(n.get("datePublished") == published for n in nodes), nodes)
        for node in nodes:
            for key in ("datePublished", "dateModified"):
                if key in node:
                    self.assertRegex(node[key], ISO)
            if node.get("datePublished") and node.get("dateModified"):
                self.assertLessEqual(node["datePublished"], node["dateModified"])
        self.assertIsNone(UPDATED_LINE.search(text), "visible Updated line remains")

    def assert_no_visible_date(self, text, published, modified):
        self.assert_jsonld(text, published, modified)
        self.assertIsNone(VISIBLE.search(text), "static/hub page should not show a Created line")

    def assert_created(self, text, published, modified):
        self.assert_jsonld(text, published, modified)
        match = VISIBLE.search(text)
        self.assertIsNotNone(match, "no visible Created line")
        self.assertEqual(match.group(1), published)
        self.assertEqual(match.group(2), page_dates.format_display(published))
        self.assertEqual(len(VISIBLE.findall(text)), 1)
        self.assertIsNotNone(H1_THEN_CREATED.search(text), "Created line is not directly under the H1")

    def test_manifest_has_published_dates_for_static_pages(self):
        for name in ("home", "flights", "destinations", "about", "privacy", "contact",
                     "ai-trip-planner", "itinerary-planner"):
            published, modified = page_dates.for_page_pair(name)
            self.assertRegex(modified or "", ISO, name)
            self.assertRegex(published or "", ISO, name)
            self.assertLessEqual(published, modified, name)
        self.assertTrue(page_dates.manifest_is_current())

    def test_home(self):
        published, modified = page_dates.for_page_pair("home")
        text = app.render_home()
        self.assert_no_visible_date(text, published, modified)
        website = next(n for n in ld_nodes(text) if n.get("@type") == "WebSite")
        self.assertEqual(website["datePublished"], published)
        self.assertEqual(website["dateModified"], modified)

    def test_about_privacy_contact_and_planners(self):
        for name, render in (("about", app.render_about), ("privacy", app.render_privacy),
                             ("contact", app.render_contact), ("ai-trip-planner", app.render_ai_trip_planner),
                             ("itinerary-planner", app.render_itinerary_planner)):
            with self.subTest(page=name):
                self.assert_no_visible_date(render(), *page_dates.for_page_pair(name))

    def test_about_keeps_ai_sentence_and_no_disclosure_callout(self):
        import inspect
        text = inspect.getsource(app)
        self.assertIn("The site uses AI tools to turn your constraints into a fresh, custom trip plan", text)

    def test_destinations_index_and_hub(self):
        self.assert_no_visible_date(app.render_destinations_index(), *page_dates.for_page_pair("destinations"))
        hub = app.render_destination_hub("lisbon")
        published, modified = app.trip_dates_span(app.destination_groups()["lisbon"]["trips"])
        self.assert_no_visible_date(hub, published, modified)
        nodes = dated_nodes(hub)
        self.assertTrue(any(n.get("@type") == "CollectionPage" for n in nodes))

    def test_flights(self):
        from fastapi.testclient import TestClient

        client = TestClient(app.app)
        page = client.get("/flights")
        self.assertEqual(page.status_code, 200)
        self.assert_no_visible_date(page.text, *page_dates.for_page_pair("flights"))
        queried = client.get("/flights?to=Lisbon")
        self.assertEqual(queried.status_code, 200)
        self.assertIsNone(VISIBLE.search(queried.text))
        self.assertIsNone(UPDATED_LINE.search(queried.text))

    def test_saved_and_not_found_have_no_date_line(self):
        for text in (app.render_saved(), app.render_not_found()):
            self.assertIsNone(VISIBLE.search(text))
            self.assertIsNone(UPDATED_LINE.search(text))


class ProgrammaticDateTests(unittest.TestCase):
    def check_jsonld(self, text, published, modified, kind):
        nodes = [n for n in dated_nodes(text) if n.get("@type") == kind]
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0].get("datePublished"), published)
        self.assertEqual(nodes[0].get("dateModified"), modified)
        self.assertIsNone(UPDATED_LINE.search(text))

    def check_created(self, text, published, modified, kind):
        self.check_jsonld(text, published, modified, kind)
        visible = VISIBLE.findall(text)
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0][0], published)
        self.assertEqual(visible[0][1], page_dates.format_display(published))
        self.assertIsNotNone(H1_THEN_CREATED.search(text))

    def check_no_visible(self, text, published, modified, kind):
        self.check_jsonld(text, published, modified, kind)
        self.assertIsNone(VISIBLE.search(text))

    def test_programmatic_leaf_pages(self):
        for kind in ("best-places", "between", "where-to-stay"):
            for page in programmatic.pages(kind):
                with self.subTest(path=page["path"]):
                    html = app.render_programmatic_page(page)
                    pair = page_dates.programmatic_pair(kind, page["slug"])
                    if programmatic.is_verified(page):
                        self.check_created(html, *pair, "WebPage")
                    else:
                        self.check_no_visible(html, *pair, "WebPage")

    def test_place_pages(self):
        for place in programmatic.places():
            with self.subTest(path=place["path"]):
                self.check_no_visible(
                    app.render_place_page(place),
                    *page_dates.programmatic_pair("places", place["slug"]),
                    "WebPage",
                )

    def test_programmatic_hubs_and_indexes(self):
        for kind in ("best-places", "between", "where-to-stay"):
            self.check_no_visible(
                app.render_programmatic_index(kind), *page_dates.programmatic_span(kind), "CollectionPage"
            )
            for hub in programmatic.hubs(kind):
                if hub.get("merged") is not None:
                    continue
                span = page_dates.programmatic_span(pages=[(kind, c["slug"]) for c in hub["children"]])
                for number in range(1, hub["page_count"] + 1):
                    with self.subTest(hub=hub["path"], page=number):
                        self.check_no_visible(app.render_pg_hub(hub, number), *span, "CollectionPage")
        self.check_no_visible(
            app.render_places_hub(), *page_dates.programmatic_span("places"), "CollectionPage"
        )

    def test_titles_and_meta_unchanged_shape(self):
        page = programmatic.pages("best-places")[0]
        text = app.render_programmatic_page(page)
        self.assertIn(f"<title>{page['title']}</title>", text)
        self.assertNotIn("hand-written", text.lower())

    def test_generated_trip_hero_has_no_date_line(self):
        import trip_view
        hero = trip_view.hero_html(
            {"title": "Nara", "location": "Nara, Japan"}, [], {}, [],
            slug="nara-two-nights-202612010101-abcd",
        )
        self.assertIsNone(VISIBLE.search(hero))
        self.assertIsNone(UPDATED_LINE.search(hero))
        stale = (
            '<h1 class="trip-title">Visitor trip</h1>'
            '<p class="hero-updated"><time datetime="2026-12-01">Updated December 1, 2026</time></p>'
        )
        out = app.ensure_trip_dates(stale, "nara-two-nights-202612010101-abcd")
        self.assertNotIn("Updated December 1, 2026", out)
        self.assertIsNone(VISIBLE.search(out))


if __name__ == "__main__":
    unittest.main()
