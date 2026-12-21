"""Bandwidth checks: share-image size, gzip, and Cache-Control headers. No network."""
import gzip
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-bandwidth-")
os.environ["PAGES_DIR"] = os.path.join(TMP, "pages")
os.environ["INDEX_FILE"] = os.path.join(TMP, "index.json")
os.environ["WIKI_CACHE"] = os.path.join(TMP, "wiki.json")
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402

import app  # noqa: E402
import trip_photos  # noqa: E402
from test_smoke import _jpeg_size  # noqa: E402

trip_photos.BACKGROUND_TRACKING = False

PUBLIC_PAGE_CACHE = "public, max-age=300, stale-while-revalidate=3600"


class BandwidthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app.app)

    def sitemap_paths(self):
        index = self.client.get("/sitemap.xml").text
        paths = []
        for loc in re.findall(r"<loc>(.*?)</loc>", index):
            sub = loc.replace("https://www.tripassembler.com", "")
            if "/sitemaps/" in sub:
                body = self.client.get(sub).text
                paths += [u.replace("https://www.tripassembler.com", "") for u in re.findall(r"<loc>(.*?)</loc>", body)]
            else:
                paths.append(sub)
        return paths

    def first_under(self, prefix):
        for path in self.sitemap_paths():
            if path.startswith(prefix) and path != prefix:
                return path
        self.fail(f"no sitemap URL under {prefix}")

    # --- share image -----------------------------------------------------------------
    def test_share_image_is_small_jpeg_at_existing_url(self):
        image = self.client.get("/og-share.png")
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["content-type"], "image/jpeg")
        self.assertTrue(image.content.startswith(b"\xff\xd8\xff"))
        self.assertEqual(_jpeg_size(image.content), (1200, 630))
        self.assertLess(len(image.content), 150 * 1024)
        self.assertIn("max-age=86400", image.headers["cache-control"])
        self.assertFalse(os.path.exists(os.path.join(app.STATIC_DIR, "og-share.png")))
        alias = self.client.get("/og-share.jpg")
        self.assertEqual(alias.status_code, 200)
        self.assertEqual(alias.content, image.content)
        self.assertEqual(self.client.get("/static/og-share.png").status_code, 404)

    def test_share_tags_still_point_at_og_share_png(self):
        for path in ("/", "/about", self.first_under("/between/"), self.first_under("/best-places/")):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200, path)
            self.assertRegex(page.text, r'property="og:image" content="https://www\.tripassembler\.com/og-share\.png"', path)
            self.assertRegex(page.text, r'name="twitter:image" content="https://www\.tripassembler\.com/og-share\.png"', path)
            self.assertIn('property="og:image:width" content="1200"', page.text, path)
            self.assertIn('property="og:image:height" content="630"', page.text, path)

    # --- gzip ------------------------------------------------------------------------
    def test_gzip_enabled_for_html_css_and_sitemaps(self):
        self.assertTrue(any(getattr(m, "cls", None) is GZipMiddleware for m in app.app.user_middleware))
        for path in ("/", "/about", "/destinations", "/site.css", "/sitemap.xml", self.first_under("/places/")):
            response = self.client.get(path, headers={"Accept-Encoding": "gzip"})
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.headers.get("content-encoding"), "gzip", path)
            self.assertIn("accept-encoding", response.headers.get("vary", "").lower(), path)
        plain = self.client.get("/about", headers={"Accept-Encoding": "identity"})
        self.assertNotIn("content-encoding", plain.headers)
        self.assertGreater(len(plain.content), len(gzip.compress(plain.content)))

    def test_share_image_is_not_gzipped(self):
        image = self.client.get("/og-share.png", headers={"Accept-Encoding": "gzip"})
        self.assertNotEqual(image.headers.get("content-encoding"), "gzip")

    # --- cache headers ---------------------------------------------------------------
    def test_public_html_pages_get_short_public_cache(self):
        paths = ["/", "/about", "/contact", "/privacy", "/destinations", "/between", "/best-places",
                 "/where-to-stay", "/places", "/flights"]
        for prefix in ("/between/", "/best-places/", "/where-to-stay/", "/places/", "/destinations/"):
            paths.append(self.first_under(prefix))
        for path in paths:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.headers.get("cache-control"), PUBLIC_PAGE_CACHE, path)

    def test_existing_cache_policies_are_kept(self):
        trip = self.client.get(self.first_under("/pages/"))
        self.assertEqual(trip.status_code, 200)
        self.assertIn("max-age=", trip.headers.get("cache-control", ""))
        self.assertNotIn("stale-while-revalidate", trip.headers.get("cache-control", ""))
        self.assertEqual(self.client.get("/saved").headers.get("cache-control"), "public, max-age=300")
        for path in ("/sitemap.xml", "/robots.txt"):
            self.assertEqual(self.client.get(path).headers.get("cache-control"), "public, max-age=3600", path)
        for path in ("/favicon.ico", "/apple-touch-icon.png", "/logo-512.png", "/static/icon-192.png",
                     "/site.webmanifest", "/photo-credits.txt", "/site.css"):
            self.assertIn("max-age=86400", self.client.get(path).headers.get("cache-control", ""), path)
        self.assertIn("immutable", self.client.get("/vendor/maplibre-gl/maplibre-gl.js").headers.get("cache-control", ""))
        self.assertEqual(self.client.get("/healthz").headers.get("cache-control"), "no-store")

    def test_api_admin_posts_and_errors_are_not_publicly_cached(self):
        for path in ("/api/trips/cards", "/api/admin/reviews", "/healthz"):
            cc = self.client.get(path).headers.get("cache-control", "")
            self.assertNotIn("stale-while-revalidate", cc, path)
            self.assertIn("no-store", cc, path)
        for path in ("/nonexistent-page-xyz", "/pages/definitely-missing-xyz.html", "/between/definitely-missing-xyz"):
            response = self.client.get(path)
            self.assertIn(response.status_code, (404, 410), path)
            self.assertNotIn("public", response.headers.get("cache-control", ""), path)
        post = self.client.post("/assemble", data={})
        self.assertNotIn("stale-while-revalidate", post.headers.get("cache-control", ""))


if __name__ == "__main__":
    unittest.main()
