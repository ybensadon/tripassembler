"""Persistent index and social-proof files live on the pages disk. No network."""
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-index-disk-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import social_proof  # noqa: E402
import trip_scan  # noqa: E402
from sitemap_util import full_sitemap  # noqa: E402


def _write_page(pages, slug, title, words=400, extra=""):
    body = " ".join(["A coastal town itinerary with named hotels."] * max(1, words // 8))
    html = (
        "<!DOCTYPE html><html lang=\"en\"><head>"
        f"<title>{title} | TripAssembler</title></head><body>"
        f"<h1>{title}</h1><p>{body}</p>{extra}</body></html>"
    )
    os.makedirs(pages, exist_ok=True)
    path = os.path.join(pages, slug + ".html")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(html)
    return path


class PathDefaultTests(unittest.TestCase):
    def test_index_defaults_under_pages_dir(self):
        import app
        pages = "/opt/render/project/src/pages"
        self.assertEqual(app.index_path_from_env({}, pages_dir=pages), os.path.join(pages, "index.json"))
        self.assertEqual(
            app.index_path_from_env({"INDEX_FILE": "/custom/index.json"}, pages_dir=pages),
            "/custom/index.json",
        )
        self.assertEqual(
            app.index_path_from_env({"INDEX_FILE": "  "}, pages_dir=pages),
            os.path.join(pages, "index.json"),
        )

    def test_social_proof_defaults_under_pages_dir(self):
        import app
        self.assertEqual(
            os.path.dirname(os.path.abspath(social_proof.db_path())),
            os.path.abspath(app.PAGES_DIR),
        )

    def test_wiki_cache_defaults_under_pages_dir(self):
        import app
        previous = os.environ.pop("WIKI_CACHE", None)
        try:
            self.assertEqual(
                os.path.dirname(os.path.abspath(app._default_wiki_cache())),
                os.path.abspath(app.PAGES_DIR),
            )
        finally:
            if previous is not None:
                os.environ["WIKI_CACHE"] = previous

    def test_copy_if_missing_migrates_once_and_skips_same_path(self):
        import app
        root = tempfile.mkdtemp(prefix="ta-migrate-")
        src = os.path.join(root, "legacy", "index.json")
        dest = os.path.join(root, "pages", "index.json")
        os.makedirs(os.path.dirname(src))
        with open(src, "w", encoding="utf-8") as handle:
            handle.write('[{"slug": "kept"}]')
        self.assertTrue(app.copy_if_missing(src, dest))
        with open(dest, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), '[{"slug": "kept"}]')
        with open(src, "w", encoding="utf-8") as handle:
            handle.write("changed")
        self.assertFalse(app.copy_if_missing(src, dest))
        with open(dest, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), '[{"slug": "kept"}]')
        self.assertFalse(app.copy_if_missing(dest, dest))
        shutil.rmtree(root)


