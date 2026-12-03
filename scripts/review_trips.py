#!/usr/bin/env python3
"""Apply a REVIEWED trips CSV (from flag_test_trips.py). Dry run unless --apply.

Reads a CSV with a `slug` column and an `action` (or `recommended`) column:

    keep-public | private | gone-410 | 301-to-<slug>

* gone-410      adds the slug to content/gone.json; the site then answers 410.
* 301-to-<slug> adds the slug to content/redirects.json when the target is a
                live curated page and the change would not create a chain.
* private / keep-public set visibility in the quality record next to the pages.

It never deletes or rewrites a page file, and refuses curated and legacy slugs.
After --apply, commit the two content files in a PR and submit the removed URLs
in Search Console.
"""
import argparse
import os
import sys
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import trip_scan  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("csv", help="reviewed CSV")
    parser.add_argument("--pages-dir", default=os.getenv("PAGES_DIR", "/opt/render/project/src/pages"))
    parser.add_argument(
        "--index",
        default=os.getenv("INDEX_FILE") or os.path.join(os.getenv("PAGES_DIR", "/opt/render/project/src/pages"), "index.json"),
    )
    parser.add_argument("--gone", default=os.environ.get("GONE_FILE") or os.path.join(ROOT, "content", "gone.json"))
    parser.add_argument("--redirects", default=os.path.join(ROOT, "content", "redirects.json"))
    parser.add_argument("--apply", action="store_true", help="write the changes (default is a dry run)")
    args = parser.parse_args(argv)

    content_dir = os.path.join(ROOT, "content", "trips")
    protected = trip_scan._slugs(content_dir, ".json") | trip_scan._slugs(os.path.join(ROOT, "legacy_pages"), ".html")
    redirects = trip_scan._read_json(args.redirects, {})
    gone_raw = trip_scan._read_json(args.gone, {})
    gone = set(gone_raw.get("gone", []) if isinstance(gone_raw, dict) else gone_raw)
    entries, _ = trip_scan.collect(args.pages_dir, args.index, content_dir)
    live = set(protected) | {e["slug"] for e in entries if e.get("visibility") != "private" and e["slug"] not in gone}
    live -= set(redirects)
    actions, problems = trip_scan.plan_actions(trip_scan.read_reviewed(args.csv), protected, redirects, gone, live)
    for line in problems:
        print("PROBLEM", line)
    for slug, kind, target in actions:
        print("PLAN", kind, slug, target)
    if problems:
        print("Fix the problems above first; nothing was changed.")
        return 1
    if not args.apply:
        print("Dry run: nothing was changed. Re-run with --apply to write these.")
        return 0
    for line in trip_scan.apply_actions(actions, args.pages_dir, args.index, args.gone, args.redirects, now=date.today().isoformat()):
        print("DONE", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
