#!/usr/bin/env python3
"""Report visitor-generated trips that look like tests, throwaways or thin pages.

READ ONLY. This script never deletes, edits or moves anything: it reads the
index, the quality records and the page files, then prints a CSV for review
(slug, title, location, created_at, reasons, recommended action). Curated and
legacy pages are skipped. Run it on Render (shell) or against a copy:

    python3 scripts/flag_test_trips.py > trips-review.csv
    python3 scripts/flag_test_trips.py --pages-dir /path/pages --index /path/index.json

After a person edits the "recommended" column, scripts/review_trips.py can
apply the reviewed file (dry run by default).
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import trip_scan  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pages-dir", default=os.getenv("PAGES_DIR", "/opt/render/project/src/pages"))
    parser.add_argument(
        "--index",
        default=os.getenv("INDEX_FILE") or os.path.join(os.getenv("PAGES_DIR", "/opt/render/project/src/pages"), "index.json"),
    )
    parser.add_argument("--out", help="write the CSV here instead of stdout (refuses paths inside the pages dir)")
    args = parser.parse_args(argv)

    redirects = trip_scan._read_json(os.path.join(ROOT, "content", "redirects.json"), {})
    gone_raw = trip_scan._read_json(os.environ.get("GONE_FILE") or os.path.join(ROOT, "content", "gone.json"), [])
    gone = set(gone_raw.get("gone", []) if isinstance(gone_raw, dict) else gone_raw)
    rows = trip_scan.scan(args.pages_dir, args.index, redirects=redirects, gone=gone)
    if args.out:
        out_real = os.path.realpath(args.out)
        if out_real.startswith(os.path.realpath(args.pages_dir) + os.sep) or out_real == os.path.realpath(args.index):
            parser.error("--out must not be inside the pages dir or be the index file")
        with open(args.out, "w", newline="", encoding="utf-8") as handle:
            trip_scan.write_csv(rows, handle)
    else:
        trip_scan.write_csv(rows, sys.stdout)
    print("scanned %d generated trips: %s" % (len(rows), json.dumps(trip_scan.summarize(rows), sort_keys=True)), file=sys.stderr)
    print("read-only: nothing was changed.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
