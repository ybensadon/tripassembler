"""Where-to-stay pages: /where-to-stay/<location>-<criterion>, their hubs, hotels and quality gate."""
import html
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-stay-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts", "programmatic"))

import build  # noqa: E402
import programmatic  # noqa: E402
import trip_seo  # noqa: E402
from sitemap_util import full_sitemap  # noqa: E402

BASE = "https://www.tripassembler.com"
KIND = "where-to-stay"
TRIPS = os.path.join(ROOT, "content", "trips")
FORBIDDEN = ("unvisited", "not visited", "haven't visited", "have not visited", "never visited", "verified",
             "hand-written", "handwritten", "hand written", "written by hand", "hand-picked")


def ld_nodes(text):
    nodes = []
    for raw in re.findall(r'<script type="application/ld\+json">(.*?)<\/script>', text, re.S | re.I):
        data = json.loads(raw.strip().replace("<\\/", "</"))
        graph = data.get("@graph") if isinstance(data, dict) else None
        nodes.extend(graph if isinstance(graph, list) else [data])
    return nodes


def visible_text(fragment):
    fragment = re.sub(r"<script\b.*?<\/script>", " ", fragment, flags=re.S | re.I)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def section(text, section_id):
    match = re.search(rf'<section id="{section_id}"[^>]*>(.*?)</section>', text, re.S)
    return match.group(1) if match else ""


def hrefs(text):
    return [html.unescape(h) for h in re.findall(r'<a\b[^>]*\bhref="([^"]+)"', text)]


def stays(verified_only=True):
    return programmatic.pages(KIND, verified_only=verified_only)


class StayDataTests(unittest.TestCase):
    def test_pages_exist_and_are_consistent(self):
        self.assertIn(KIND, programmatic.KINDS)
        self.assertGreaterEqual(len(stays()), 15)
        for page in stays(verified_only=False):
            with self.subTest(path=page["path"]):
                self.assertEqual(page["path"], f"/where-to-stay/{page['slug']}")
                self.assertTrue(page["suggested_page"].startswith("where-to-stay-in-"))
                self.assertEqual(page["suggested_page"], "where-to-stay-in-" + page["slug"])
                # location-criterion slug: ends with the criterion phrase
                self.assertRegex(page["slug"], r"-(for|with)-[a-z-]+$")
                self.assertTrue(4 <= len(page["faqs"]) <= 6)
                self.assertTrue(page["criterion"])

    def test_areas_are_geocoded_at_build_time_inside_the_destination(self):
        for page in stays():
            ver = page["verification"]
            self.assertIn("Nominatim", ver["geocoder"]["provider"])
            self.assertTrue(ver["geocoder"]["fetched_at"])
            self.assertGreaterEqual(len(page["areas"]), programmatic.MIN_AREAS)
            south, north, west, east = ver["region_bbox"]
            for area in page["areas"]:
                with self.subTest(path=page["path"], area=area["name"]):
                    self.assertTrue(area["osm"]["id"])
                    self.assertTrue(area["why"])
                    self.assertTrue(south - 0.06 <= area["lat"] <= north + 0.06)
                    if east - west < 180:
                        self.assertTrue(west - 0.06 <= area["lon"] <= east + 0.06)

    def test_hotels_come_from_existing_trip_data_with_official_links(self):
        seen = 0
        for page in stays(verified_only=False):
            names = {a["name"] for a in page["areas"]}
            for hotel in page.get("hotels") or []:
                seen += 1
                with self.subTest(path=page["path"], hotel=hotel["name"]):
                    self.assertEqual(set(hotel), {"name", "trip_area", "url", "area", "source"})
                    trip_slug = hotel["source"]["trip"]
                    with open(os.path.join(TRIPS, trip_slug + ".json"), encoding="utf-8") as fh:
                        trip = json.load(fh)
                    match = [h for h in trip.get("hotels") or [] if h.get("name") == hotel["name"]]
                    self.assertTrue(match, "hotel not in its source trip")
                    self.assertEqual(match[0]["url"], hotel["url"])
                    self.assertEqual(match[0].get("url_kind"), "official")
                    self.assertTrue(hotel["url"].startswith("https://"))
                    self.assertEqual(hotel["source"]["path"], f"/pages/{trip_slug}.html")
                    self.assertIn(page["destination"].lower(), trip["location"].lower())
                    if hotel["area"]:
                        self.assertIn(hotel["area"], names)
        self.assertGreater(seen, 0, "expected example hotels on at least one page")

    def test_topic_rows_cover_the_stay_queries(self):
        keys = {p["suggested_page"] for p in programmatic.load_pages().values() if p.get("kind") == "where-to-stay"}
        folder = os.path.join(ROOT, "content", "programmatic", "topics")
        topics = set()
        for name in os.listdir(folder):
            if name.endswith(".txt"):
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    topics |= set(re.findall(r"^== (where-to-stay-in-\S+)", fh.read(), re.M))
        self.assertEqual(keys, topics)


