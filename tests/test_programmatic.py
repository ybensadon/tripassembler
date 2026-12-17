"""Programmatic pages: /best-places/<slug>, /between/<slug> and /where-to-stay/<slug>."""
import html
import httpx
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-programmatic-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import page_dates  # noqa: E402
import programmatic  # noqa: E402
import trip_seo  # noqa: E402
from sitemap_util import full_sitemap  # noqa: E402

BASE = "https://www.tripassembler.com"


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


def section(text, section_id):
    match = re.search(rf'<section id="{section_id}"[^>]*>(.*?)</section>', text, re.S)
    return match.group(1) if match else ""


def cta_hrefs(text):
    return [html.unescape(h) for h in re.findall(r'<a class="btn-pill btn-accent" href="([^"]+)"', text)]


class ProgrammaticSeoTests(unittest.TestCase):
    def test_see_also_entries_point_at_live_pages(self):
        records = list(programmatic.load_pages().values()) + list(programmatic.load_places().values())
        for record in records:
            with self.subTest(path=record.get("path")):
                self.assertEqual(programmatic.see_also_problems(record), [])
        trips_dir = os.path.join(ROOT, "content", "trips")
        for name in sorted(os.listdir(trips_dir)):
            if not name.endswith(".json"):
                continue
            with open(os.path.join(trips_dir, name), encoding="utf-8") as handle:
                trip = json.load(handle)
            if not isinstance(trip, dict) or "see_also" not in trip:
                continue
            with self.subTest(trip=name):
                self.assertEqual(programmatic.see_also_problems(trip, limit=5), [])

    def test_jaccard_gate_rejects_a_near_copy(self):
        page = programmatic.pages("best-places")[0]
        copy = json.loads(json.dumps(page))
        copy["path"] = "/best-places/not-a-real-overlap"
        self.assertEqual(programmatic.list_overlap(copy, [page]), page["path"])
        copy["places"] = [{"name": f"Somewhere {index}"} for index in range(6)]
        self.assertIsNone(programmatic.list_overlap(copy, [page]))

    def test_hub_intros_stay_between_150_and_250_words(self):
        for hub in programmatic.hubs():
            words = programmatic._word_count(programmatic.hub_intro_text(hub))
            with self.subTest(path=hub["path"]):
                self.assertGreaterEqual(words, 150)
                self.assertLessEqual(words, 250)

    def test_saved_header_link_is_nofollow(self):
        import app
        from fastapi.testclient import TestClient
        header = TestClient(app.app).get("/best-places").text.split("</header>", 1)[0]
        self.assertIn('href="/saved" rel="nofollow"', header)


