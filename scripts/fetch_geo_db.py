#!/usr/bin/env python3
"""Download the current DB-IP Country Lite MMDB into data/.

Render's build is `pip install -r requirements.txt`, so the gzipped database is
committed. Run this script to refresh that file after a monthly DB-IP release:

    python3 scripts/fetch_geo_db.py
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
GZ_PATH = os.path.join(DATA_DIR, "dbip-country-lite.mmdb.gz")
URL = "https://download.db-ip.com/free/dbip-country-lite-{month}.mmdb.gz"


def fetch(month):
    os.makedirs(DATA_DIR, exist_ok=True)
    url = URL.format(month=month)
    tmp = GZ_PATH + ".tmp"
    urllib.request.urlretrieve(url, tmp)
    with gzip.open(tmp, "rb") as handle:
        magic = handle.read(16)
    if not magic:
        os.remove(tmp)
        raise SystemExit(f"empty database from {url}")
    os.replace(tmp, GZ_PATH)
    print(f"wrote {GZ_PATH} ({os.path.getsize(GZ_PATH)} bytes) from {url}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--month",
        default=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m"),
        help="DB-IP release month as YYYY-MM (default: current UTC month)",
    )
    args = parser.parse_args(argv)
    fetch(args.month)
    return 0


if __name__ == "__main__":
    sys.exit(main())
