"""Place pages (/places/<slug>): built from live list and route pages, no runtime geocoding, thin pages hidden."""
import json
import os
import re
import socket
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-places-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import programmatic  # noqa: E402

BASE = "https://www.tripassembler.com"


def hrefs(text):
    return re.findall(r'<a [^>]*href="([^"]+)"', text)


def article(text):
    return text.split('<article class="text-article">', 1)[1].split("</article>", 1)[0]


def is_noindex(text):
    return bool(re.search(r'<meta name="robots" content="[^"]*noindex', text))


class PlaceDataTests(unittest.TestCase):
    def test_there_are_a_few_hundred_places_and_some_thin_ones(self):
        everything = programmatic.places(indexable_only=False)
        indexable = programmatic.places()
        self.assertGreaterEqual(len(indexable), 200)
        self.assertLess(len(indexable), len(everything))

    def test_places_reuse_the_list_and_route_geocodes(self):
        live = {page["path"]: page for page in programmatic.pages()}
        for place in programmatic.places(indexable_only=False):
            coords = set()
            for mention in place["mentions"]:
                page = live.get(mention["path"])
                if not page:
                    continue
                items = page.get("places") or (page.get("stops") or []) + [page.get("start"), page.get("end")]
                for item in items:
                    if item and item.get("name") == mention["item"]:
                        coords.add((round(item["lat"], 5), round(item["lon"], 5)))
            with self.subTest(place=place["slug"]):
                self.assertIn((place["lat"], place["lon"]), coords)

    def test_indexable_places_pass_the_gate(self):
        for place in programmatic.places():
            mentions = programmatic.live_mentions(place)
            with self.subTest(place=place["slug"]):
                self.assertGreaterEqual(len(mentions), programmatic.PLACE_MIN_MENTIONS)
                self.assertGreaterEqual(len([m for m in mentions if m["why"]]), programmatic.PLACE_MIN_BLURBS)
                self.assertGreaterEqual(len(programmatic.nearby_places(place)), programmatic.PLACE_MIN_NEARBY)
                self.assertTrue(place["towns"] or any(a.get("drive_s") for a in place["airports"]))
                for km, other in programmatic.nearby_places(place):
                    self.assertTrue(programmatic.place_indexable(other))
                    self.assertLessEqual(km, programmatic.PLACE_NEARBY_KM)

    def test_road_times_are_precomputed_with_their_source(self):
        for place in programmatic.places():
            router = place["sources"]["router"]
            self.assertIn("OSRM", router["provider"])
            for entry in place["airports"]:
                self.assertRegex(entry["iata"], r"^[A-Z0-9]{3}$")
            for entry in place["towns"]:
                self.assertGreater(entry["drive_s"], 0)


class PlacePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        cls.app = app
        cls.client = TestClient(app.app)
        cls.indexable = programmatic.places()
        cls.thin = [p for p in programmatic.places(indexable_only=False) if not programmatic.place_indexable(p)]
        cls.sample = max(cls.indexable, key=lambda p: len(programmatic.live_mentions(p)))

    def test_place_page_content_schema_and_cta(self):
        place = self.sample
        response = self.client.get(place["path"])
        self.assertEqual(response.status_code, 200)
        text = response.text
        self.assertFalse(is_noindex(text))
        self.assertNotIn("x-robots-tag", {k.lower() for k in response.headers})
        self.assertIn(f'<link rel="canonical" href="{BASE}{place["path"]}">', text)
        crumbs = re.findall(r'<script type="application/ld\+json">(.*?)</script>', text, re.S)
        lists = [json.loads(c) for c in crumbs if '"BreadcrumbList"' in c]
        self.assertEqual([i["name"] for i in lists[0]["itemListElement"]], ["Home", "Places to visit", place["name"]])
        self.assertTrue(any('"TouristDestination"' in c for c in crumbs))
        body = article(text)
        for section in ("about", "map", "when", "getting-there", "nearby", "lists"):
            self.assertIn(f'id="{section}"', body)
        self.assertIn("Plan a trip here", text)
        self.assertIn('class="ai-disclosure"', body)
        self.assertIn(self.app.AI_DISCLOSURE, body)
        self.assertIn("Nearest airports", body)
        self.assertIn('id="pg-map-data"', body)
        lowered = re.sub(r"<[^>]+>", " ", body).lower()
        for word in ("rating", "review", "hand-written", "handwritten", "verified by"):
            self.assertNotIn(word, lowered)

    def test_links_go_both_ways(self):
        for place in self.indexable[:60]:
            body = article(self.client.get(place["path"]).text)
            links = set(hrefs(body))
            for mention in programmatic.live_mentions(place):
                with self.subTest(place=place["slug"], page=mention["path"]):
                    self.assertIn(mention["path"], links)
                    self.assertIn(place["path"], hrefs(self.client.get(mention["path"]).text))
            for _km, other in programmatic.nearby_places(place):
                self.assertIn(other["path"], links)

    def test_thin_pages_are_noindex_unlisted_and_unlinked(self):
        self.assertTrue(self.thin)
        sitemap = self.client.get("/sitemaps/places.xml").text
        hub = self.client.get("/places").text
        locs = set(re.findall(r"<loc>([^<]+)</loc>", sitemap))
        self.assertEqual(locs, {BASE + p["path"] for p in self.indexable})
        hub_links = set(hrefs(hub))
        for place in self.thin[:40]:
            response = self.client.get(place["path"])
            with self.subTest(place=place["slug"]):
                self.assertEqual(response.status_code, 200)
                self.assertTrue(is_noindex(response.text))
                self.assertIn("noindex", response.headers.get("x-robots-tag", ""))
                self.assertNotIn(place["path"], hub_links)
                for mention in programmatic.live_mentions(place):
                    self.assertNotIn(place["path"], hrefs(self.client.get(mention["path"]).text))

    def test_hub_lists_every_indexable_place_and_is_in_the_sitemap(self):
        hub = self.client.get("/places")
        self.assertEqual(hub.status_code, 200)
        self.assertFalse(is_noindex(hub.text))
        links = set(hrefs(hub.text))
        self.assertTrue({p["path"] for p in self.indexable} <= links)
        index = self.client.get("/sitemap.xml").text
        self.assertIn(f"{BASE}/sitemaps/places.xml", index)
        self.assertIn(f"<loc>{BASE}/places</loc>", self.client.get("/sitemaps/hubs.xml").text)
        # The footer links the hub on every page, so a place is two clicks from home.
        self.assertIn("/places", hrefs(self.client.get("/").text))

    def test_unknown_and_uppercase_slugs(self):
        self.assertEqual(self.client.get("/places/no-such-place").status_code, 404)
        upper = self.client.get(self.sample["path"].replace("/places/", "/places/X"), follow_redirects=False)
        self.assertIn(upper.status_code, (301, 404))
        moved = self.client.get("/places/" + self.sample["slug"].upper(), follow_redirects=False)
        self.assertEqual(moved.status_code, 301)
        self.assertEqual(moved.headers["location"], self.sample["path"])

    def test_place_pages_never_touch_the_network(self):
        def refuse(*_args, **_kwargs):
            raise AssertionError("network call while rendering a place page")

        with mock.patch.object(socket.socket, "connect", refuse), \
                mock.patch("socket.create_connection", refuse), \
                mock.patch("urllib.request.urlopen", refuse):
            for place in self.indexable[:15] + self.thin[:5]:
                self.assertEqual(self.client.get(place["path"]).status_code, 200)
            self.assertEqual(self.client.get("/places").status_code, 200)


if __name__ == "__main__":
    unittest.main()