class ProgrammaticDataTests(unittest.TestCase):
    def test_every_page_file_is_consistent(self):
        pages = programmatic.load_pages()
        self.assertGreaterEqual(len(pages), 90)
        for (kind, slug), page in pages.items():
            with self.subTest(slug=slug):
                self.assertIn(kind, programmatic.KINDS)
                self.assertEqual(page["path"], f"/{kind}/{slug}")
                self.assertRegex(slug, programmatic.SLUG_RE)
                self.assertIn(page["verification"]["status"], ("verified", "unverified"))
                self.assertTrue(page["primary_query"])
                self.assertTrue(4 <= len(page["faqs"]) <= 8, len(page["faqs"]))

    def test_stored_status_matches_the_checks(self):
        for page in programmatic.load_pages().values():
            with self.subTest(path=page["path"]):
                stored = page["verification"]["status"] == "verified"
                self.assertEqual(stored, programmatic.is_verified(page), page["_problems"])
                if not stored:
                    self.assertTrue(page["verification"]["reasons"])

    def test_both_templates_have_verified_pages(self):
        self.assertGreaterEqual(len(programmatic.pages("best-places")), 40)
        self.assertGreaterEqual(len(programmatic.pages("between")), 20)

    def test_places_carry_geocoder_provenance(self):
        for page in programmatic.pages():
            geo = page["verification"]["geocoder"]
            self.assertIn("Nominatim", geo["provider"])
            self.assertTrue(geo["fetched_at"])
            items = page.get("places") or page.get("stops") or page.get("areas")
            for item in items:
                with self.subTest(path=page["path"], place=item["name"]):
                    self.assertTrue(item["osm"]["id"])
                    self.assertIn(item["osm"]["type"], ("node", "way", "relation"))
                    self.assertTrue(-90 <= item["lat"] <= 90 and -180 <= item["lon"] <= 180)
            box = page["verification"].get("region_bbox")
            if page["kind"] in ("best-places", "where-to-stay") and box:
                south, north, west, east = box
                for item in items:
                    self.assertTrue(south - 0.06 <= item["lat"] <= north + 0.06, item["name"])
                    if east - west < 180:
                        self.assertTrue(west - 0.06 <= item["lon"] <= east + 0.06, item["name"])

    def test_route_legs_add_up_and_come_from_the_router(self):
        for page in programmatic.pages("between"):
            with self.subTest(path=page["path"]):
                route = page["route"]
                self.assertIn("OSRM", page["verification"]["router"]["provider"])
                self.assertTrue(page["verification"]["router"]["fetched_at"])
                self.assertEqual(len(route["legs"]), len(page["stops"]) + 1)
                total = sum(leg["distance_m"] for leg in route["legs"])
                self.assertLessEqual(abs(total - route["distance_m"]), max(50, route["distance_m"] * 0.01))
                self.assertEqual(route["legs"][0]["from"], page["start"]["label"])
                self.assertEqual(route["legs"][-1]["to"], page["end"]["label"])
                for stop in page["stops"]:
                    limit = max(0.25 * route["direct_distance_m"], 40000)
                    self.assertLessEqual(stop["detour_m"], limit + 1, stop["name"])

    def test_problems_flag_thin_pages_and_missing_legs(self):
        best = programmatic.pages("best-places")[0]
        thin = json.loads(json.dumps(best))
        thin["places"] = thin["places"][:3]
        self.assertTrue(programmatic.problems(thin))
        route = json.loads(json.dumps(programmatic.pages("between")[0]))
        route["route"]["legs"] = route["route"]["legs"][:-1]
        self.assertIn("missing route legs", programmatic.problems(route))
        no_geo = json.loads(json.dumps(best))
        no_geo["verification"]["geocoder"]["provider"] = "LLM"
        self.assertIn("no geocoder provenance", programmatic.problems(no_geo))

    def test_pages_make_no_network_calls_at_runtime(self):
        with open(os.path.join(ROOT, "programmatic.py"), encoding="utf-8") as fh:
            source = fh.read()
        for word in ("httpx", "urllib.request", "requests", "nominatim.openstreetmap.org/search?", "router.project-osrm"):
            self.assertNotIn(word, source)

    def test_title_keeps_the_heading_and_adds_the_brand_only_when_it_fits(self):
        netherlands = "Best Places to Visit in the Netherlands in December"
        argentina = "Best Places to Visit in Argentina in December"
        self.assertEqual(programmatic.fit_document_title(netherlands), netherlands)
        self.assertEqual(programmatic.fit_document_title(argentina), argentina)
        self.assertGreater(len(netherlands + programmatic.TITLE_SUFFIX), programmatic.TITLE_LIMIT)
        short = "Best Places in Albania"
        self.assertEqual(
            programmatic.fit_document_title(short),
            short + programmatic.TITLE_SUFFIX,
        )
        self.assertLessEqual(len(short + programmatic.TITLE_SUFFIX), programmatic.TITLE_LIMIT)
        full = (
            "Best Places to Visit in the Netherlands in December: Amsterdam, Rotterdam, Utrecht and more, "
            "with why each one fits, a map with every place, and when to go."
        )
        self.assertGreater(len(full), 155)
        meta = programmatic.compose_list_meta(
            "best-places",
            netherlands,
            ["Amsterdam", "Rotterdam", "Utrecht", "The Hague"],
        )
        self.assertTrue(programmatic.meta_is_complete(meta), meta)
        self.assertTrue(meta.endswith("."), meta)
        self.assertNotEqual(programmatic._last_word(meta), "to")


class ProgrammaticRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls.client = TestClient(app.app)
        cls.sitemap = full_sitemap(cls.client).text

    def test_every_page_returns_200_with_h1_title_and_canonical(self):
        for page in programmatic.load_pages().values():
            with self.subTest(path=page["path"]):
                target = programmatic.programmatic_redirects().get(page["path"])
                if target:
                    response = self.client.get(page["path"], follow_redirects=False)
                    self.assertEqual(response.status_code, 301)
                    self.assertEqual(response.headers["location"], target)
                    continue
                response = self.client.get(page["path"])
                self.assertEqual(response.status_code, 200)
                text = response.text
                self.assertEqual(h1_texts(text), [page["h1"]])
                title = html.unescape(re.search(r"<title>(.*?)</title>", text, re.S).group(1))
                self.assertEqual(title, page["title"])
                self.assertLessEqual(len(title), 60, title)
                meta = html.unescape(re.search(r'<meta name="description" content="(.*?)"', text, re.S).group(1))
                self.assertLessEqual(len(meta), 155, meta)
                self.assertTrue(programmatic.meta_is_complete(meta), meta)
                self.assertRegex(text, r'class="btn-pill btn-accent" href="[^"]+" rel="nofollow"')
                self.assertIn(f'<link rel="canonical" href="{BASE}{page["path"]}">', text)
                self.assertIn('<meta name="description" content="', text)
                self.assertNotIn("put together with AI", text)
                self.assertNotIn("How this page was made", text)
                self.assertIn("OpenStreetMap contributors", text)
                self.assertIn('id="pg-map-data"', text)

    def test_programmatic_metas_are_complete_sentences_and_titles_fit(self):
        """Every best-places, between, where-to-stay, hub and place page."""
        suffix = programmatic.TITLE_SUFFIX

        def words(text):
            return re.findall(r"[A-Za-z0-9']+", text)

        def is_word_subsequence(short, full):
            pending = words(full)
            index = 0
            for word in words(short):
                while index < len(pending) and pending[index] != word:
                    index += 1
                if index == len(pending):
                    return False
                index += 1
            return True

        def check(path, title, meta, heading, extra=""):
            text = heading + (extra or "")
            self.assertEqual(title, programmatic.fit_document_title(heading, extra=extra), path)
            self.assertTrue(programmatic.meta_is_complete(meta), (path, len(meta or ""), meta))
            if len(text + suffix) <= programmatic.TITLE_LIMIT:
                self.assertEqual(title, text + suffix, path)
            else:
                self.assertEqual(title, text, path)

        for page in programmatic.load_pages().values():
            bare = page["title"][:-len(suffix)] if page["title"].endswith(suffix) else page["title"]
            check(page["path"], page["title"], page["meta_description"], bare)
            if bare != page["h1"] and is_word_subsequence(bare, page["h1"]) and len(words(bare)) < len(words(page["h1"])):
                self.fail(f"{page['path']} title shortens the heading: {bare!r}")
        for hub in programmatic.hubs(indexable_only=False):
            if not hub.get("children"):
                continue
            meta = app.pg_hub_meta(hub)
            for number in range(1, hub["page_count"] + 1):
                extra = f", Page {number}" if number > 1 else ""
                check(
                    programmatic.hub_page_path(hub, number),
                    app.pg_hub_title(hub, number),
                    meta,
                    hub["title"],
                    extra,
                )
        index_headings = {
            "best-places": "Best Places to Visit by Trip Style",
            "between": "Road Trip Stops Between Cities",
            "where-to-stay": "Where to Stay: Best Areas by Trip Style",
        }
        for kind in programmatic.KINDS:
            check(programmatic.INDEX_PATH[kind], app.pg_index_title(kind), app.pg_index_meta(kind), index_headings[kind])
        for place in programmatic.places(indexable_only=False):
            title = app._place_title(place)
            self.assertLessEqual(len(title), programmatic.TITLE_LIMIT, (place["path"], title))
            self.assertTrue(programmatic.meta_is_complete(app._place_meta(place)), place["path"])
        places_heading = "Places to Visit: When to Go and How to Get There"
        check(programmatic.PLACES_PATH, app.places_hub_title(), app.places_hub_meta(), places_heading)

    def test_h1_matches_the_primary_query(self):
        def words(text):
            return set(re.findall(r"[a-z]+", text.lower().replace(".", " "))) - {"the", "a", "for", "to", "in", "and", "with", "during", "from"}
        for page in programmatic.load_pages().values():
            with self.subTest(path=page["path"]):
                query = words(page["primary_query"])
                heading = words(page["h1"])
                self.assertGreaterEqual(len(query & heading) / max(1, len(query)), 0.75, (page["primary_query"], page["h1"]))

    def test_json_ld_is_valid_and_matches_visible_faqs(self):
        for page in programmatic.load_pages().values():
            if page["path"] in programmatic.programmatic_redirects():
                continue
            with self.subTest(path=page["path"]):
                text = self.client.get(page["path"]).text
                nodes = ld_nodes(text)
                types = [node.get("@type") for node in nodes]
                for wanted in ("FAQPage", "ItemList", "BreadcrumbList"):
                    self.assertEqual(types.count(wanted), 1, wanted)
                faq = next(node for node in nodes if node["@type"] == "FAQPage")
                visible = visible_text(section(text, "faq"))
                self.assertEqual(len(faq["mainEntity"]), len(page["faqs"]))
                for entity in faq["mainEntity"]:
                    self.assertIn(entity["name"], visible)
                    self.assertIn(entity["acceptedAnswer"]["text"], visible)
                items = next(node for node in nodes if node["@type"] == "ItemList")
                expected = {"best-places": page.get("places"), "between": page.get("stops"),
                            "where-to-stay": page.get("areas")}[page["kind"]]
                self.assertEqual(items["numberOfItems"], len(expected))
                self.assertEqual([el["item"]["name"] for el in items["itemListElement"]], [p["name"] for p in expected])
                for el in items["itemListElement"]:
                    self.assertTrue(el["url"].startswith(BASE + page["path"] + "#"))
                    self.assertEqual(el["item"]["geo"]["@type"], "GeoCoordinates")
                crumbs = next(node for node in nodes if node["@type"] == "BreadcrumbList")
                self.assertEqual(trip_seo.breadcrumb_problems(crumbs), [])
                self.assertEqual(crumbs["itemListElement"][-1]["name"], page["h1"])

    def test_sitemap_lists_verified_pages_only_with_lastmod(self):
        for page in programmatic.load_pages().values():
            with self.subTest(path=page["path"]):
                loc = f"<loc>{BASE}{page['path']}</loc>"
                if page["path"] in programmatic.programmatic_redirects():
                    self.assertNotIn(loc, self.sitemap)
                    continue
                if programmatic.is_verified(page):
                    lastmod = page_dates.for_programmatic(page["kind"], page["slug"])
                    self.assertTrue(lastmod)
                    self.assertIn(f"{loc}<lastmod>{lastmod}</lastmod>", self.sitemap)
                else:
                    self.assertNotIn(loc, self.sitemap)
        self.assertIn(f"<loc>{BASE}/best-places</loc>", self.sitemap)
        self.assertIn(f"<loc>{BASE}/between</loc>", self.sitemap)

    def test_verified_pages_are_indexable(self):
        page = programmatic.pages("best-places")[0]
        response = self.client.get(page["path"])
        self.assertNotIn("noindex", response.text.split("</head>")[0])
        self.assertNotIn("x-robots-tag", {k.lower() for k in response.headers})

    def test_cta_prefills_the_homepage_form(self):
        best = programmatic.pages("best-places")[0]
        href = cta_hrefs(self.client.get(best["path"]).text)[0]
        parts = urlsplit(href)
        self.assertEqual((parts.path, parts.fragment), ("/", "plan"))
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.assertEqual(query["where"], best["plan"]["where"])
        self.assertIn(best["destination"], query["where"])
        home = self.client.get(parts.path + "?" + parts.query).text
        self.assertIn(f'name="where" value="{html.escape(query["where"], quote=True)}"', home)
        for key in ("who", "interests", "when", "budget"):
            if key in query:
                self.assertIn(f'name="{key}" value="{html.escape(query[key], quote=True)}"', home)

        route = programmatic.pages("between")[0]
        href = cta_hrefs(self.client.get(route["path"]).text)[0]
        parts = urlsplit(href)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.assertEqual(query["origin"], route["start"]["name"])
        self.assertEqual(query["where"], route["end"]["name"])
        self.assertEqual(query["travel_mode"], "drive")
        home = self.client.get(parts.path + "?" + parts.query).text
        self.assertIn(f'name="origin" value="{html.escape(query["origin"], quote=True)}"', home)
        self.assertIn(f'name="where" value="{html.escape(query["where"], quote=True)}"', home)

    def test_index_pages_list_verified_pages(self):
        """Each index links every verified page directly or through a hub page it links to."""
        for kind in programmatic.KINDS:
            response = self.client.get(f"/{kind}")
            self.assertEqual(response.status_code, 200)
            text = response.text
            reachable = set(re.findall(r'href="([^"]+)"', text))
            for href in list(reachable):
                if href.startswith(f"/{kind}/") and programmatic.get(kind, href.split("/")[2]) is None:
                    reachable |= set(re.findall(r'href="([^"]+)"', self.client.get(href).text))
            for page in programmatic.load_pages().values():
                if page["kind"] != kind:
                    continue
                with self.subTest(path=page["path"]):
                    if page["path"] in programmatic.programmatic_redirects():
                        self.assertNotIn(page["path"], reachable)
                    elif programmatic.is_verified(page):
                        self.assertIn(page["path"], reachable)
                    else:
                        self.assertNotIn(f'href="{page["path"]}"', text)

    def test_unknown_slug_is_404_and_uppercase_redirects(self):
        self.assertEqual(self.client.get("/best-places/nowhere-for-nobody").status_code, 404)
        self.assertEqual(self.client.get("/between/nowhere-and-elsewhere").status_code, 404)
        page = programmatic.pages("between")[0]
        response = self.client.get(page["path"].upper().replace("/BETWEEN/", "/between/"), follow_redirects=False)
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.headers["location"], page["path"])

    def test_no_collisions_with_existing_routes_slugs_or_redirects(self):
        ours = {"/best-places", "/best-places/{slug}", "/between", "/between/{slug}",
                "/best-places/{slug}/page/{number:int}", "/between/{slug}/page/{number:int}",
                "/where-to-stay", "/where-to-stay/{slug}", "/where-to-stay/{slug}/page/{number:int}"}
        for route in app.app.routes:
            path = getattr(route, "path", "")
            if path in ours:
                continue
            self.assertFalse(path.startswith(("/best-places", "/between", "/where-to-stay")), path)
        reserved = set(app.redirects()) | set(app.redirects().values()) | set(app.curated_slugs()) | set(app.legacy_slugs())
        for page in programmatic.load_pages().values():
            with self.subTest(path=page["path"]):
                self.assertNotIn(page["slug"], reserved)
                self.assertIsNone(app.desired_path(page["path"]))
                expected = 301 if page["path"] in programmatic.programmatic_redirects() else 200
                self.assertEqual(self.client.get(page["path"], follow_redirects=False).status_code, expected)
        robots = self.client.get("/robots.txt").text
        for line in robots.splitlines():
            if line.lower().startswith("disallow:"):
                rule = line.split(":", 1)[1].strip()
                self.assertFalse(any(p.startswith(rule) for p in ("/best-places", "/between", "/where-to-stay")), line)

    def test_hub_links_only_verified_pages(self):
        groups = app.destination_groups()
        for token in trip_seo.hub_tokens(groups):
            text = self.client.get(f"/destinations/{token}").text
            for page in programmatic.load_pages().values():
                if not programmatic.is_verified(page):
                    self.assertNotIn(f'href="{page["path"]}"', text)


