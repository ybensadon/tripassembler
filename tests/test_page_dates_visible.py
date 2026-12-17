"""datePublished / dateModified JSON-LD and visible Updated dates on indexable pages. No network."""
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
VISIBLE = re.compile(r'<p class="[\w-]*updated[\w-]*"><time datetime="(\d{4}-\d{2}-\d{2})">Updated ([^<]+)</time></p>')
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
    def assert_dates(self, text, published, modified, visible=True):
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
        if visible:
            match = VISIBLE.search(text)
            self.assertIsNotNone(match, "no visible Updated line")
            self.assertEqual(match.group(1), modified)
            self.assertEqual(match.group(2), page_dates.format_display(modified))
            self.assertEqual(len(VISIBLE.findall(text)), 1)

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
        self.assert_dates(text, published, modified)
        website = next(n for n in ld_nodes(text) if n.get("@type") == "WebSite")
        self.assertEqual(website["dateModified"], modified)

    def test_about_privacy_contact_and_planners(self):
        for name, render in (("about", app.render_about), ("privacy", app.render_privacy),
                             ("contact", app.render_contact), ("ai-trip-planner", app.render_ai_trip_planner),
                             ("itinerary-planner", app.render_itinerary_planner)):
            with self.subTest(page=name):
                self.assert_dates(render(), *page_dates.for_page_pair(name))

    def test_about_keeps_ai_sentence_and_no_disclosure_callout(self):
        import inspect
        text = inspect.getsource(app)
        self.assertIn("The site uses AI tools to turn your constraints into a fresh, custom trip plan", text)

    def test_destinations_index_and_hub(self):
        self.assert_dates(app.render_destinations_index(), *page_dates.for_page_pair("destinations"))
        hub = app.render_destination_hub("lisbon")
        nodes = dated_nodes(hub)
        self.assertTrue(any(n.get("@type") == "CollectionPage" for n in nodes))
        visible = VISIBLE.search(hub)
        self.assertIsNotNone(visible)
        self.assertEqual(nodes[0]["dateModified"], visible.group(1))

    def test_flights(self):
        from fastapi.testclient import TestClient

        client = TestClient(app.app)
        page = client.get("/flights")
        self.assertEqual(page.status_code, 200)
        self.assert_dates(page.text, *page_dates.for_page_pair("flights"))


class ProgrammaticDateTests(unittest.TestCase):
    def check(self, text, published, modified, kind):
        nodes = [n for n in dated_nodes(text) if n.get("@type") == kind]
        self.assertEqual(len(nodes), 1)
        self.assertEqual(nodes[0].get("datePublished"), published)
        self.assertEqual(nodes[0].get("dateModified"), modified)
        visible = VISIBLE.findall(text)
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0][0], modified)

    def test_programmatic_leaf_pages(self):
        for kind in ("best-places", "between", "where-to-stay"):
            for page in programmatic.pages(kind):
                with self.subTest(path=page["path"]):
                    self.check(app.render_programmatic_page(page), *page_dates.programmatic_pair(kind, page["slug"]),
                               "WebPage")

    def test_place_pages(self):
        for place in programmatic.places():
            with self.subTest(path=place["path"]):
                self.check(app.render_place_page(place), *page_dates.programmatic_pair("places", place["slug"]),
                           "WebPage")

    def test_programmatic_hubs_and_indexes(self):
        for kind in ("best-places", "between", "where-to-stay"):
            self.check(app.render_programmatic_index(kind), *page_dates.programmatic_span(kind), "CollectionPage")
            for hub in programmatic.hubs(kind):
                if hub.get("merged") is not None:
                    continue
                span = page_dates.programmatic_span(pages=[(kind, c["slug"]) for c in hub["children"]])
                for number in range(1, hub["page_count"] + 1):
                    with self.subTest(hub=hub["path"], page=number):
                        self.check(app.render_pg_hub(hub, number), *span, "CollectionPage")
        self.check(app.render_places_hub(), *page_dates.programmatic_span("places"), "CollectionPage")

    def test_titles_and_meta_unchanged_shape(self):
        page = programmatic.pages("best-places")[0]
        text = app.render_programmatic_page(page)
        self.assertIn(f"<title>{page['title']}</title>", text)
        self.assertNotIn("hand-written", text.lower())


if __name__ == "__main__":
    unittest.main()
