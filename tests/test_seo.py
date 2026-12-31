"""SEO fundamentals: dates, contact, Favorites, lazy maps, homepage typography."""
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Use setdefault and import app lazily so test_smoke can still be the
# module that pins PAGES_DIR before app is loaded.
TMP = tempfile.mkdtemp(prefix="tripassembler-seo-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
os.environ.pop("SITE_OWNER_NAME", None)
os.environ.pop("CONTACT_EMAIL", None)
sys.path.insert(0, ROOT)

import page_dates
from sitemap_util import full_sitemap  # noqa: E402


def title_text(html):
    match = re.search(r"<title>(.*?)</title>", html, re.S)
    return match.group(1).strip() if match else ""


def article_node(html):
    for raw in re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, re.S | re.I
    ):
        try:
            data = json.loads(raw.strip().replace("<\\/", "</"))
        except ValueError:
            continue
        nodes = data.get("@graph") if isinstance(data, dict) else [data]
        if not isinstance(nodes, list):
            nodes = [nodes]
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") == "Article":
                return node
    return None


def sitemap_lastmod(xml, loc):
    pattern = re.escape(loc)
    match = re.search(
        rf"<url><loc>{pattern}</loc>(?:<lastmod>([^<]+)</lastmod>)?</url>",
        xml,
    )
    if not match:
        return None
    return match.group(1)


class SeoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        import trip_view
        from fastapi.testclient import TestClient
        globals()["app"] = app
        globals()["trip_view"] = trip_view
        cls.client = TestClient(app.app)

    def setUp(self):
        os.environ.pop("SITE_OWNER_NAME", None)
        os.environ.pop("CONTACT_EMAIL", None)

    def test_page_dates_manifest_matches_files(self):
        self.assertTrue(page_dates.manifest_is_current())
        published, modified = page_dates.for_trip("lisbon-shared-hotel-pools")
        self.assertEqual(modified, "2026-11-30")
        self.assertLessEqual(published, modified)
        self.assertNotEqual(modified, "2026-11-22")

    def test_sitemap_uses_real_lastmod_and_includes_contact(self):
        xml = full_sitemap(self.client).text
        self.assertIn("2026-11-30", xml)
        self.assertNotIn("2026-11-22", xml)
        self.assertIn("https://www.tripassembler.com/contact", xml)
        self.assertEqual(
            sitemap_lastmod(xml, "https://www.tripassembler.com/pages/lisbon-shared-hotel-pools.html"),
            "2026-11-30",
        )
        home = sitemap_lastmod(xml, "https://www.tripassembler.com/")
        dest = sitemap_lastmod(xml, "https://www.tripassembler.com/destinations")
        lisbon = sitemap_lastmod(xml, "https://www.tripassembler.com/destinations/lisbon")
        self.assertGreaterEqual(home, "2026-11-30")
        self.assertEqual(home, dest)
        self.assertNotEqual(home, "2026-11-22")
        self.assertEqual(lisbon, "2026-12-01")
        self.assertEqual(
            sitemap_lastmod(xml, "https://www.tripassembler.com/about"),
            page_dates.for_page("about"),
        )
        self.assertEqual(
            sitemap_lastmod(xml, "https://www.tripassembler.com/contact"),
            page_dates.for_page("contact"),
        )
        self.assertEqual(
            sitemap_lastmod(xml, "https://www.tripassembler.com/privacy"),
            "2026-11-30",
        )

    def test_trip_page_updated_line_matches_article_dates(self):
        page = self.client.get("/pages/amsterdam-canal-belt-walkable.html")
        self.assertEqual(page.status_code, 200)
        published, modified = page_dates.for_trip("amsterdam-canal-belt-walkable")
        self.assertIn(f'<time datetime="{published}">Created {page_dates.format_display(published)}</time>', page.text)
        self.assertIn('class="hero-updated"', page.text)
        self.assertNotIn(">Updated ", page.text)
        article = article_node(page.text)
        self.assertIsNotNone(article)
        self.assertEqual(article.get("dateModified"), modified)
        self.assertEqual(article.get("datePublished"), published)

    def test_hub_shows_updated_from_latest_trip(self):
        page = self.client.get("/destinations/lisbon")
        self.assertEqual(page.status_code, 200)
        published, modified = app.trip_dates_span(app.destination_groups()["lisbon"]["trips"])
        self.assertEqual(modified, "2026-12-01")
        self.assertNotIn(">Created ", page.text)
        self.assertNotIn(">Updated ", page.text)
        self.assertIn(f'"datePublished": "{published}"', page.text)
        self.assertIn(f'"dateModified": "{modified}"', page.text)

    def test_contact_and_about_hide_placeholders_by_default(self):
        contact = self.client.get("/contact")
        self.assertEqual(contact.status_code, 200)
        self.assertIn("<h1>Contact TripAssembler</h1>", contact.text)
        self.assertIn('rel="canonical" href="https://www.tripassembler.com/contact"', contact.text)
        self.assertIn("no public inbox", contact.text)
        self.assertNotIn("mailto:", contact.text)
        self.assertNotIn("SITE_OWNER_NAME", contact.text)
        self.assertNotIn("placeholder", contact.text.casefold())
        about = self.client.get("/about")
        self.assertEqual(about.status_code, 200)
        self.assertNotIn("Who&rsquo;s behind TripAssembler", about.text)
        self.assertNotIn("mailto:", about.text)
        for path in ("/", "/about", "/contact", "/privacy", "/destinations"):
            text = self.client.get(path).text
            self.assertIn('href="/contact"', text, path)
            self.assertIn("google-add-preferred-source-btn", text, path)
            self.assertIn("news.google.com/swg/js/v1/publisher.js", text, path)

    def test_contact_and_about_show_name_and_email_when_set(self):
        os.environ["SITE_OWNER_NAME"] = "Ada Example"
        os.environ["CONTACT_EMAIL"] = "hello@example.com"
        try:
            contact = self.client.get("/contact")
            about = self.client.get("/about")
        finally:
            os.environ.pop("SITE_OWNER_NAME", None)
            os.environ.pop("CONTACT_EMAIL", None)
        self.assertIn("Ada Example", contact.text)
        self.assertIn('href="mailto:hello@example.com"', contact.text)
        self.assertIn("hello@example.com", contact.text)
        self.assertNotIn("no public inbox", contact.text)
        self.assertIn("Who&rsquo;s behind TripAssembler", about.text)
        self.assertIn("Ada Example", about.text)
        for text in (about.text, contact.text):
            self.assertNotIn("put together with AI", text)
        self.assertNotIn("visits or tests", about.text)
        self.assertNotIn("haven't visited", about.text)
        self.assertIn('href="mailto:hello@example.com"', about.text)

    def test_contact_rejects_malformed_email(self):
        os.environ["CONTACT_EMAIL"] = "not-an-email"
        os.environ["SITE_OWNER_NAME"] = ""
        try:
            contact = self.client.get("/contact")
        finally:
            os.environ.pop("CONTACT_EMAIL", None)
        self.assertNotIn("mailto:", contact.text)
        self.assertIn("no public inbox", contact.text)

    def test_homepage_title_and_hero_alt(self):
        text = self.client.get("/").text
        title = title_text(text)
        self.assertEqual(title, "AI Trip Planner for Custom Trips | TripAssembler")
        self.assertLessEqual(len(title), 60)
        self.assertNotIn("Santorini, Greece: Santorini, Greece", text)
        self.assertIn('alt="Santorini, Greece"', text)

    def test_map_is_lazy_and_self_hosted(self):
        assembly = {
            "title": "Kyoto garden hotels",
            "location": "Kyoto, Japan",
            "summary": "A short stay.",
            "itinerary": [{"day": 1, "title": "Arrive", "description": "Walk from the station."}],
            "map_places": [
                {
                    "name": "Kyoto Station",
                    "city": "Kyoto",
                    "country": "Japan",
                    "lat": 34.985,
                    "lng": 135.758,
                }
            ],
        }
        records = app._clean_records(assembly["map_places"], assembly["location"])
        page = app.build_trip_html(assembly, records, "pins-kyoto")
        self.assertNotIn("unpkg.com/maplibre", page)
        self.assertNotIn('href="https://unpkg.com/maplibre-gl', page)
        self.assertNotIn("<link rel=\"stylesheet\" href=\"https://unpkg.com/maplibre-gl", page)
        self.assertNotIn('src="https://unpkg.com/maplibre-gl', page)
        self.assertIn('id="trip-map-loader"', page)
        self.assertIn('id="trip-map-script"', page)
        self.assertIn("window.__taInitTripMap", page)
        self.assertIn("/vendor/maplibre-gl/maplibre-gl.js", page)
        self.assertIn("/vendor/maplibre-gl/maplibre-gl.css", page)
        self.assertIn('id="trip-map-data"', page)
        # The library itself is not fetched until the map is in view.
        self.assertNotIn('rel="stylesheet" href="/vendor/maplibre-gl/maplibre-gl.css"', page.split("<body", 1)[0])
        css = self.client.get("/vendor/maplibre-gl/maplibre-gl.css")
        js = self.client.get("/vendor/maplibre-gl/maplibre-gl.js")
        self.assertEqual(css.status_code, 200)
        self.assertIn("text/css", css.headers.get("content-type", ""))
        self.assertEqual(js.status_code, 200)
        self.assertIn("javascript", js.headers.get("content-type", ""))
        missing = self.client.get("/vendor/maplibre-gl/secret.js")
        self.assertEqual(missing.status_code, 404)

    def test_stored_page_gets_lazy_map_and_dates(self):
        stale = """<!DOCTYPE html><html><head>
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Article","headline":"Canal Belt Hotels, Amsterdam on Foot"}]}</script>
<link rel="stylesheet" href="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.css">
</head><body>
<h1 class="trip-title">Canal Belt Hotels, Amsterdam on Foot</h1>
<script type="application/json" id="trip-map-data">{"points":[]}</script>
<script src="https://unpkg.com/maplibre-gl@4.7.1/dist/maplibre-gl.js"></script>
</body></html>"""
        out = app.finish_served_page("amsterdam-canal-belt-walkable", stale)
        self.assertNotIn("unpkg.com/maplibre", out)
        self.assertIn('id="trip-map-loader"', out)
        published, modified = page_dates.for_trip("amsterdam-canal-belt-walkable")
        self.assertIn(f"Created {page_dates.format_display(published)}", out)
        self.assertNotIn("Updated November 30, 2026", out)
        article = article_node(out)
        self.assertEqual(article.get("dateModified"), modified)
        self.assertEqual(article.get("datePublished"), published)
        self.assertIn('href="/contact"', out)
        self.assertIn("google-add-preferred-source-btn", out)


if __name__ == "__main__":
    unittest.main()