class UnverifiedPageTests(unittest.TestCase):
    """Flip one page to unverified in a copy of the data and check it drops out everywhere."""

    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls.client = TestClient(app.app)
        cls.orig_dir = programmatic.DATA_DIR
        cls.tmp = tempfile.mkdtemp(prefix="pg-data-")
        shutil.copytree(cls.orig_dir, os.path.join(cls.tmp, "programmatic"))
        programmatic.DATA_DIR = os.path.join(cls.tmp, "programmatic")
        programmatic._cache.update(stamp=None, pages=None)
        cls.best = programmatic.pages("best-places")[0]
        cls.route = programmatic.pages("between")[0]
        for page, mutate in ((cls.best, "thin"), (cls.route, "legs")):
            path = programmatic.file_path(page["kind"], page["slug"])
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if mutate == "thin":
                data["places"] = data["places"][:2]
            else:
                data["route"]["legs"] = data["route"]["legs"][:-1]
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        programmatic._cache.update(stamp=None, pages=None)

    @classmethod
    def tearDownClass(cls):
        programmatic.DATA_DIR = cls.orig_dir
        programmatic._cache.update(stamp=None, pages=None)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_unverified_pages_render_noindex_and_leave_every_list(self):
        sitemap = full_sitemap(self.client).text
        for page in (self.best, self.route):
            with self.subTest(path=page["path"]):
                self.assertFalse(programmatic.is_verified(programmatic.get(page["kind"], page["slug"])))
                response = self.client.get(page["path"])
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers.get("x-robots-tag"), "noindex, follow")
                self.assertIn('<meta name="robots" content="noindex, follow">', response.text)
                self.assertNotIn(f"<loc>{BASE}{page['path']}</loc>", sitemap)
                self.assertNotIn(f'href="{page["path"]}"', self.client.get(f"/{page['kind']}").text)
                for other in programmatic.pages():
                    self.assertNotIn(f'href="{page["path"]}"', self.client.get(other["path"]).text)


