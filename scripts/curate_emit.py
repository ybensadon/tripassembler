#!/usr/bin/env python3
"""Write content/trips/<slug>.json from scripts/curated_parts."""
import importlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "content", "trips")
PARTS = os.path.join(ROOT, "scripts", "curated_parts")


def main():
    print("content/trips JSON is canonical. Re-run scripts/apply_seo.py after a fresh emit.")
    sys.path.insert(0, PARTS)
    names = sorted(
        name[:-3] for name in os.listdir(PARTS)
        if name.endswith(".py") and not name.startswith("_")
    )
    trips = []
    for name in names:
        trips.extend(importlib.import_module(name).TRIPS)
    os.makedirs(OUT, exist_ok=True)
    for trip in trips:
        path = os.path.join(OUT, trip["slug"] + ".json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(trip, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
    print(f"wrote {len(trips)} trips")
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import fill_getting_there
    fill_getting_there.apply(OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
