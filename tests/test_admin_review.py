"""Admin review API for visitor-generated trips. No network."""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-admin-review-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import trip_review  # noqa: E402
from sitemap_util import full_sitemap  # noqa: E402

CURATED = "lisbon-shared-hotel-pools"
SECRET = "unit-test-admin-secret"
AUTH = {"Authorization": "Bearer " + SECRET}
GOOD_INPUTS = {"origin": "Boston", "where": "Lisbon, Portugal", "budget": "$180-250/night",
               "who": "Couple", "must": "Walkable", "when": "6 nights in May", "request": "Quiet evenings"}


def lisbon(title="Lisbon on foot, six nights", location="Lisbon, Portugal", **extra):
    data = {
        "title": title,
        "location": location,
        "summary": "Six walkable nights in Lisbon.",
        "nights": 6,
        "constraints": ["Walkable"],
        "hotels": [{
            "name": "Casa Alfama", "why": "Walk to the castle", "price_range": "$180-220 per night",
            "area": "Alfama", "url": "https://www.booking.com/hotel/pt/casa-alfama.html",
        }],
        "itinerary": [{
            "day": 1, "title": "Alfama", "description": "Walk the old town.",
            "activities": ["Castle", "Fado"], "tips": "Go early.",
        }],
        "map_places": [],
    }
    data.update(extra)
    return data


class AuthGateTests(unittest.TestCase):
    def test_disabled_without_secret(self):
        self.assertEqual(trip_review.AuthGate().check("", "Bearer x", "1.1.1.1"), ("disabled", 0))

    def test_ok_unauthorized_and_lockout_expiry(self):
        gate = trip_review.AuthGate()
        self.assertEqual(gate.check("s3", "Bearer s3", "1.1.1.1", now=0)[0], "ok")
        for header in (None, "", "Bearer", "Basic s3", "Bearer wrong", "bearer  "):
            self.assertEqual(gate.check("s3", header, "1.1.1.2", now=1)[0], "unauthorized", header)
        self.assertEqual(gate.check("s3", "bearer s3", "1.1.1.1", now=2)[0], "ok")  # scheme is case-insensitive
        gate = trip_review.AuthGate()
        for i in range(8):
            self.assertEqual(gate.check("s3", "Bearer no", "9.9.9.9", now=10 + i)[0], "unauthorized")
        status, retry = gate.check("s3", "Bearer s3", "9.9.9.9", now=30)
        self.assertEqual(status, "locked")
        self.assertTrue(0 < retry <= 600)
        self.assertEqual(gate.check("s3", "Bearer s3", "8.8.8.8", now=30)[0], "ok")  # other IPs unaffected
        self.assertEqual(gate.check("s3", "Bearer s3", "9.9.9.9", now=18 + 601)[0], "ok")

    def test_good_token_resets_the_count(self):
        gate = trip_review.AuthGate()
        for i in range(7):
            gate.check("s3", "Bearer no", "7.7.7.7", now=i)
        self.assertEqual(gate.check("s3", "Bearer s3", "7.7.7.7", now=8)[0], "ok")
        for i in range(7):
            self.assertEqual(gate.check("s3", "Bearer no", "7.7.7.7", now=9 + i)[0], "unauthorized")


class ReviewApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app
        from fastapi.testclient import TestClient
        globals()["app"] = app
        cls._cm = TestClient(app.app)
        cls.client = cls._cm.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    def setUp(self):
        self.pages = os.environ["PAGES_DIR"]
        for name in os.listdir(self.pages) if os.path.isdir(self.pages) else []:
            path = os.path.join(self.pages, name)
            if os.path.isdir(path):
                import shutil
                shutil.rmtree(path)
            else:
                os.remove(path)
        if os.path.exists(os.environ["INDEX_FILE"]):
            os.remove(os.environ["INDEX_FILE"])
        os.environ["TA_ADMIN_SECRET"] = SECRET
        os.environ.pop("PRIVATE_FILE", None)
        app.ADMIN_GATE.reset()
        app.LIMITER.reset()
        app._page_mem.clear()
        app._gone_cache["key"] = None
        app._private_cache["key"] = None
        app._meta_cache["key"] = None
        self.ok = "lisbon-on-foot-202611221200-ef56"      # public, nothing wrong
        self.dup = "lisbon-on-foot-202611231200-aa11"     # public, same title and place
        self.junk = "test-202611201200-ab12"              # public, test-like
        self.priv = "rome-quiet-weekend-202611241200-bb22"  # private from the gate
        self.gib = "kyoto-temples-202611251200-cc33"      # public, gibberish inputs
        app.persist_assembly(lisbon(), [], slug=self.ok, quality={"tier": "public", "inputs": GOOD_INPUTS})
        app.persist_assembly(lisbon(), [], slug=self.dup, quality={"tier": "public", "inputs": GOOD_INPUTS})
        app.persist_assembly(lisbon(title="test", location="asdf"), [], slug=self.junk,
                             quality={"tier": "public", "inputs": {"origin": "asdf", "where": "test"}})
        app.persist_assembly(
            lisbon(title="Rome quiet weekend", location="Rome, Italy"), [], slug=self.priv,
            quality={"tier": "private", "reasons": ["short_session"], "inputs": dict(GOOD_INPUTS, where="Rome, Italy")},
        )
        app.persist_assembly(
            lisbon(title="Kyoto temples", location="Kyoto, Japan"), [], slug=self.gib,
            quality={"tier": "public", "inputs": {"origin": "Osaka", "where": "Kyoto", "must": "qwertyuiop asdfghjkl"}},
        )

    def tearDown(self):
        os.environ.pop("TA_ADMIN_SECRET", None)
        os.environ.pop("PRIVATE_FILE", None)

    # --- helpers
    def listing(self, query=""):
        response = self.client.get("/api/admin/reviews" + query, headers=AUTH)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def slugs(self, query=""):
        return [item["slug"] for item in self.listing(query)["trips"]]

    def decide(self, slug, decision, headers=AUTH):
        return self.client.post(f"/api/admin/reviews/trips/{slug}", json={"decision": decision}, headers=headers)

    def sitemap(self):
        return full_sitemap(self.client).text

    def page(self, slug):
        return self.client.get(f"/pages/{slug}.html")

    # --- auth
    def test_404_when_secret_unset(self):
        os.environ.pop("TA_ADMIN_SECRET", None)
        for response in (
            self.client.get("/api/admin/reviews", headers=AUTH),
            self.client.get("/api/admin/reviews"),
            self.client.post(f"/api/admin/reviews/trips/{self.ok}", json={"decision": "delete"}, headers=AUTH),
        ):
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.headers["cache-control"], "no-store")
        os.environ["TA_ADMIN_SECRET"] = "   "
        self.assertEqual(self.client.get("/api/admin/reviews", headers=AUTH).status_code, 404)
        self.assertEqual(self.page(self.ok).status_code, 200)  # nothing was deleted

    def test_401_for_missing_or_wrong_token(self):
        for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic " + SECRET}, {"Authorization": SECRET}):
            response = self.client.get("/api/admin/reviews", headers=headers)
            self.assertEqual(response.status_code, 401, headers)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertNotIn(SECRET, response.text)
        self.assertEqual(self.decide(self.ok, "delete", headers={}).status_code, 401)
        self.assertEqual(self.page(self.ok).status_code, 200)

    def test_lockout_after_eight_bad_tokens_and_token_never_logged(self):
        bad = {"Authorization": "Bearer wrong-token-value", "X-Forwarded-For": "203.0.113.50"}
        with self.assertLogs(level="DEBUG") as captured:
            import logging
            logging.getLogger("tripassembler").debug("keepalive")
            for _ in range(8):
                self.assertEqual(self.client.get("/api/admin/reviews", headers=bad).status_code, 401)
            locked = self.client.get("/api/admin/reviews", headers=bad)
            self.assertEqual(locked.status_code, 429)
            self.assertTrue(int(locked.headers["retry-after"]) > 0)
            right = dict(AUTH, **{"X-Forwarded-For": "203.0.113.50"})
            self.assertEqual(self.client.get("/api/admin/reviews", headers=right).status_code, 429)
            self.assertEqual(self.decide(self.ok, "delete", headers=right).status_code, 429)
            other = dict(AUTH, **{"X-Forwarded-For": "203.0.113.51"})
            self.assertEqual(self.client.get("/api/admin/reviews", headers=other).status_code, 200)
        joined = "\n".join(captured.output)
        self.assertNotIn("wrong-token-value", joined)
        self.assertNotIn(SECRET, joined)
        self.assertEqual(self.page(self.ok).status_code, 200)

    # --- list
    def test_attention_lists_private_and_flagged_public_only(self):
        data = self.listing()
        self.assertEqual(data["scope"], "attention")
        found = {item["slug"]: item for item in data["trips"]}
        self.assertEqual(set(found), {self.junk, self.priv, self.dup, self.gib})
        self.assertNotIn(self.ok, found)
        self.assertNotIn(CURATED, found)
        self.assertEqual((data["count"], data["total"]), (4, 4))

    def test_newest_first(self):
        rows = [
            {"slug": "a", "created_at": "2026-11-20", "created_ts": 1, "needs_attention": True},
            {"slug": "b", "created_at": "2026-11-22", "created_ts": 5, "needs_attention": True},
            {"slug": "c", "created_at": "2026-11-22", "created_ts": 9, "needs_attention": True},
            {"slug": "d", "created_at": "2026-11-23", "created_ts": None, "needs_attention": False},
        ]
        picked, total = trip_review.select(rows, "attention", 2)
        self.assertEqual(([r["slug"] for r in picked], total), (["c", "b"], 3))
        self.assertEqual([r["slug"] for r in trip_review.select(rows, "all", 10)[0]], ["d", "c", "b", "a"])

    def test_item_fields(self):
        item = {i["slug"]: i for i in self.listing()["trips"]}[self.priv]
        self.assertEqual(item["url"], f"https://www.tripassembler.com/pages/{self.priv}.html")
        self.assertEqual(item["tier"], "private")
        self.assertIn("short_session", item["reasons"])
        self.assertEqual(item["title"], "Rome quiet weekend")
        self.assertEqual(item["created_at"][:2], "20")
        self.assertEqual((item["from"], item["to"], item["request"]), ("Boston", "Rome, Italy", "Quiet evenings"))
        self.assertEqual(item["inputs"]["budget"], "$180-250/night")
        self.assertGreaterEqual(item["stops"], 1)
        self.assertTrue(0 < len(item["excerpt"]) <= trip_review.EXCERPT_CHARS)
        self.assertNotIn("<", item["excerpt"])
        self.assertIsNone(item["decision"])
        for key in ("ip_hash", "session_hash", "fingerprint"):
            self.assertNotIn(key, item)

    def test_reasons_use_the_existing_heuristics(self):
        found = {i["slug"]: i for i in self.listing()["trips"]}
        self.assertIn("near_duplicate", found[self.dup]["reasons"])
        for reason in ("placeholder_title", "test_slug", "test_like"):
            self.assertIn(reason, found[self.junk]["reasons"])
        self.assertIn("gibberish", found[self.gib]["reasons"])
        self.assertEqual(found[self.junk]["tier"], "public")

    def test_scope_all_and_limit(self):
        everything = self.slugs("?scope=all")
        self.assertEqual(set(everything), {self.ok, self.dup, self.junk, self.priv, self.gib})
        self.assertNotIn(CURATED, everything)
        data = self.listing("?scope=all&limit=2")
        self.assertEqual((data["count"], data["total"], data["limit"]), (2, 5, 2))
        self.assertEqual(self.client.get("/api/admin/reviews?scope=bogus", headers=AUTH).status_code, 422)
        self.assertEqual(self.client.get("/api/admin/reviews?limit=abc", headers=AUTH).status_code, 422)
        self.assertEqual(self.client.get("/api/admin/reviews?limit=0", headers=AUTH).status_code, 422)

    def test_responses_are_no_store_and_noindex(self):
        for response in (
            self.client.get("/api/admin/reviews", headers=AUTH),
            self.decide(self.priv, "keep_private"),
            self.client.get("/api/admin/reviews"),
        ):
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertIn("noindex", response.headers["x-robots-tag"])

    def test_not_in_sitemap_or_robots(self):
        self.assertNotIn("admin", self.sitemap())
        robots = self.client.get("/robots.txt").text
        self.assertNotIn("admin", robots)
        self.assertIn("Disallow: /api/", robots)

    # --- decisions
    def test_publish_makes_a_private_trip_indexable_and_listed(self):
        self.assertNotIn(self.priv, self.sitemap())
        before = self.page(self.priv)
        self.assertIn("noindex", before.headers.get("x-robots-tag", ""))
        self.assertIn("noindex", before.text)
        response = self.decide(self.priv, "publish")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual((body["slug"], body["decision"], body["tier"]), (self.priv, "publish", "public"))
        self.assertRegex(body["decided_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        after = self.page(self.priv)
        self.assertEqual(after.status_code, 200)
        self.assertNotIn("noindex", after.headers.get("x-robots-tag", ""))
        self.assertNotIn('content="noindex"', after.text)
        with open(os.path.join(self.pages, self.priv + ".html"), encoding="utf-8") as handle:
            self.assertNotIn("noindex", handle.read())
        self.assertIn(f"/pages/{self.priv}.html", self.sitemap())
        self.assertIn(self.priv, [e["slug"] for e in app.generated_entries()])  # related and popular lists read this
        with open(os.path.join(self.pages, ".trip-quality.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)[self.priv]["visibility"], "public")
        with open(app.INDEX_FILE, encoding="utf-8") as handle:
            self.assertEqual({i["slug"]: i for i in json.load(handle)}[self.priv]["visibility"], "public")
        self.assertNotIn(self.priv, self.slugs())  # decided: out of the queue
        item = {i["slug"]: i for i in self.listing("?scope=all")["trips"]}[self.priv]
        self.assertEqual(item["decision"]["decision"], "publish")
        self.assertEqual(item["tier"], "public")

    def test_keep_private_keeps_noindex_and_out_of_lists(self):
        self.assertIn(f"/pages/{self.dup}.html", self.sitemap())
        response = self.decide(self.dup, "keep_private")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["tier"], "private")
        page = self.page(self.dup)
        self.assertEqual(page.status_code, 200)
        self.assertIn("noindex", page.headers.get("x-robots-tag", ""))
        self.assertIn('content="noindex"', page.text)
        self.assertNotIn(f"/pages/{self.dup}.html", self.sitemap())
        self.assertNotIn(self.dup, [e["slug"] for e in app.generated_entries()])
        self.assertNotIn(self.dup, self.slugs())  # not re-queued
        # A private trip that was already private stays private and is dequeued too.
        self.assertEqual(self.decide(self.priv, "keep_private").status_code, 200)
        self.assertNotIn(self.priv, self.slugs())
        self.assertIn("noindex", self.page(self.priv).headers.get("x-robots-tag", ""))

    def test_delete_returns_410_with_a_persistent_tombstone(self):
        self.assertEqual(self.page(self.junk).status_code, 200)
        response = self.decide(self.junk, "delete")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["decision"], "delete")
        self.assertEqual(self.page(self.junk).status_code, 410)
        self.assertEqual(self.client.get(f"/pages/{self.junk}").status_code, 410)
        self.assertNotIn(self.junk, self.sitemap())
        self.assertNotIn(self.junk, [e["slug"] for e in app.generated_entries(include_private=True)])
        self.assertNotIn(self.junk, self.slugs("?scope=all"))
        # Tombstone is on the pages disk, the page file is not deleted.
        tombstones = os.path.join(self.pages, ".trip-review.json")
        with open(tombstones, encoding="utf-8") as handle:
            record = json.load(handle)["decisions"][self.junk]
        self.assertEqual(record["decision"], "delete")
        self.assertRegex(record["at"], r"^\d{4}-\d\d-\d\dT")
        self.assertTrue(os.path.isfile(os.path.join(self.pages, self.junk + ".html")))
        # Survives a cold start of the in-memory caches.
        app._gone_cache["key"] = None
        app._page_mem.clear()
        self.assertEqual(self.page(self.junk).status_code, 410)
        # It is not re-registered by recovery, and deleting again is harmless.
        app.recover_generated_pages()
        self.assertNotIn(self.junk, [e["slug"] for e in app.generated_entries(include_private=True)])
        again = self.decide(self.junk, "delete")
        self.assertEqual((again.status_code, again.json().get("already")), (200, True))
        self.assertEqual(self.decide(self.junk, "publish").status_code, 409)
        self.assertEqual(self.page(self.junk).status_code, 410)

    def test_decisions_are_recorded_and_not_requeued(self):
        for slug, decision in ((self.junk, "delete"), (self.priv, "keep_private"), (self.dup, "publish"), (self.gib, "keep_private")):
            self.assertEqual(self.decide(slug, decision).status_code, 200)
        self.assertEqual(self.slugs(), [])
        self.assertEqual(self.listing()["total"], 0)
        decisions = trip_review.load_decisions(self.pages)
        self.assertEqual({s: r["decision"] for s, r in decisions.items()},
                         {self.junk: "delete", self.priv: "keep_private", self.dup: "publish", self.gib: "keep_private"})
        self.assertTrue(all(r["at"] for r in decisions.values()))
        # A person can change their mind later.
        self.assertEqual(self.decide(self.priv, "publish").status_code, 200)
        self.assertEqual(trip_review.load_decisions(self.pages)[self.priv]["decision"], "publish")

    def test_curated_slugs_are_refused(self):
        for decision in ("publish", "keep_private", "delete"):
            response = self.decide(CURATED, decision)
            self.assertEqual(response.status_code, 422, decision)
        self.assertEqual(self.page(CURATED).status_code, 200)
        self.assertNotIn(CURATED, trip_review.load_decisions(self.pages))
        self.assertNotIn(CURATED, app.gone_slugs())
        self.assertEqual(self.decide(CURATED.upper(), "delete").status_code, 422)

    def test_validation_and_unknown_slugs(self):
        url = f"/api/admin/reviews/trips/{self.ok}"
        self.assertEqual(self.client.post(url, json={"decision": "nuke"}, headers=AUTH).status_code, 422)
        self.assertEqual(self.client.post(url, json={}, headers=AUTH).status_code, 422)
        self.assertEqual(self.client.post(url, content="not json", headers=AUTH).status_code, 422)
        self.assertEqual(self.client.post(url, json=["delete"], headers=AUTH).status_code, 422)
        self.assertEqual(self.decide("no-such-trip-202601010000-abcd", "delete").status_code, 404)
        self.assertEqual(self.decide("bad..slug", "delete").status_code, 404)
        self.assertEqual(self.page(self.ok).status_code, 200)
        self.assertEqual(trip_review.load_decisions(self.pages), {})

    def test_publish_refuses_a_repo_listed_private_slug(self):
        path = os.path.join(TMP, "private.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"private": [self.priv]}, handle)
        os.environ["PRIVATE_FILE"] = path
        app._private_cache["key"] = None
        response = self.decide(self.priv, "publish")
        self.assertEqual((response.status_code, response.json()["error"]), (409, "listed_private"))
        self.assertIn("noindex", self.page(self.priv).headers.get("x-robots-tag", ""))
        self.assertEqual(self.decide(self.priv, "keep_private").status_code, 200)

    def test_inputs_are_kept_in_the_quality_record_not_the_index(self):
        with open(os.path.join(self.pages, ".trip-quality.json"), encoding="utf-8") as handle:
            meta = json.load(handle)
        self.assertEqual(meta[self.ok]["inputs"]["origin"], "Boston")
        with open(app.INDEX_FILE, encoding="utf-8") as handle:
            for item in json.load(handle):
                self.assertNotIn("inputs", item)
        cleaned = trip_review.clean_inputs({"origin": " Boston ", "where": "Lisbon", "budget": "", "extra": "x"}, "hi  there")
        self.assertEqual(cleaned, {"origin": "Boston", "where": "Lisbon", "request": "hi there"})

    def test_old_trips_without_inputs_still_list(self):
        meta_path = os.path.join(self.pages, ".trip-quality.json")
        with open(meta_path, encoding="utf-8") as handle:
            meta = json.load(handle)
        for record in meta.values():
            record.pop("inputs", None)
        with open(meta_path, "w", encoding="utf-8") as handle:
            json.dump(meta, handle)
        app._meta_cache["key"] = None
        item = {i["slug"]: i for i in self.listing()["trips"]}[self.priv]
        self.assertIsNone(item["inputs"])
        self.assertEqual((item["from"], item["to"], item["request"]), (None, None, None))
        self.assertEqual(item["location"], "Rome, Italy")


if __name__ == "__main__":
    unittest.main()
