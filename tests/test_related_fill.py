"""Related blocks: 8 to 12 contextual, indexable links on every indexable programmatic page and hub."""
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

    def test_every_indexable_page_has_8_to_12_related_links(self):
        for page in programmatic.pages():
            links = programmatic.related(page)
            paths = [p for p, _ in links]
            with self.subTest(path=page["path"]):
                self.assertGreaterEqual(len(links), programmatic.RELATED_MIN)
                self.assertLessEqual(len(links), programmatic.RELATED_CAP)
                self.assertEqual(len(paths), len(set(paths)))
                self.assertNotIn(page["path"], paths)
                for path in paths:
                    self.assertIn(path, self.targets, f"{page['path']} -> {path} is not indexable")
                    if path not in self.trips:
                        kept = self.baseline.get(page["path"], [])
                        self.assertTrue(self._contextual(page["path"], path, kept=kept), f"{page['path']} -> {path}")

    def test_every_indexable_hub_has_8_to_12_related_links(self):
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
                self.assertGreaterEqual(len(links), programmatic.RELATED_MIN)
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
                self.assertEqual(hrefs(section(text, "more")), [p for p, _ in programmatic.hub_related(hub)])

    def test_us_routes_link_nearby_us_routes(self):
        page = programmatic.get("between", "dallas-and-austin")
        links = [p for p, _ in programmatic.related(page)]
        self.assertGreaterEqual(len(links), 8)
        self.assertEqual(links[:3], ["/between/united-states", "/between/houston-and-austin",
                                     "/between/las-vegas-and-zion"])
        for path in links:
            target = self.targets[path]
            self.assertIn("United States", programmatic.target_countries(target) |
                          ({"United States"} if path == "/between/united-states" else set()), path)
        # Added routes are ordered by distance between stored endpoints.
        added = links[3:]
        source = programmatic.page_points(page, endpoints_only=True)
        distances = []
        for path in added:
            target = self.targets[path]
            distances.append(min(km(a, b) for a in source
                                 for b in programmatic.target_points(target, endpoints_only=True)))
        self.assertEqual(distances, sorted(distances))
        self.assertNotIn("/best-places/vermont-with-kids", links)

    def test_albania_country_hubs_link_albania_and_neighbour_hubs(self):
        for kind, other in (("best-places", "/between/albania"), ("between", "/best-places/albania")):
            hub = programmatic.get_hub(kind, "albania")
            links = [p for p, _ in programmatic.hub_related(hub)]
            with self.subTest(hub=hub["path"]):
                self.assertGreaterEqual(len(links), 8)
                self.assertEqual(links[0], other)


if __name__ == "__main__":
    unittest.main()