class StayGateTests(unittest.TestCase):
    def test_problems_flag_thin_pages_and_bad_hotels(self):
        page = json.loads(json.dumps(stays()[0]))
        thin = json.loads(json.dumps(page))
        thin["areas"] = thin["areas"][:3]
        self.assertIn("fewer than 4 geocoded areas", programmatic.problems(thin))
        bad = json.loads(json.dumps(page))
        bad["hotels"] = [{"name": "Somewhere", "url": "https://www.google.com/maps", "area": "", "trip_area": "",
                          "source": {}}]
        self.assertIn("example hotel without an official link or a source trip", programmatic.problems(bad))
        no_geo = json.loads(json.dumps(page))
        no_geo["verification"]["geocoder"]["provider"] = "LLM"
        self.assertIn("no geocoder provenance", programmatic.problems(no_geo))

    def test_build_drops_unknown_map_only_and_foreign_hotels(self):
        index = build.load_trip_hotels()
        topic = {"destination": "Amsterdam",
                 "hotels": "Pulitzer Amsterdam @ Canal Ring | Hotel Vondel @ Museumkwartier | Hotel Nowhere @ X | "
                           "The Savoy @ Canal Ring | Pulitzer Amsterdam @ Canal Ring"}
        kept, rejected = build.stay_hotels(topic, index)
        self.assertEqual([h["name"] for h in kept], ["Pulitzer Amsterdam"])
        reasons = {r["name"]: r["reason"] for r in rejected}
        self.assertEqual(reasons["Hotel Vondel"], "no official hotel link in the trip data")
        self.assertEqual(reasons["Hotel Nowhere"], "not in any public TripAssembler trip")
        self.assertEqual(reasons["The Savoy"], "trip is for another destination")
        self.assertIn("Pulitzer Amsterdam", reasons)  # listed twice

    def test_build_marks_thin_topics_unverified_without_the_network(self):
        cache = tempfile.mkdtemp(prefix="stay-cache-")
        try:
            net = build.Net(cache, offline=True)
            topic = {"key": "where-to-stay-in-nowhere-for-first-timers", "query": "where to stay in nowhere",
                     "destination": "Nowhere", "country": "Spain", "cc": "es", "criteria": "first-timers",
                     "h1": "Where to Stay in Nowhere", "season": "Any time.", "intro": "Nowhere.", "_raw": "x",
                     "items": [{"name": "A", "geo": "A", "why": "a"}, {"name": "B", "geo": "B", "why": "b"}]}
            v = build.verify_stay(net, topic)
            self.assertGreater(net.misses, 0)
            self.assertEqual(net.fetches, {"nom": 0, "osrm": 0})
            slug, page = build.page_stay(topic, v, [], [])
            self.assertEqual(slug, "nowhere-for-first-timers")
            self.assertEqual(page["verification"]["status"], "unverified")
            self.assertTrue(any("areas matched" in r for r in page["verification"]["reasons"]))
            self.assertEqual(build.gate_bucket(page["verification"]["reasons"][0]), "fewer than 4 areas matched")
        finally:
            shutil.rmtree(cache, ignore_errors=True)

    def test_topic_parser_routes_stay_keys_to_the_new_template(self):
        templates = {t["key"]: t["template"] for t in build.parse_topics()}
        stay_keys = [k for k in templates if k.startswith("where-to-stay-in-")]
        self.assertTrue(stay_keys)
        self.assertTrue(all(templates[k] == KIND for k in stay_keys))
        self.assertFalse(any(v == KIND for k, v in templates.items() if not k.startswith("where-to-stay-in-")))


class StayRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls.client = TestClient(app.app)

    @classmethod
    def tearDownClass(cls):
        app._coord_cache.clear()

    def test_pages_render_map_areas_hotels_faq_and_breadcrumbs(self):
        for page in stays():
            with self.subTest(path=page["path"]):
                response = self.client.get(page["path"])
                self.assertEqual(response.status_code, 200)
                text = response.text
                self.assertNotIn("x-robots-tag", {k.lower() for k in response.headers})
                self.assertIn('id="pg-map-data"', text)
                data = json.loads(re.search(r'<script type="application/json" id="pg-map-data">(.*?)<\/script>', text, re.S).group(1))
                self.assertEqual([p["name"] for p in data["points"]], [a["name"] for a in page["areas"]])
                areas = section(text, "areas")
                for area in page["areas"]:
                    self.assertIn(f'id="area-{area["rank"]}"', areas)
                    self.assertIn(area["why"], visible_text(areas))
                    self.assertIn("Why it fits " + html.escape(page["criterion_noun"]), areas)
                if page["hotels"]:
                    block = section(text, "hotels")
                    for hotel in page["hotels"]:
                        self.assertIn(f'href="{html.escape(hotel["url"])}"', block)
                        self.assertIn(f'href="{hotel["source"]["path"]}"', block)
                else:
                    self.assertNotIn('<section id="hotels">', text)
                nodes = ld_nodes(text)
                types = [n.get("@type") for n in nodes]
                for wanted in ("FAQPage", "BreadcrumbList", "ItemList"):
                    self.assertEqual(types.count(wanted), 1, wanted)
                faq = next(n for n in nodes if n["@type"] == "FAQPage")
                visible = visible_text(section(text, "faq"))
                self.assertEqual(len(faq["mainEntity"]), len(page["faqs"]))
                for entity in faq["mainEntity"]:
                    self.assertIn(entity["name"], visible)
                    self.assertIn(entity["acceptedAnswer"]["text"], visible)
                crumbs = next(n for n in nodes if n["@type"] == "BreadcrumbList")
                self.assertEqual(trip_seo.breadcrumb_problems(crumbs), [])
                names = [i["name"] for i in crumbs["itemListElement"]]
                self.assertEqual(names[:2], ["Home", "Where to stay"])
                self.assertEqual(names[-1], page["h1"])
                hub = programmatic.hub_for_page(page)
                if hub:
                    self.assertEqual(crumbs["itemListElement"][2]["item"], BASE + hub["path"])

    def test_copy_rules(self):
        for page in stays():
            with self.subTest(path=page["path"]):
                text = self.client.get(page["path"]).text
                body = visible_text(text.split("<article", 1)[1].split("</article>", 1)[0]).lower()
                aside = visible_text(text.split("<aside", 1)[1].split("</aside>", 1)[0]).lower()
                for phrase in FORBIDDEN:
                    self.assertNotIn(phrase, body)
                    self.assertNotIn(phrase, aside)
                self.assertNotIn("put together with AI", text)
                self.assertNotIn("How this page was made", text)
                self.assertNotIn("picked with ai", aside)
                self.assertNotRegex(json.dumps(page["hotels"]).lower(), r"\$|price|rating|stars|review")

    def test_related_has_up_to_12_contextual_indexable_links(self):
        allowed = {p["path"] for p in programmatic.pages()} | {t["path"] for t in programmatic.trips()}
        for hub in programmatic.hubs():
            allowed |= {hub["merged"]["path"]} if hub.get("merged") is not None else set(programmatic.hub_paths(hub))
        for page in stays():
            links = programmatic.related(page)
            with self.subTest(path=page["path"]):
                paths = [p for p, _ in links]
                # Fewer than 8 is allowed when there aren't enough relevant pages (owner, Dec 8, 2026).
                self.assertTrue(1 <= len(links) <= programmatic.RELATED_CAP, len(links))
                self.assertEqual(len(paths), len(set(paths)))
                self.assertNotIn(page["path"], paths)
                for path in paths:
                    self.assertIn(path, allowed)
                    if path.startswith("/pages/"):
                        trip = self.client.get(path)
                        self.assertEqual(trip.status_code, 200, path)
                        self.assertNotIn("noindex", trip.text.split("</head>")[0], path)
                more = section(self.client.get(page["path"]).text, "more")
                self.assertEqual(hrefs(more), paths)

    def test_other_templates_link_back_to_stay_pages(self):
        linked = set()
        for page in programmatic.pages("best-places") + programmatic.pages("between"):
            linked |= {p for p, _ in programmatic.related(page) if p.startswith("/where-to-stay/")}
        self.assertTrue(linked)

    def test_index_hubs_and_sitemap(self):
        index = self.client.get("/where-to-stay")
        self.assertEqual(index.status_code, 200)
        reachable = set(hrefs(index.text))
        for href in list(reachable):
            if href.startswith("/where-to-stay/") and programmatic.get(KIND, href.split("/")[2]) is None:
                reachable |= set(hrefs(self.client.get(href).text))
        for page in stays():
            self.assertIn(page["path"], reachable)
        types = {h["type"] for h in programmatic.hubs(KIND)}
        self.assertEqual(types, {"country", "criterion"})
        self.assertIn('href="/where-to-stay"', self.client.get("/").text)
        sitemap = full_sitemap(self.client).text
        child = self.client.get("/sitemaps/where-to-stay.xml").text
        hubs_xml = self.client.get("/sitemaps/hubs.xml").text
        self.assertIn(f"{BASE}/sitemaps/where-to-stay.xml", self.client.get("/sitemap.xml").text)
        self.assertIn(f"<loc>{BASE}/where-to-stay</loc>", hubs_xml)
        for page in stays():
            self.assertIn(f"<loc>{BASE}{page['path']}</loc>", child)
        for hub in programmatic.hubs(KIND):
            for path in programmatic.hub_paths(hub):
                self.assertIn(f"<loc>{BASE}{path}</loc>", hubs_xml)
        self.assertEqual(set(re.findall(r"<loc>([^<]+)</loc>", child)), {BASE + p["path"] for p in stays()})
        self.assertIn("<loc>", sitemap)

    def test_country_hubs_cross_link_to_best_places(self):
        checked = 0
        for hub in programmatic.hubs(KIND):
            other = programmatic.get_hub("best-places", hub["slug"])
            if hub["type"] != "country" or not other or not other["indexable"]:
                continue
            text = self.client.get(hub["path"]).text
            self.assertIn(f'href="{programmatic.hub_link(other)[0]}"', section(text, "more"))
            if other.get("merged") is None:
                self.assertIn(f'href="{hub["path"]}"', section(self.client.get(other["path"]).text, "more"))
            checked += 1
        self.assertGreater(checked, 0)

    def test_unknown_slug_404_and_uppercase_redirect(self):
        self.assertEqual(self.client.get("/where-to-stay/nowhere-for-nobody").status_code, 404)
        page = stays()[0]
        response = self.client.get("/where-to-stay/" + page["slug"].upper(), follow_redirects=False)
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.headers["location"], page["path"])


