"""Hubs, breadcrumbs, Related links, crawl depth and the sitemap index for programmatic pages."""
import html
import json
import os
import re
import sys
import tempfile
import unittest
from collections import Counter, deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-hubs-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import programmatic  # noqa: E402

BASE = "https://www.tripassembler.com"


def ld_nodes(text):
    nodes = []
    for raw in re.findall(r'<script type="application/ld\+json">(.*?)<\/script>', text, re.S | re.I):
        data = json.loads(raw.strip().replace("<\\/", "</"))
        graph = data.get("@graph") if isinstance(data, dict) else None
        nodes.extend(graph if isinstance(graph, list) else [data])
    return nodes


def hrefs(text):
    return [html.unescape(h) for h in re.findall(r'<a\b[^>]*\bhref="([^"]+)"', text)]


def section(text, section_id):
    match = re.search(rf'<section id="{section_id}"[^>]*>(.*?)</section>', text, re.S)
    return match.group(1) if match else ""


def crumb_nav(text):
    match = re.search(r'<nav class="crumbs" aria-label="Breadcrumb">(.*?)</nav>', text, re.S)
    return match.group(1) if match else ""


def listed_hubs():
    """Hub pages that render as their own URL (merged hubs are the list page itself)."""
    return [h for h in programmatic.hubs(indexable_only=False) if h["children"] and h.get("merged") is None]


class HubTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls.client = TestClient(app.app)
        cls.indexable_pages = {p["path"] for p in programmatic.pages()}
        cls.indexable_hubs = set()
        for hub in programmatic.hubs():
            if hub.get("merged") is not None:
                cls.indexable_hubs.add(hub["merged"]["path"])
            else:
                cls.indexable_hubs |= set(programmatic.hub_paths(hub))

    @classmethod
    def tearDownClass(cls):
        # Crawling curated destination pages fills app's in-process coordinate cache; later test modules
        # (test_smoke) expect a cold cache, so leave it as we found it.
        app._coord_cache.clear()

    def test_country_criterion_and_route_hubs_exist(self):
        types = {(h["kind"], h["type"]) for h in programmatic.hubs()}
        self.assertIn(("best-places", "country"), types)
        self.assertIn(("best-places", "criterion"), types)
        self.assertIn(("between", "country"), types)
        self.assertTrue(any(h["slug"].startswith("for-") for h in programmatic.hubs("best-places")))

    def test_hub_slugs_never_collide_with_pages(self):
        for hub in programmatic.hubs(indexable_only=False):
            page = programmatic.get(hub["kind"], hub["slug"])
            with self.subTest(hub=hub["path"]):
                if page is not None:
                    # Only a general country list may share its country's slug, and then it is the hub.
                    self.assertEqual(page.get("destination"), page.get("country"))
                    self.assertEqual(page.get("country"), hub.get("country"))

    def test_hub_pages_render_plain_links_to_every_child(self):
        for hub in listed_hubs():
            seen = set()
            for number, path in enumerate(programmatic.hub_paths(hub), start=1):
                with self.subTest(path=path):
                    response = self.client.get(path, follow_redirects=False)
                    self.assertEqual(response.status_code, 200)
                    body = section(response.text, "all")
                    seen |= set(hrefs(body))
                    if number < hub["page_count"]:
                        self.assertIn(f'href="{programmatic.hub_page_path(hub, number + 1)}"', response.text)
                    robots = response.headers.get("x-robots-tag")
                    if hub["indexable"]:
                        self.assertIsNone(robots)
                    else:
                        self.assertEqual(robots, "noindex, follow")
                        self.assertIn('<meta name="robots" content="noindex, follow">', response.text)
            for child in hub["children"]:
                self.assertIn(child["path"], seen, hub["path"])

    def test_pagination_urls(self):
        hub = next((h for h in listed_hubs() if h["page_count"] > 1), None)
        self.assertIsNotNone(hub, "expected at least one paginated hub")
        first = self.client.get(hub["path"] + "/page/1", follow_redirects=False)
        self.assertEqual(first.status_code, 301)
        self.assertEqual(first.headers["location"], hub["path"])
        self.assertEqual(self.client.get(f"{hub['path']}/page/{hub['page_count'] + 1}").status_code, 404)
        self.assertEqual(self.client.get("/best-places/nowhere-at-all/page/2").status_code, 404)
        page2 = self.client.get(hub["path"] + "/page/2").text
        self.assertIn(f'<link rel="canonical" href="{BASE}{hub["path"]}/page/2"', page2)

    def test_thin_hubs_are_noindex_and_never_linked(self):
        thin = [h for h in programmatic.hubs(indexable_only=False) if not h["indexable"]]
        thin_paths = {h["path"] for h in thin}
        for kind in programmatic.KINDS:
            index = self.client.get(f"/{kind}").text
            for path in thin_paths:
                self.assertNotIn(f'href="{path}"', index)
        for page in programmatic.pages():
            for path, _label in programmatic.related(page):
                self.assertNotIn(path, thin_paths)
            for _label, path in programmatic.breadcrumbs(page):
                self.assertNotIn(path, thin_paths)

    def test_breadcrumbs_and_breadcrumb_list_on_pages_and_hubs(self):
        paths = ["/best-places", "/between", "/where-to-stay"] + sorted(p["path"] for p in programmatic.pages(verified_only=False))
        for hub in listed_hubs():
            paths += programmatic.hub_paths(hub)
        for path in paths:
            with self.subTest(path=path):
                text = self.client.get(path).text
                nav = crumb_nav(text)
                self.assertIn('<a href="/">Home</a>', nav)
                self.assertIn('aria-current="page"', nav)
                lists = [n for n in ld_nodes(text) if n.get("@type") == "BreadcrumbList"]
                self.assertEqual(len(lists), 1)
                items = lists[0]["itemListElement"]
                self.assertEqual(len(items), nav.count("<a ") + 1)
                self.assertEqual(items[0]["item"].rstrip("/"), BASE)
                self.assertEqual([i["position"] for i in items], list(range(1, len(items) + 1)))

    def test_page_breadcrumbs_go_through_the_country_hub(self):
        page = next(p for p in programmatic.pages("best-places") if programmatic.hub_for_page(p))
        crumbs = programmatic.breadcrumbs(page)
        self.assertEqual(crumbs[1], ("Best places to visit", "/best-places"))
        self.assertEqual(crumbs[2][1], programmatic.hub_link(programmatic.hub_for_page(page))[0])

    def test_related_is_ranked_capped_and_contextual(self):
        # Curated trip pages count too: where-to-stay pages link the trips their hotels come from.
        allowed = self.indexable_pages | self.indexable_hubs | {t["path"] for t in programmatic.trips()}
        for page in programmatic.pages(verified_only=False):
            links = programmatic.related(page)
            with self.subTest(path=page["path"]):
                paths = [p for p, _ in links]
                self.assertLessEqual(len(links), programmatic.RELATED_CAP)
                self.assertEqual(len(paths), len(set(paths)))
                self.assertNotIn(page["path"], paths)
                self.assertNotIn("/best-places", paths)
                self.assertNotIn("/between", paths)
                for path in paths:
                    self.assertIn(path, allowed)
                    self.assertTrue(self._relevant(page, path), f"{page['path']} -> {path}")

    def _relevant(self, page, path):
        if page["kind"] == "where-to-stay" and path in {p for p, _ in programmatic.stay_trip_links(page)}:
            return True  # a trip page the stay page draws its hotels or destination from
        kind, slug = path.strip("/").split("/", 1)
        slug = slug.split("/", 1)[0]
        my_countries = set(programmatic.page_countries(page))
        hub = programmatic.get_hub(kind, slug)
        if page["kind"] == "where-to-stay" and hub is not None and hub["type"] == "criterion":
            # sparse countries fill up with their own trip style's hubs
            return any(programmatic.criterion_hub(p) and programmatic.criterion_hub(p)[0] == hub["slug"]
                       for p in programmatic.criterion_parts(page))
        if hub is not None and (hub.get("merged") is None or hub["merged"]["path"] == path) and hub["type"] == "country":
            if hub.get("country") in my_countries:
                return True
        other = programmatic.get(kind, slug)
        if other is None:
            # An indexable hub with no page of its own (trip-style hub, or a country hub).
            if hub is not None and hub["indexable"] and programmatic._hub_target(hub) == path:
                return self._fill_relevant({"page": page, "hub": None}, {"page": None, "hub": hub})
            return False
        # Links the earlier ranked logic chose stay acceptable; links added by the fill step must be contextual.
        return self._legacy_relevant(page, other, kind) or \
            self._fill_relevant({"page": page, "hub": None}, {"page": other, "hub": None})

    def _fill_relevant(self, source, target):
        relevant, _tier, _km = programmatic.related_relevance(
            programmatic.page_country_set(source["page"]),
            programmatic.page_points(source["page"], endpoints_only=True),
            programmatic._criterion_slugs(source["page"]),
            target,
        )
        return relevant

    def _legacy_relevant(self, page, other, kind):
        codes = set(page.get("country_codes") or [])
        other_codes = set(other.get("country_codes") or [])
        if page["kind"] == "where-to-stay" and kind in ("best-places", "where-to-stay"):
            if programmatic.slugify(other.get("destination")) == programmatic.slugify(page.get("destination")):
                return True
            if codes & other_codes:
                return True
            a, b = page.get("country"), other.get("country")
            if set(programmatic.criterion_parts(page)) & set(programmatic.criterion_parts(other)):
                return True  # same trip style (the last-resort fill for sparse countries)
            return b in programmatic._neighbours(a) or a in programmatic._neighbours(b) or \
                bool(programmatic._region(a) and programmatic._region(a) == programmatic._region(b))
        if page["kind"] == "best-places" and kind == "best-places":
            if programmatic.slugify(other.get("destination")) == programmatic.slugify(page.get("destination")):
                return True
            if not set(programmatic.criterion_parts(page)) & set(programmatic.criterion_parts(other)):
                return False
            a, b = page.get("country"), other.get("country")
            return a == b or b in programmatic._neighbours(a) or a in programmatic._neighbours(b) or \
                (programmatic._region(a) and programmatic._region(a) == programmatic._region(b))
        return bool(codes & other_codes)

    def test_related_block_renders_the_ranked_links(self):
        page = max(programmatic.pages("best-places"), key=lambda p: len(programmatic.related(p)))
        self.assertGreaterEqual(len(programmatic.related(page)), 8)
        text = self.client.get(page["path"]).text
        more = section(text, "more")
        ranked = [p for p, _ in programmatic.related(page)]
        rendered = hrefs(more)
        hub = programmatic.get_hub("best-places", page["slug"])
        merged = bool(hub and hub.get("merged") is not None and hub["merged"]["path"] == page["path"])
        if merged:
            self.assertEqual(rendered, [path for path in ranked if path in rendered])
            self.assertEqual(len(rendered), len(set(rendered)))
        else:
            self.assertEqual(rendered, ranked)
        # A route links to best-places lists for its endpoint countries whenever one is indexable.
        for route in programmatic.pages("between"):
            targets = set()
            for name in programmatic.page_countries(route):
                for other in programmatic.pages("best-places"):
                    # Only a country-wide list counts: a list for one other place in that country (say Vermont)
                    # is not a relevant link for a route elsewhere in it.
                    if other.get("country") == name and other.get("destination") == name:
                        targets.add(other["path"])
                hub = programmatic.get_hub("best-places", programmatic.slugify(name))
                if hub and hub["indexable"]:
                    targets.add(programmatic.hub_link(hub)[0])
            links = {p for p, _ in programmatic.related(route)}
            if targets:
                with self.subTest(path=route["path"]):
                    self.assertTrue(links & targets, route["path"])

    def test_destination_near_sections_are_local_and_capped(self):
        unrelated = {
            "/best-places/colorado-for-skiing",
            "/best-places/utah-for-skiing",
            "/best-places/vermont-with-kids",
        }
        for token in ("new-york", "miami", "los-angeles", "maui"):
            text = self.client.get(f"/destinations/{token}").text
            match = re.search(r'<section class="guide-section" id="ideas".*?</section>', text, re.S)
            links = hrefs(match.group(0)) if match else []
            with self.subTest(token=token):
                self.assertLessEqual(len(links), 12)
                self.assertTrue(unrelated.isdisjoint(links), links)
                self.assertNotIn("Best Places to Ski in Colorado", text)

    def test_country_hubs_list_each_programmatic_url_once(self):
        prog = re.compile(r"^/(?:best-places|between|where-to-stay|places)/")
        seen = set()
        for hub in programmatic.hubs():
            if hub.get("type") != "country":
                continue
            path = programmatic.hub_link(hub)[0]
            if path in seen:
                continue
            seen.add(path)
            text = self.client.get(path).text
            article = text.split('<article class="text-article">', 1)[-1]
            links = [href.split("#", 1)[0] for href in hrefs(article) if prog.match(href.split("#", 1)[0])]
            dups = [item for item, count in Counter(links).items() if count > 1]
            with self.subTest(hub=path):
                self.assertEqual(dups, [])
        self.assertTrue({"/best-places/italy", "/best-places/united-kingdom"} <= seen)

    def test_every_indexable_page_is_within_three_clicks_of_home(self):
        depth = {"/": 0}
        queue = deque(["/"])
        while queue:
            path = queue.popleft()
            if depth[path] >= 3:
                continue
            response = self.client.get(path)
            if response.status_code != 200 or "text/html" not in response.headers.get("content-type", ""):
                continue
            for href in hrefs(response.text):
                if not href.startswith("/") or href.startswith("//"):
                    continue
                href = href.split("#", 1)[0].split("?", 1)[0]
                if not href.startswith(("/best-places", "/between", "/where-to-stay", "/destinations")) and href not in ("/",):
                    # Only the programmatic tree is walked past the first hop; other pages still count as found.
                    if depth[path] >= 1:
                        depth.setdefault(href, depth[path] + 1)
                        continue
                if href not in depth:
                    depth[href] = depth[path] + 1
                    queue.append(href)
        targets = self.indexable_pages | self.indexable_hubs | {"/best-places", "/between", "/where-to-stay"}
        missing = sorted(p for p in targets if depth.get(p, 99) > 3)
        self.assertEqual(missing, [], f"{len(missing)} indexable pages are more than 3 clicks from /")


class SitemapIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls.client = TestClient(app.app)

    def test_sitemap_is_an_index_of_typed_child_sitemaps(self):
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        self.assertIn("<sitemapindex", response.text)
        locs = re.findall(r"<sitemap><loc>([^<]+)</loc>", response.text)
        names = [loc.rsplit("/", 1)[-1] for loc in locs]
        for name in ("landing.xml", "best-places.xml", "between.xml", "where-to-stay.xml", "hubs.xml"):
            self.assertIn(name, names)
        self.assertEqual(len(re.findall(r"<lastmod>", response.text)), len(locs))
        seen = []
        for loc in locs:
            child = self.client.get(loc.split(BASE, 1)[1])
            self.assertEqual(child.status_code, 200, loc)
            self.assertIn("<urlset", child.text)
            seen += re.findall(r"<loc>([^<]+)</loc>", child.text)
        self.assertEqual(len(seen), len(set(seen)), "a URL is listed in two child sitemaps")
        self.assertEqual(self.client.get("/sitemaps/nothing.xml").status_code, 404)
        robots = self.client.get("/robots.txt").text
        self.assertIn(f"Sitemap: {BASE}/sitemap.xml", robots)

    def test_child_sitemaps_hold_only_their_type_and_only_indexable_urls(self):
        best = self.client.get("/sitemaps/best-places.xml").text
        between = self.client.get("/sitemaps/between.xml").text
        stay = self.client.get("/sitemaps/where-to-stay.xml").text
        hubs = self.client.get("/sitemaps/hubs.xml").text
        by_kind = {"best-places": best, "between": between, "where-to-stay": stay}
        for page in programmatic.pages(verified_only=False):
            loc = f"<loc>{BASE}{page['path']}</loc>"
            own = by_kind[page["kind"]]
            for other_kind, other in by_kind.items():
                if other_kind != page["kind"]:
                    self.assertNotIn(loc, other)
            with self.subTest(path=page["path"]):
                if programmatic.is_verified(page):
                    self.assertIn(loc, own)
                else:
                    self.assertNotIn(loc, own)
                    self.assertNotIn(loc, hubs)
        for hub in programmatic.hubs(indexable_only=False):
            if hub.get("merged") is not None:
                continue
            for path in programmatic.hub_paths(hub):
                loc = f"<loc>{BASE}{path}</loc>"
                if hub["indexable"]:
                    self.assertIn(loc, hubs)
                else:
                    self.assertNotIn(loc, hubs)
        self.assertIn(f"<loc>{BASE}/best-places</loc>", hubs)
        self.assertIn(f"<loc>{BASE}/destinations/tokyo</loc>", hubs)


class DailyBatchTests(unittest.TestCase):
    def test_every_page_country_is_in_countries_json(self):
        known = programmatic.countries()
        for page in programmatic.pages(verified_only=False):
            for name in programmatic.page_countries(page) or ["Multi-country"]:
                self.assertIn(name, known, page["path"])

    def test_topic_files_cover_every_page(self):
        """Pages come from the topic files, so a daily batch is a data append plus the build command."""
        topics = set()
        folder = os.path.join(ROOT, "content", "programmatic", "topics")
        for name in os.listdir(folder):
            if name.endswith(".txt"):
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    topics |= set(re.findall(r"^== (\S+)", fh.read(), re.M))
        for page in programmatic.pages(verified_only=False):
            self.assertIn(page["suggested_page"], topics, page["path"])


if __name__ == "__main__":
    unittest.main()
