"""Precompute the Related links for the programmatic pages into content/programmatic/related.json.

Run from the repo root after scripts/programmatic/build.py and build_places.py (both run it
themselves at the end), or whenever content/programmatic, content/trips or the redirects change:

    env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build_related.py

The web server reads related.json at startup instead of ranking the Related links for every
page on the first request, which took minutes of CPU on the small instance. The file stores a
hash of all its inputs (page data, places, redirects, countries, trips); if the data changed
without regenerating it, the server ignores it and computes the links in a background thread,
and pages show the ranked links without the fill step until that finishes.
tests/test_related_precomputed.py fails when the committed file is missing or stale.

Options: --check exits 1 if related.json is missing or stale, without writing anything.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, REPO)

import programmatic  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="only check that related.json is up to date")
    args = ap.parse_args(argv)
    path = programmatic.related_file_path()
    rel = os.path.relpath(path, REPO)
    if args.check:
        status = programmatic.related_precomputed_status()
        if status != "fresh":
            print(f"{rel} is {status}; run: env -u UNSPLASH_ACCESS_KEY python3 scripts/programmatic/build_related.py",
                  file=sys.stderr)
            return 1
        print(f"{rel} is up to date")
        return 0
    payload = programmatic.build_related_payload()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        handle.write("\n")
    os.replace(tmp, path)
    print(f"wrote {rel}: {len(payload['selected'])} pages, "
          f"{sum(len(v) for v in payload['extras'].values())} fill links")
    return 0


if __name__ == "__main__":
    sys.exit(main())
