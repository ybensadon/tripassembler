"""Related blocks: up to 12 contextual, indexable links on every indexable programmatic page and hub.

A page may show fewer than 8 links when there are not enough relevant ones: there is no distant fallback."""
import math
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-related-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import programmatic  # noqa: E402


def section(text, section_id):
    match = re.search(rf'<section id="{section_id}"[^>]*>(.*?)</section>', text, re.S)
    return match.group(1) if match else ""


def hrefs(text):
    return re.findall(r'<a\b[^>]*\bhref="([^"]+)"', text)


def km(a, b):
    la1, lo1, la2, lo2 = (math.radians(float(v)) for v in (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def baseline_page_links():
    """Related links the ranked logic produced before the fill step, per page."""
    original = programmatic._fill_ranked
    programmatic._fill_ranked = lambda *args, **kwargs: []
    try:
        return {p["path"]: [x for x, _ in programmatic.related(p)] for p in programmatic.pages()}
    finally:
        programmatic._fill_ranked = original


def standalone_hubs():
    return [h for h in programmatic.hubs() if h.get("merged") is None]


class RelatedFillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        cls.app = app
        cls.client = TestClient(app.app)
        cls.targets = programmatic.related_targets()
        cls.trips = {t["path"] for t in programmatic.trips()}
        cls.baseline = baseline_page_links()

    @classmethod
    def tearDownClass(cls):
        cls.app._coord_cache.clear()

    def _source(self, path):
        return self.targets[path]

    def _contextual(self, source_path, target_path, source_is_criterion_hub=False, source_countries=None,
                    kept=()):
        source = self._source(source_path)
        target = self.targets.get(target_path)
        if target is None:
            return False
        if target_path in kept:
            # Links the earlier ranked logic chose are kept as they were (for example multi-country
            # regions such as the Andes and Southeast Asia, which share no country).
            return True
        countries = programmatic.target_countries(source) if source_countries is None else source_countries
        relevant, _tier, _km = programmatic.related_relevance(
            countries,
            programmatic.target_points(source, endpoints_only=True),
            programmatic.target_criteria(source),
            target,
            source_is_criterion_hub=source_is_criterion_hub,
        )
        return relevant

    def test_every_indexable_page_has_at_most_12_contextual_related_links(self):
        for page in programmatic.pages():
            links = programmatic.related(page)
            paths = [p for p, _ in links]
            with self.subTest(path=page["path"]):
                self.assertLessEqual(len(links), programmatic.RELATED_CAP)
                self.assertEqual(len(paths), len(set(paths)))
                self.assertNotIn(page["path"], paths)
                for path in paths:
                    self.assertIn(path, self.targets, f"{page['path']} -> {path} is not indexable")
                    if path not in self.trips:
                        kept = self.baseline.get(page["path"], [])
                        self.assertTrue(self._contextual(page["path"], path, kept=kept), f"{page['path']} -> {path}")

    def test_every_indexable_hub_has_at_most_12_contextual_related_links(self):
        for hub in standalone_hubs():
            links = programmatic.hub_related(hub)
            paths = [p for p, _ in links]
            own = programmatic._hub_target(hub)
            children = {c["path"] for c in hub["children"]}
            source_countries = None
            if hub["type"] == "criterion":
                source_countries = set()
                for child in hub["children"]:
                    source_countries |= programmatic.page_country_set(child)
            with self.subTest(hub=own):
                self.assertLessEqual(len(links), programmatic.RELATED_CAP)
                self.assertEqual(len(paths), len(set(paths)))
                self.assertNotIn(own, paths)
                self.assertFalse(children & set(paths), "the hub's own list is not repeated in Related")
                for path in paths:
                    self.assertIn(path, self.targets, f"{own} -> {path} is not indexable")
                    self.assertTrue(
                        self._contextual(own, path, hub["type"] == "criterion", source_countries),
                        f"{own} -> {path}",
                    )

    def test_hub_pages_render_the_related_links(self):
        for hub in standalone_hubs():
            with self.subTest(hub=hub["path"]):
                text = self.client.get(hub["path"]).text
                self.assertNotIn("noindex", text.split("</head>")[0])
                rendered = hrefs(section(text, "more"))
                ranked = [p for p, _ in programmatic.hub_related(hub)]
                article = text.split('<article class="text-article">', 1)[-1]
                before_more = article.split('<section id="more">', 1)[0]
                earlier = set(hrefs(before_more))
                self.assertEqual(rendered, [path for path in ranked if path not in earlier])

    def test_us_routes_link_nearby_us_routes(self):
        page = programmatic.get("between", "dallas-and-austin")
        links = [p for p, _ in programmatic.related(page)]
        self.assertLessEqual(len(links), programmatic.RELATED_CAP)
        # Every related link must be a nearby US route: the US route hub, a route sharing an endpoint
        # (within 20 km), or a route within RELATED_NEAR_KM (600 km) by stored endpoints. Once two
        # US best-places lists exist, the US best-places country hub is also a ranked related link.
        # This is a property check, so later batches can add or reorder nearby routes without breaking it.
        source = programmatic.page_points(page, endpoints_only=True)
        ends = [page.get("start") or {}, page.get("end") or {}]

        def is_nearby_us_route(path):
            target = self.targets[path]
            hub = target.get("hub")
            if (hub is not None and hub.get("type") == "country" and hub.get("country") == "United States"
                    and path in ("/between/united-states", "/best-places/united-states")):
                return True
            other = target.get("page")
            if other is not None and other.get("kind") == "between":
                oends = [other.get("start") or {}, other.get("end") or {}]
                if any(programmatic._near(a, b) for a in ends for b in oends):
                    return True
            points = programmatic.target_points(target, endpoints_only=True)
            return bool(points) and min(
                km(a, b) for a in source for b in points) <= programmatic.RELATED_NEAR_KM

        self.assertGreaterEqual(len(links), 3)
        for path in links:
            self.assertTrue(is_nearby_us_route(path), f"{path} is not a nearby US route")
        for path in links:
            target = self.targets[path]
            self.assertIn("United States", programmatic.target_countries(target) |
                          ({"United States"} if path == "/between/united-states" else set()), path)
        self.assertNotIn("/best-places/vermont-with-kids", links)

    def test_albania_country_hubs_link_albania_and_neighbour_hubs(self):
        for kind, other in (("best-places", "/between/albania"), ("between", "/best-places/albania")):
            hub = programmatic.get_hub(kind, "albania")
            links = [p for p, _ in programmatic.hub_related(hub)]
            with self.subTest(hub=hub["path"]):
                self.assertLessEqual(len(links), programmatic.RELATED_CAP)
                self.assertEqual(links[0], other)

    def _all_related(self):
        for page in programmatic.pages():
            yield page["path"], page, [p for p, _ in programmatic.related(page)]
        for hub in standalone_hubs():
            yield programmatic._hub_target(hub), hub, [p for p, _ in programmatic.hub_related(hub)]

    def test_mexico_does_not_link_the_vermont_list(self):
        vermont = "/best-places/vermont-with-kids"
        self.assertIn(vermont, self.targets)
        mexico = [p for p in programmatic.pages() if p.get("country") == "Mexico"]
        self.assertTrue(mexico)
        for page in mexico:
            with self.subTest(path=page["path"]):
                self.assertNotIn(vermont, [p for p, _ in programmatic.related(page)])
        for kind in ("best-places", "between"):
            hub = programmatic.get_hub(kind, "mexico")
            with self.subTest(hub=hub["path"]):
                self.assertNotIn(vermont, [p for p, _ in programmatic.hub_related(hub)])
        # Neighbouring-country or same-region lists need to be reasonably close, not just share a trip style.
        for path, source, links in self._all_related():
            if path in ("/best-places/bahamas-with-kids", "/best-places/bahamas"):
                self.assertNotIn(vermont, links, path)

    def test_no_link_comes_from_the_continent_fallback(self):
        self.assertFalse(hasattr(programmatic, "_same_continent"))
        self.assertFalse(hasattr(programmatic, "CONTINENTS"))
        self.assertFalse(hasattr(programmatic, "RELATED_FALLBACK_KM"))
        for path, links in (("/best-places/senegal", {"/best-places/morocco", "/best-places/morocco-in-december",
                                                      "/best-places/morocco-for-water-sports"}),
                            ("/best-places/ethiopia", {"/best-places/egypt", "/between/egypt"})):
            page = programmatic.get("best-places", path.rsplit("/", 1)[1])
            self.assertFalse(links & {p for p, _ in programmatic.related(page)}, path)
        for page in programmatic.pages():
            if page.get("country") == "Jamaica":
                got = {p for p, _ in programmatic.related(page)}
                self.assertFalse([p for p in got if p.startswith("/between/") and "jamaica" not in p], page["path"])
                self.assertNotIn("/between/united-states", got)

    def test_every_link_has_a_geographic_tie(self):
        for path, source, links in self._all_related():
            is_hub = "children" in source
            if is_hub and source["type"] == "criterion":
                continue  # a trip-style hub links lists of its own style
            src = self.targets[path]
            countries = programmatic.target_countries(src) if is_hub else programmatic.page_country_set(source)
            points = programmatic.target_points(src)
            for link in links:
                target = self.targets[link]
                if link in self.trips or target.get("page") is None and target.get("hub") is None:
                    continue
                if not is_hub and source["kind"] == "where-to-stay" and link in {
                        p for p, _ in programmatic.stay_trip_links(source)}:
                    continue
                with self.subTest(source=path, link=link):
                    tier = programmatic.country_tier(countries, programmatic._geo_countries(target))
                    dist = programmatic._min_km(points, programmatic.target_points(target))
                    same_place = target.get("page") is not None and source.get("destination") and                         programmatic.slugify(source.get("destination")) ==                         programmatic.slugify(target["page"].get("destination"))
                    multi = "Multi-country" in (countries | programmatic.target_countries(target))
                    self.assertTrue(programmatic.geo_tie(tier, dist) or same_place or multi,
                                    f"{path} -> {link}: tier {tier}, {dist} km")

    def test_related_is_computed_from_the_live_page_set(self):
        """A page added to the data later shows up in the Related block with no code or list change."""
        import json
        import shutil
        real = programmatic.DATA_DIR
        tmp = os.path.join(TMP, "live-data")
        shutil.copytree(real, tmp)
        src = os.path.join(tmp, "best-places", "fiji-with-kids.json")
        with open(src, encoding="utf-8") as handle:
            page = json.load(handle)
        page.update(slug="fiji-for-hikers", path="/best-places/fiji-for-hikers", criterion="hiking")
        os.makedirs(os.path.join(tmp, "best-places"), exist_ok=True)
        try:
            programmatic.DATA_DIR = tmp
            before = [p for p, _ in programmatic.related(programmatic.get("best-places", "fiji-for-couples"))]
            self.assertNotIn("/best-places/fiji-for-hikers", before)
            with open(os.path.join(tmp, "best-places", "fiji-for-hikers.json"), "w", encoding="utf-8") as handle:
                json.dump(page, handle)
            programmatic.load_pages()
            fresh = programmatic.get("best-places", "fiji-for-hikers")
            self.assertTrue(programmatic.is_verified(fresh))
            after = [p for p, _ in programmatic.related(programmatic.get("best-places", "fiji-for-couples"))]
            self.assertIn("/best-places/fiji-for-hikers", after)
            self.assertLessEqual(len(after), programmatic.RELATED_CAP)
        finally:
            programmatic.DATA_DIR = real
            programmatic.load_pages()


if __name__ == "__main__":
    unittest.main()
