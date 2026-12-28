"""December weekly SEO: place links, getting-there copy, seasonal shift, hub wiring."""
import html
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-weekly-seo-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import programmatic  # noqa: E402


def hrefs(text):
    return [html.unescape(h) for h in re.findall(r'<a\b[^>]*\bhref="([^"]+)"', text)]


class WeeklySeoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        cls.client = TestClient(app.app)

    def test_near_page_one_places_are_linked_from_region_and_country_pages(self):
        expected = {
            "/places/port-isaac": [
                "/best-places/united-kingdom",
                "/best-places/cornwall-for-beaches",
                "/best-places/cornwall-for-couples",
                "/best-places/cornwall-with-pets",
            ],
            "/places/voss": [
                "/best-places/norway",
                "/best-places/norway-for-scenic-drives",
                "/best-places/norway-for-nature-lovers",
                "/best-places/norway-in-summer",
                "/between/norway",
            ],
            "/places/rothenburg-ob-der-tauber": [
                "/best-places/germany",
                "/best-places/bavaria",
                "/best-places/germany-for-first-timers",
                "/best-places/germany-with-kids",
                "/best-places/germany-for-history-lovers",
            ],
        }
        for place_path, sources in expected.items():
            self.assertEqual(self.client.get(place_path).status_code, 200, place_path)
            for source in sources:
                with self.subTest(place=place_path, source=source):
                    response = self.client.get(source)
                    self.assertEqual(response.status_code, 200, source)
                    self.assertIn(place_path, hrefs(response.text), source)

    def test_getting_there_answers_use_only_the_sourced_airports(self):
        pages = {
            "/places/galle": [
                "Nearest airport / getting there",
                "Koggala Airport (KCT)",
                "Bandaranaike International Airport (CMB)",
                "Mattala Rajapaksa International Airport (HRI)",
                "16 km (10 miles)",
                "153 km (95 miles)",
            ],
            "/places/ko-lanta": [
                "Nearest airport / getting there",
                "Koh Lanta has no airport",
                "Krabi International Airport (KBV)",
                "Trang Airport (TST)",
                "Phuket International Airport (HKT)",
                "Siri Lanta Bridge",
            ],
            "/places/chamonix": [
                "Nearest airport / getting there",
                "Chamonix has no airport and no direct train",
                "Geneva Airport (GVA)",
                "Chambéry (CMF)",
                "Lyon-Saint Exupéry (LYS)",
                "Mont-Blanc Express",
            ],
        }
        for path, needles in pages.items():
            text = self.client.get(path).text
            body = text.split('<article class="text-article">', 1)[1]
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)
                for needle in needles:
                    self.assertIn(needle, body)
                self.assertNotIn("put together with AI", text)
                self.assertNotIn('class="ai-disclosure"', text)

    def test_december_pages_link_live_january_and_february_matches(self):
        linked = []
        skipped = []
        for page in programmatic.pages():
            if "december" not in (page.get("slug") or ""):
                continue
            if programmatic.is_redirected(page["path"]):
                continue
            response = self.client.get(page["path"])
            self.assertEqual(response.status_code, 200, page["path"])
            found = programmatic.seasonal_shift_links(page)
            if not found:
                skipped.append(page["path"])
                self.assertNotIn("/best-places/malaysia-in-january", hrefs(response.text))
                continue
            linked.append(page["path"])
            page_hrefs = hrefs(response.text)
            for target, _label in found:
                with self.subTest(page=page["path"], target=target):
                    self.assertIn(target, page_hrefs)
                    self.assertEqual(self.client.get(target).status_code, 200)
                    self.assertFalse(programmatic.is_redirected(target))
        self.assertIn("/best-places/thailand-in-december", linked)
        self.assertIn("/best-places/costa-rica-in-december", linked)
        self.assertIn("/best-places/turkey-in-december", skipped)
        self.assertIn("/best-places/poland-in-december", skipped)
        self.assertIn("/best-places/netherlands-in-december", skipped)
        self.assertIn("/best-places/malaysia-in-december", skipped)

    def test_country_hubs_link_indexable_places(self):
        missing = []
        hub_links = {}
        for place in programmatic.places():
            hub = programmatic.get_hub("best-places", programmatic.slugify(place.get("country") or ""))
            self.assertTrue(hub and hub["indexable"], place["path"])
            target = programmatic.hub_link(hub)[0]
            if target not in hub_links:
                hub_links[target] = set(hrefs(self.client.get(target).text))
            if place["path"] not in hub_links[target]:
                missing.append((place["path"], target))
        self.assertEqual(missing, [])

    def test_homepage_and_about_stay_unchanged_in_voice(self):
        home = self.client.get("/").text
        about = self.client.get("/about").text
        self.assertNotIn("put together with AI", home)
        self.assertNotIn('class="ai-disclosure"', home)
        self.assertNotIn("put together with AI", about)
        self.assertNotIn("How this page was made", about)


if __name__ == "__main__":
    unittest.main()