class PrivateListTests(unittest.TestCase):
    def test_repo_private_json_lists_the_three_retreats(self):
        import trip_quality
        path = os.path.join(ROOT, "content", "private.json")
        slugs = trip_quality.load_private(path)
        self.assertEqual(slugs, frozenset({
            "creative-retreat-in-cowell-202611271830-7616",
            "instagram-growth-retreat-in-hohenkirchen-siegertsbrunn-202611222138-3fb4",
            "seo-business-retreat-in-thurlaston-202611260515-d6c4",
        }))

    def test_load_private_skips_protected_and_missing_files(self):
        import trip_quality
        root = tempfile.mkdtemp(prefix="ta-private-")
        try:
            path = os.path.join(root, "private.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"private": ["keep-me-202611201200-abcd", "lisbon-shared-hotel-pools"]}, handle)
            self.assertEqual(
                trip_quality.load_private(path, protected={"lisbon-shared-hotel-pools"}),
                frozenset({"keep-me-202611201200-abcd"}),
            )
            self.assertEqual(trip_quality.load_private(os.path.join(root, "missing.json")), frozenset())
        finally:
            shutil.rmtree(root)


class RecoverPagesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        cls.app = app
        cls._cm = TestClient(app.app)
        cls.client = cls._cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def setUp(self):
        app = self.app
        app._meta_cache["key"] = None
        app._private_cache["key"] = None
        app._catalog["key"] = None
        app._catalog["items"] = []
        pages = app.PAGES_DIR
        os.makedirs(pages, exist_ok=True)
        for name in os.listdir(pages):
            target = os.path.join(pages, name)
            if os.path.isdir(target):
                shutil.rmtree(target)
            else:
                os.remove(target)
        if os.path.exists(app.INDEX_FILE):
            os.remove(app.INDEX_FILE)

    def sitemap(self):
        return full_sitemap(self.client).text

    def test_pre_gate_real_trip_is_re_registered_public(self):
        app = self.app
        slug = "best-coastal-towns-and-villages-in-croatia-202611292317-28c0"
        _write_page(app.PAGES_DIR, slug, "Best Coastal Towns and Villages in Croatia")
        self.assertEqual(app.recover_generated_pages(), 1)
        entry = app.load_index()[0]
        self.assertEqual(entry["slug"], slug)
        self.assertEqual(entry["visibility"], "public")
        self.assertEqual(entry["created_at"], "2026-11-29")
        self.assertIn(slug, self.sitemap())
        page = self.client.get(f"/pages/{slug}.html")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("noindex", page.text.lower())
        self.assertNotIn("x-robots-tag", {k.lower() for k in page.headers})

    def test_known_private_trip_stays_private(self):
        app = self.app
        slug = "thin-lisbon-weekend-202611211200-cd34"
        _write_page(app.PAGES_DIR, slug, "Lisbon weekend")
        app.save_quality_meta(slug, {"slug": slug, "visibility": "private", "reasons": ["short_session"]})
        self.assertEqual(app.recover_generated_pages(), 1)
        entry = {item["slug"]: item for item in app.load_index()}[slug]
        self.assertEqual(entry["visibility"], "private")
        self.assertIn("short_session", entry["reasons"])
        self.assertNotIn(slug, self.sitemap())
        self.assertIn("noindex", self.client.get(f"/pages/{slug}.html").headers["x-robots-tag"])

    def test_known_public_trip_missing_from_index_returns(self):
        app = self.app
        slug = "best-walkable-cities-to-explore-in-japan-202612020501-c5eb"
        _write_page(app.PAGES_DIR, slug, "Best Walkable Cities to Explore in Japan")
        app.save_quality_meta(slug, {"slug": slug, "title": "Best Walkable Cities to Explore in Japan", "visibility": "public"})
        self.assertEqual(app.recover_generated_pages(), 1)
        self.assertEqual(app.load_index()[0]["visibility"], "public")
        self.assertIn(slug, self.sitemap())

    def test_junk_trip_is_kept_private_and_still_flagged(self):
        app = self.app
        slug = "test-202611201200-ab12"
        _write_page(app.PAGES_DIR, slug, "test", words=20)
        self.assertEqual(app.recover_generated_pages(), 1)
        entry = app.load_index()[0]
        self.assertEqual(entry["visibility"], "private")
        self.assertNotIn(slug, self.sitemap())
        self.assertIn("noindex", self.client.get(f"/pages/{slug}.html").headers["x-robots-tag"])
        rows = {row["slug"]: row for row in trip_scan.scan(app.PAGES_DIR, app.INDEX_FILE)}
        self.assertIn(slug, rows)
        self.assertIn(rows[slug]["recommended"], {"private", "gone-410"})
        self.assertTrue(
            "test_slug" in rows[slug]["reasons"] or "thin_page" in rows[slug]["reasons"] or "placeholder_title" in rows[slug]["reasons"]
        )

    def test_curated_disk_copy_is_not_added_to_the_index(self):
        app = self.app
        slug = "lisbon-shared-hotel-pools"
        _write_page(app.PAGES_DIR, slug, "Lisbon Hotels: One Shared Rooftop Pool, No Private Ones")
        self.assertEqual(app.recover_generated_pages(), 0)
        self.assertEqual(app.load_index(), [])

    def test_existing_index_entry_is_left_alone(self):
        app = self.app
        slug = "best-wheelchair-accessible-hotels-in-chicago-202612022154-3463"
        _write_page(app.PAGES_DIR, slug, "Best Wheelchair Accessible Hotels in Chicago")
        app.save_index([{"slug": slug, "title": "Keep me", "visibility": "public", "created_at": "2026-12-02"}])
        self.assertEqual(app.recover_generated_pages(), 0)
        self.assertEqual(app.load_index()[0]["title"], "Keep me")

    def test_orphan_written_after_startup_stays_unlisted(self):
        app = self.app
        slug = "mystery-trip-202611251200-ffff"
        _write_page(app.PAGES_DIR, slug, "Mystery", words=20)
        # recover is not called: this is a file dropped after boot
        page = self.client.get(f"/pages/{slug}.html")
        self.assertEqual(page.status_code, 200)
        self.assertIn("noindex", page.headers["x-robots-tag"])
        self.assertNotIn(slug, self.sitemap())

    def test_repo_listed_retreat_already_public_is_made_private(self):
        app = self.app
        slug = "creative-retreat-in-cowell-202611271830-7616"
        _write_page(app.PAGES_DIR, slug, "Creative Retreat in Cowell")
        app.save_index([{
            "slug": slug,
            "title": "Creative Retreat in Cowell",
            "visibility": "public",
            "created_at": "2026-11-27",
        }])
        app.save_quality_meta(slug, {"slug": slug, "title": "Creative Retreat in Cowell", "visibility": "public"})
        self.assertEqual(app.recover_generated_pages(), 0)
        self.assertEqual(app.apply_listed_private(), 1)
        entry = {item["slug"]: item for item in app.load_index()}[slug]
        self.assertEqual(entry["visibility"], "private")
        self.assertIn("listed_private", entry["reasons"])
        self.assertEqual(app.apply_listed_private(), 0)
        page = self.client.get(f"/pages/{slug}.html")
        self.assertEqual(page.status_code, 200)
        self.assertIn("noindex", page.headers["x-robots-tag"])
        self.assertIn('content="noindex', page.text)
        self.assertNotIn(slug, self.sitemap())

    def test_listed_retreat_with_public_record_stays_private_on_recover(self):
        app = self.app
        slug = "seo-business-retreat-in-thurlaston-202611260515-d6c4"
        _write_page(app.PAGES_DIR, slug, "SEO Business Retreat in Thurlaston")
        app.save_quality_meta(slug, {
            "slug": slug,
            "title": "SEO Business Retreat in Thurlaston",
            "visibility": "public",
        })
        self.assertEqual(app.recover_generated_pages(), 1)
        entry = app.load_index()[0]
        self.assertEqual(entry["visibility"], "private")
        page = self.client.get(f"/pages/{slug}.html")
        self.assertEqual(page.status_code, 200)
        self.assertIn("noindex", page.headers["x-robots-tag"])
        self.assertNotIn(slug, self.sitemap())

    def test_unlisted_retreat_style_page_recovers_private(self):
        app = self.app
        slug = "yoga-retreat-in-bali-202611201200-aaaa"
        _write_page(app.PAGES_DIR, slug, "Yoga Retreat in Bali")
        self.assertEqual(app.recover_generated_pages(), 1)
        entry = app.load_index()[0]
        self.assertEqual(entry["visibility"], "private")
        self.assertIn("off_brief", entry["reasons"])
        self.assertNotIn(slug, self.sitemap())
        self.assertIn("noindex", self.client.get(f"/pages/{slug}.html").headers["x-robots-tag"])
        rows = {row["slug"]: row for row in trip_scan.scan(app.PAGES_DIR, app.INDEX_FILE)}
        self.assertEqual(rows[slug]["recommended"], "private")
        self.assertIn("off_brief", rows[slug]["reasons"])

    def test_real_trips_still_recover_public(self):
        app = self.app
        trips = [
            ("best-coastal-towns-and-villages-in-croatia-202611292317-28c0", "Best Coastal Towns and Villages in Croatia"),
            ("family-trip-through-vietnam-202611201200-14e8", "Family Trip Through Vietnam"),
            ("lisbon-apartments-with-kitchens-202611201200-f57f", "Lisbon Apartments With Kitchens"),
            ("tokyo-walkable-neighborhoods-202611201200-99cc", "Tokyo Walkable Neighborhoods"),
            ("best-wheelchair-accessible-hotels-in-chicago-202612022154-3463", "Best Wheelchair Accessible Hotels in Chicago"),
            ("best-walkable-cities-to-explore-in-japan-202612020501-c5eb", "Best Walkable Cities to Explore in Japan"),
        ]
        for slug, title in trips:
            _write_page(app.PAGES_DIR, slug, title)
        self.assertEqual(app.recover_generated_pages(), len(trips))
        by_slug = {item["slug"]: item for item in app.load_index()}
        sitemap = self.sitemap()
        for slug, title in trips:
            self.assertEqual(by_slug[slug]["visibility"], "public", slug)
            self.assertIn(slug, sitemap)
            page = self.client.get(f"/pages/{slug}.html")
            self.assertEqual(page.status_code, 200)
            self.assertNotIn("noindex", page.text.lower())
            self.assertNotIn("x-robots-tag", {k.lower() for k in page.headers})

    def test_prepare_applies_listed_private_after_recover(self):
        app = self.app
        slug = "instagram-growth-retreat-in-hohenkirchen-siegertsbrunn-202611222138-3fb4"
        _write_page(app.PAGES_DIR, slug, "Instagram Growth Retreat in Hohenkirchen-Siegertsbrunn")
        app.save_index([{
            "slug": slug,
            "title": "Instagram Growth Retreat in Hohenkirchen-Siegertsbrunn",
            "visibility": "public",
            "created_at": "2026-11-22",
        }])
        app.prepare_persistent_state()
        entry = {item["slug"]: item for item in app.load_index()}[slug]
        self.assertEqual(entry["visibility"], "private")
        page = self.client.get(f"/pages/{slug}.html")
        self.assertEqual(page.status_code, 200)
        self.assertIn("noindex", page.headers["x-robots-tag"])
        self.assertNotIn(slug, self.sitemap())

    def test_curated_slug_in_private_file_is_ignored(self):
        app = self.app
        slug = "lisbon-shared-hotel-pools"
        previous = os.environ.get("PRIVATE_FILE")
        listed = os.path.join(app.PAGES_DIR, "private-override.json")
        with open(listed, "w", encoding="utf-8") as handle:
            json.dump({"private": [slug]}, handle)
        os.environ["PRIVATE_FILE"] = listed
        app._private_cache["key"] = None
        try:
            self.assertFalse(app.is_listed_private(slug))
            self.assertEqual(app.disk_page_visibility(slug), "public")
        finally:
            if previous is None:
                os.environ.pop("PRIVATE_FILE", None)
            else:
                os.environ["PRIVATE_FILE"] = previous
            app._private_cache["key"] = None

    def test_migrate_then_recover_on_prepare(self):
        app = self.app
        root = tempfile.mkdtemp(prefix="ta-prepare-")
        legacy = os.path.join(root, "legacy-index.json")
        with open(legacy, "w", encoding="utf-8") as handle:
            json.dump([{"slug": "already-indexed-202611010101-aaaa", "visibility": "public"}], handle)
        previous = (app.LEGACY_INDEX_FILE, app.INDEX_FILE)
        dest = os.path.join(app.PAGES_DIR, "index.json")
        try:
            app.LEGACY_INDEX_FILE = legacy
            app.INDEX_FILE = dest
            slug = "best-coastal-towns-and-villages-in-croatia-202611292317-28c0"
            _write_page(app.PAGES_DIR, slug, "Best Coastal Towns and Villages in Croatia")
            app.prepare_persistent_state()
            slugs = [item["slug"] for item in app.load_index()]
            self.assertIn("already-indexed-202611010101-aaaa", slugs)
            self.assertIn(slug, slugs)
        finally:
            app.LEGACY_INDEX_FILE, app.INDEX_FILE = previous
            shutil.rmtree(root)


if __name__ == "__main__":
    unittest.main()