class StayUnverifiedTests(unittest.TestCase):
    """A stay page that fails the gate renders noindex and leaves the sitemap, hubs and Related lists."""

    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls.client = TestClient(app.app)
        cls.orig_dir = programmatic.DATA_DIR
        cls.tmp = tempfile.mkdtemp(prefix="pg-stay-data-")
        shutil.copytree(cls.orig_dir, os.path.join(cls.tmp, "programmatic"))
        programmatic.DATA_DIR = os.path.join(cls.tmp, "programmatic")
        programmatic._cache.update(stamp=None, pages=None)
        cls.page = stays()[0]
        path = programmatic.file_path(KIND, cls.page["slug"])
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        data["areas"] = data["areas"][:2]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        programmatic._cache.update(stamp=None, pages=None)

    @classmethod
    def tearDownClass(cls):
        programmatic.DATA_DIR = cls.orig_dir
        programmatic._cache.update(stamp=None, pages=None)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_thin_page_is_noindex_and_unlisted(self):
        page = programmatic.get(KIND, self.page["slug"])
        self.assertFalse(programmatic.is_verified(page))
        response = self.client.get(page["path"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("x-robots-tag"), "noindex, follow")
        self.assertNotIn(f"<loc>{BASE}{page['path']}</loc>", full_sitemap(self.client).text)
        self.assertNotIn(f'href="{page["path"]}"', self.client.get("/where-to-stay").text)
        for hub in programmatic.hubs(KIND, indexable_only=False):
            self.assertNotIn(page["path"], [c["path"] for c in hub["children"]])
        for other in programmatic.pages():
            self.assertNotIn(page["path"], [p for p, _ in programmatic.related(other)])


if __name__ == "__main__":
    unittest.main()
