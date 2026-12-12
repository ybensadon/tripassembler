"""SEO landing pages: /ai-trip-planner and /itinerary-planner, plus the homepage AI trip planner heading."""
import html
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-landing-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import page_dates  # noqa: E402
from sitemap_util import full_sitemap  # noqa: E402

BASE = "https://www.tripassembler.com"
LANDING = {
    "/ai-trip-planner": "AI Trip Planner for Fresh, Custom Trips",
    "/itinerary-planner": "Trip Itinerary Planner for Day-by-Day Plans",
}


def ld_nodes(text):
    nodes = []
    for raw in re.findall(r'<script type="application/ld\+json">(.*?)<\/script>', text, re.S | re.I):
        data = json.loads(raw.strip().replace("<\\/", "</"))
        graph = data.get("@graph") if isinstance(data, dict) else None
        nodes.extend(graph if isinstance(graph, list) else [data])
    return nodes


def visible_text(fragment):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def h1_texts(text):
    return [visible_text(m) for m in re.findall(r"<h1\b[^>]*>(.*?)</h1>", text, re.S | re.I)]


class LandingPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls.client = TestClient(app.app)
        cls.pages = {path: cls.client.get(path) for path in LANDING}

    def test_routes_return_200_with_keyword_h1_title_and_canonical(self):
        for path, heading in LANDING.items():
            with self.subTest(path=path):
                response = self.pages[path]
                self.assertEqual(response.status_code, 200)
                text = response.text
                self.assertEqual(h1_texts(text), [heading])
                title = re.search(r"<title>(.*?)</title>", text, re.S).group(1)
                keyword = "ai trip planner" if path == "/ai-trip-planner" else "itinerary planner"
                self.assertIn(keyword, title.lower())
                self.assertIn("TripAssembler", title)
                self.assertLessEqual(len(title), 60)
                self.assertIn(f'<link rel="canonical" href="{BASE}{path}">', text)
                self.assertNotIn('name="robots" content="noindex', text)

    def test_howto_and_faq_json_ld_match_visible_text(self):
        for path in LANDING:
            with self.subTest(path=path):
                text = self.pages[path].text
                nodes = ld_nodes(text)
                types = [node.get("@type") for node in nodes]
                self.assertIn("HowTo", types)
                self.assertIn("FAQPage", types)
                self.assertIn("BreadcrumbList", types)
                body = visible_text(text.split("<body", 1)[1])

                how_to = next(node for node in nodes if node.get("@type") == "HowTo")
                steps = how_to["step"]
                self.assertTrue(3 <= len(steps) <= 4)
                for index, step in enumerate(steps, start=1):
                    self.assertEqual(step["@type"], "HowToStep")
                    self.assertEqual(step["position"], index)
                    self.assertIn(step["name"], body)
                    self.assertIn(step["text"], body)

                faq = next(node for node in nodes if node.get("@type") == "FAQPage")
                questions = faq["mainEntity"]
                self.assertTrue(5 <= len(questions) <= 7)
                visible_pairs = [
                    (visible_text(q), visible_text(a))
                    for q, a in re.findall(r"<h3>(.*?)</h3>\s*<p>(.*?)</p>", text, re.S)
                ]
                for item in questions:
                    pair = (item["name"], item["acceptedAnswer"]["text"])
                    self.assertIn(pair, visible_pairs)

                crumbs = next(node for node in nodes if node.get("@type") == "BreadcrumbList")
                self.assertEqual(crumbs["itemListElement"][0]["item"], BASE + "/")
                self.assertNotIn("item", crumbs["itemListElement"][-1])
                self.assertIn('aria-label="Breadcrumb"', text)

    def test_links_to_hubs_example_trips_and_the_plan_form(self):
        for path in LANDING:
            with self.subTest(path=path):
                text = self.pages[path].text
                hubs = set(re.findall(r'href="(/destinations/[a-z0-9-]+)"', text))
                trips = set(re.findall(r'href="(/pages/[^"]+\.html)"', text))
                self.assertGreaterEqual(len(hubs), 3)
                self.assertGreaterEqual(len(trips), 3)
                for href in hubs | trips:
                    self.assertEqual(self.client.get(href).status_code, 200, href)
                self.assertIn('href="/#plan"', text)
                self.assertNotIn("put together with AI", text)
                self.assertNotIn('class="ai-disclosure"', text)

    def test_pages_are_distinct(self):
        ai = visible_text(self.pages["/ai-trip-planner"].text.split("<main", 1)[-1])
        itin = visible_text(self.pages["/itinerary-planner"].text.split("<main", 1)[-1])
        self.assertNotEqual(ai, itin)

    def test_sitemap_lists_landing_pages_with_real_lastmod(self):
        xml = full_sitemap(self.client).text
        for path in LANDING:
            with self.subTest(path=path):
                match = re.search(
                    rf"<loc>{re.escape(BASE + path)}</loc><lastmod>(\d{{4}}-\d{{2}}-\d{{2}})</lastmod>", xml
                )
                self.assertIsNotNone(match)
                self.assertEqual(match.group(1), page_dates.for_page(path.strip("/")))
        self.assertTrue(page_dates.manifest_is_current())

    def test_footer_links_to_landing_pages(self):
        footer = self.client.get("/about").text.split('<footer class="site-footer"', 1)[1]
        for path in LANDING:
            self.assertIn(f'href="{path}"', footer)

    def test_homepage_title_and_h1_include_ai_trip_planner(self):
        text = self.client.get("/").text
        title = re.search(r"<title>(.*?)</title>", text, re.S).group(1)
        self.assertIn("AI Trip Planner", title)
        self.assertIn("TripAssembler", title)
        headings = h1_texts(text)
        self.assertEqual(len(headings), 1)
        self.assertIn("ai trip planner", headings[0].lower())
        self.assertIn("Assemble the perfect trip.", headings[0])


    def test_mobile_on_this_page_pills_wrap(self):
        # The mobile "On this page" pill row must wrap instead of widening the page.
        css = self.client.get("/site.css").text
        rules = re.findall(r"\.toc ol \{([^}]*)\}", css)
        mobile_flex = [rule for rule in rules if "display: flex" in rule]
        self.assertEqual(len(mobile_flex), 1)
        self.assertIn("flex-wrap: wrap", mobile_flex[0])
        for path in LANDING:
            self.assertIn('<nav class="toc"', self.pages[path].text)

if __name__ == "__main__":
    unittest.main()