class NoRuntimeGeocodingTests(unittest.TestCase):
    """/best-places and /between render from committed JSON only.

    No request for these pages may reach the geocoder (Nominatim) or a router
    (OSRM). The outbound HTTP call itself is blocked, so a lookup that skips
    the geocoder object is caught too.
    """

    GEO_HOSTS = ("nominatim", "osrm")

    @classmethod
    def setUpClass(cls):
        import app
        import trip_geo
        from fastapi.testclient import TestClient
        globals()["app"] = app
        globals()["trip_geo"] = trip_geo
        cls.client = TestClient(app.app)

    def setUp(self):
        self.geocoder_calls = []
        self.network_calls = []
        calls = self.geocoder_calls
        network = self.network_calls

        class SpyGeocoder:
            def locate_many(self, queries, bias=None):
                calls.extend(str(q) for q in (queries or ["?"]))
                return {q: None for q in (queries or [])}

        def blocked_fetch(params):
            network.append("nominatim")
            return None

        real_send = httpx.Client.send

        def guarded_send(client, request, *args, **kwargs):
            host = (request.url.host or "").lower()
            if any(name in host for name in self.GEO_HOSTS):
                network.append(host)
                raise httpx.ConnectError("blocked in test", request=request)
            return real_send(client, request, *args, **kwargs)

        self.original = trip_geo.active_geocoder()
        trip_geo.use_geocoder(SpyGeocoder())
        self.patches = [
            mock.patch.object(trip_geo, "_nominatim_fetch", blocked_fetch),
            mock.patch.object(httpx.Client, "send", guarded_send),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        trip_geo.use_geocoder(self.original)

    def programmatic_paths(self):
        pages = programmatic.load_pages()
        paths = ["/best-places", "/between", "/where-to-stay"] + sorted(page["path"] for page in pages.values())
        for hub in programmatic.hubs(indexable_only=False):
            if hub["children"] and hub.get("merged") is None:
                paths += [p for p in programmatic.hub_paths(hub) if p not in paths]
        # Suspects from the log review: the noindex Almaty-Bishkek route,
        # Cairo-Luxor (Abydos and Dendera labels were blanked) and Hong Kong.
        for must in ("/between/almaty-and-bishkek", "/between/cairo-and-luxor"):
            self.assertIn(must, paths)
        self.assertTrue(any("hong-kong" in path for path in paths))
        return paths

    def test_programmatic_pages_never_call_the_geocoder_or_router(self):
        paths = self.programmatic_paths()
        self.assertGreaterEqual(len(paths), 100)
        for path in paths:
            with self.subTest(path=path):
                if path in programmatic.programmatic_redirects():
                    response = self.client.get(path, follow_redirects=False)
                    self.assertEqual(response.status_code, 301)
                    self.assertEqual(self.geocoder_calls, [], path)
                    self.assertEqual(self.network_calls, [], path)
                    continue
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.geocoder_calls, [], f"{path} asked the geocoder")
                self.assertEqual(self.network_calls, [], f"{path} called out to a geocoder or router")

    def test_every_programmatic_point_has_committed_coordinates(self):
        for page in programmatic.load_pages().values():
            data = app._pg_points(page)
            with self.subTest(path=page["path"]):
                self.assertTrue(data["points"])
                for point in data["points"]:
                    self.assertIsInstance(point.get("lat"), (int, float), point)
                    self.assertIsInstance(point.get("lng"), (int, float), point)
                if page["kind"] == "between":
                    self.assertTrue(data["line"], "route line missing from committed data")

    def test_the_guard_sees_curated_trip_geocoding(self):
        """Control: curated trip pages still geocode, so the guard is not a no-op."""
        response = self.client.get("/pages/amsterdam-canal-belt-walkable.html")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.geocoder_calls, "curated trip page did not reach the spy geocoder")


if __name__ == "__main__":
    unittest.main()
