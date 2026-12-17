"""Precomputed Related links (content/programmatic/related.json) and the background warm-up fallback."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tripassembler-related-pre-")
os.environ.setdefault("PAGES_DIR", os.path.join(TMP, "pages"))
os.environ.setdefault("INDEX_FILE", os.path.join(TMP, "index.json"))
os.environ.setdefault("WIKI_CACHE", os.path.join(TMP, "wiki.json"))
os.environ.setdefault("OPENAI_API_KEY", "test-key")
os.environ.setdefault("BASE_URL", "https://www.tripassembler.com")
os.environ.pop("UNSPLASH_ACCESS_KEY", None)
sys.path.insert(0, ROOT)

import programmatic  # noqa: E402

SCRIPT = os.path.join(ROOT, "scripts", "programmatic", "build_related.py")
REGENERATE = "env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build_related.py"


def run_script(*args):
    env = dict(os.environ)
    env.pop("UNSPLASH_ACCESS_KEY", None)
    return subprocess.run([sys.executable, SCRIPT, *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=600)


class RelatedPrecomputedTests(unittest.TestCase):
    def setUp(self):
        self.real_dir = programmatic.DATA_DIR
        programmatic.reset_data_caches()

    def tearDown(self):
        programmatic.DATA_DIR = self.real_dir
        programmatic.reset_data_caches()
        thread = programmatic._related_state.get("thread")
        if thread is not None and thread.is_alive():
            thread.join(timeout=600)
        programmatic._related_state.update(warming=False, thread=None)

    def use_copy(self):
        tmp = tempfile.mkdtemp(prefix="related-copy-", dir=TMP)
        shutil.copytree(self.real_dir, os.path.join(tmp, "programmatic"))
        programmatic.DATA_DIR = os.path.join(tmp, "programmatic")
        programmatic.reset_data_caches()
        return programmatic.DATA_DIR

    def computed_links(self):
        """related() for every page, computed from the data (no precomputed file)."""
        path = programmatic.related_file_path()
        if os.path.exists(path):
            os.remove(path)
        programmatic.reset_data_caches()
        return {p["path"]: programmatic.related(p) for p in programmatic.pages(verified_only=False)}

    def test_committed_related_json_is_present_and_fresh(self):
        status = programmatic.related_precomputed_status()
        self.assertEqual(status, "fresh", f"content/programmatic/related.json is {status}; run: {REGENERATE}")
        check = run_script("--check")
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_precomputed_links_equal_links_computed_from_the_data(self):
        with open(programmatic.related_file_path(), encoding="utf-8") as handle:
            stored = json.load(handle)
        expected = programmatic.build_related_payload()
        self.assertEqual(stored["selected"], expected["selected"], f"stale Related links; run: {REGENERATE}")
        self.assertEqual(stored["extras"], expected["extras"], f"stale Related links; run: {REGENERATE}")

    def test_related_reads_the_file_instead_of_computing(self):
        original = programmatic._compute_topup

        def boom():
            raise AssertionError("Related links were computed at runtime")

        programmatic._compute_topup = boom
        try:
            programmatic.reset_data_caches()
            self.assertTrue(programmatic._load_precomputed_related())
            page = programmatic.pages("best-places")[0]
            self.assertTrue(programmatic.related(page))
        finally:
            programmatic._compute_topup = original

    def test_stale_file_is_ignored_and_links_are_computed(self):
        folder = self.use_copy()
        computed = self.computed_links()
        # Write a fresh file for the copy, then change the data so the file no longer matches.
        payload = programmatic.build_related_payload()
        with open(programmatic.related_file_path(), "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        self.assertEqual(programmatic.related_precomputed_status(), "fresh")
        src = os.path.join(folder, "best-places", "fiji-with-kids.json")
        with open(src, encoding="utf-8") as handle:
            page = json.load(handle)
        page.update(slug="fiji-for-hikers", path="/best-places/fiji-for-hikers", criterion="hiking")
        with open(os.path.join(folder, "best-places", "fiji-for-hikers.json"), "w", encoding="utf-8") as handle:
            json.dump(page, handle)
        programmatic.reset_data_caches()
        self.assertEqual(programmatic.related_precomputed_status(), "stale")
        self.assertFalse(programmatic._load_precomputed_related())
        fresh = self.computed_links()
        self.assertNotEqual(computed, fresh)
        with open(programmatic.related_file_path(), "w", encoding="utf-8") as handle:
            json.dump(payload, handle)  # the old file, now stale
        programmatic.reset_data_caches()
        got = {p["path"]: programmatic.related(p) for p in programmatic.pages(verified_only=False)}
        self.assertEqual(got, fresh)

    def test_requests_during_background_warmup_get_ranked_links_without_blocking(self):
        self.use_copy()
        os.remove(programmatic.related_file_path())
        programmatic.reset_data_caches()
        release = threading.Event()
        original = programmatic._compute_topup

        def slow():
            release.wait(timeout=300)
            original()

        programmatic._compute_topup = slow
        try:
            self.assertEqual(programmatic.start_related_warmup(), "missing")
            self.assertTrue(programmatic._related_warming())
            page = programmatic.pages("best-places")[0]
            started = time.time()
            links = programmatic.related(page)
            self.assertLess(time.time() - started, 5.0)
            programmatic._RELATED_PASS["base"] = True
            try:
                self.assertEqual(links, programmatic._related_select(page))
            finally:
                programmatic._RELATED_PASS["base"] = False
            release.set()
            programmatic._related_state["thread"].join(timeout=600)
            self.assertFalse(programmatic._related_warming())
            self.assertTrue(programmatic._topup_ready())
        finally:
            release.set()
            programmatic._compute_topup = original

    def test_startup_loads_the_fresh_file_without_a_thread(self):
        programmatic.reset_data_caches()
        self.assertEqual(programmatic.start_related_warmup(), "fresh")
        self.assertTrue(programmatic._topup_ready())
        self.assertFalse(programmatic._related_warming())

    def test_stamp_memo_sees_added_pages_and_reset(self):
        folder = self.use_copy()
        before = len(programmatic.load_pages())
        src = os.path.join(folder, "best-places", "fiji-with-kids.json")
        with open(src, encoding="utf-8") as handle:
            page = json.load(handle)
        page.update(slug="fiji-for-hikers", path="/best-places/fiji-for-hikers", criterion="hiking")
        with open(os.path.join(folder, "best-places", "fiji-for-hikers.json"), "w", encoding="utf-8") as handle:
            json.dump(page, handle)
        self.assertEqual(len(programmatic.load_pages()), before + 1)
        # An in-place edit of an existing file is picked up after the caches are reset,
        # as tests do after rewriting a page.
        target = os.path.join(folder, "best-places", "fiji-for-hikers.json")
        page["verification"] = {"status": "rejected", "reasons": ["test"]}
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(page, handle)
        programmatic._cache.update(stamp=None, pages=None)
        self.assertFalse(programmatic.is_verified(programmatic.get("best-places", "fiji-for-hikers")))


if __name__ == "__main__":
    unittest.main()
