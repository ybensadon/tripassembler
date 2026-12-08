"""Programmatic SEO pages: "best places to visit in X for Y" and "stops between A and B".

Every page is a JSON file under content/programmatic/{best-places,between}/<slug>.json,
built on the box by a content script. Place names and coordinates come from
OpenStreetMap Nominatim and road legs from OSRM at build time; nothing here calls
a geocoder or router at request time.

A page is public only when its stored verification status is "verified" AND the
data still passes the checks below (enough geocoded places, every route leg
present). Anything else renders with noindex and stays out of the sitemap,
the hub links and the sibling lists.
"""
from __future__ import annotations

import json
import os
import re

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT_DIR, "content", "programmatic")
KINDS = ("best-places", "between")
MIN_PLACES = 4
MIN_STOPS = 4
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

_cache = {"stamp": None, "pages": None}


def _stamp():
    parts = []
    for kind in KINDS:
        folder = os.path.join(DATA_DIR, kind)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if name.endswith(".json"):
                try:
                    st = os.stat(os.path.join(folder, name))
                except OSError:
                    continue
                parts.append((kind, name, st.st_mtime_ns, st.st_size))
    return tuple(parts)


def file_path(kind, slug):
    return os.path.join(DATA_DIR, kind, slug + ".json")


def _coord_ok(item):
    try:
        lat, lon = float(item.get("lat")), float(item.get("lon"))
    except (TypeError, ValueError):
        return False
    return -90 <= lat <= 90 and -180 <= lon <= 180


def problems(page):
    """Reasons a page cannot be indexed. Empty list means verified."""
    if not isinstance(page, dict):
        return ["not a page"]
    found = []
    verification = page.get("verification") or {}
    if verification.get("status") != "verified":
        found.extend(verification.get("reasons") or ["not verified at build time"])
    geocoder = (verification.get("geocoder") or {}).get("provider") or ""
    if "Nominatim" not in geocoder:
        found.append("no geocoder provenance")
    if page.get("kind") == "best-places":
        places = [p for p in page.get("places") or [] if _coord_ok(p) and (p.get("osm") or {}).get("id")]
        if len(places) < MIN_PLACES:
            found.append(f"fewer than {MIN_PLACES} geocoded places")
    elif page.get("kind") == "between":
        stops = [p for p in page.get("stops") or [] if _coord_ok(p) and (p.get("osm") or {}).get("id")]
        if len(stops) < MIN_STOPS:
            found.append(f"fewer than {MIN_STOPS} geocoded stops")
        if not (_coord_ok(page.get("start") or {}) and _coord_ok(page.get("end") or {})):
            found.append("route endpoints not geocoded")
        route = page.get("route") or {}
        legs = route.get("legs") or []
        if len(legs) != len(page.get("stops") or []) + 1:
            found.append("missing route legs")
        for leg in legs:
            if not isinstance(leg.get("distance_m"), (int, float)) or not isinstance(leg.get("duration_s"), (int, float)):
                found.append("route leg without distance or duration")
                break
        if "OSRM" not in ((verification.get("router") or {}).get("provider") or ""):
            found.append("no router provenance")
    else:
        found.append("unknown page kind")
    # Keep order, drop repeats.
    seen, out = set(), []
    for item in found:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def load_pages():
    """{(kind, slug): page}. Cached until a data file changes."""
    stamp = _stamp()
    if _cache["stamp"] == stamp and _cache["pages"] is not None:
        return _cache["pages"]
    pages = {}
    for kind in KINDS:
        folder = os.path.join(DATA_DIR, kind)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".json"):
                continue
            slug = name[:-5]
            if not SLUG_RE.match(slug):
                continue
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    page = json.load(handle)
            except (OSError, ValueError):
                continue
            if not isinstance(page, dict) or page.get("kind") != kind or page.get("slug") != slug:
                continue
            page["_problems"] = problems(page)
            page["_verified"] = not page["_problems"]
            pages[(kind, slug)] = page
    _cache["stamp"] = stamp
    _cache["pages"] = pages
    return pages


def get(kind, slug):
    return load_pages().get((kind, (slug or "").lower()))


def is_verified(page):
    return bool(page) and bool(page.get("_verified"))


def pages(kind=None, verified_only=True):
    out = []
    for (page_kind, _slug), page in sorted(load_pages().items()):
        if kind and page_kind != kind:
            continue
        if verified_only and not is_verified(page):
            continue
        out.append(page)
    return out


def paths(verified_only=True):
    return [page["path"] for page in pages(verified_only=verified_only)]


def country_names(page):
    names = {page.get("country") or ""}
    return {name for name in names if name}


def km(meters):
    return int(round((meters or 0) / 1000.0))


def miles(meters):
    return int(round((meters or 0) / 1609.344))


def distance_text(meters):
    return f"{km(meters):,} km ({miles(meters):,} mi)"


def duration_text(seconds):
    minutes = int(round((seconds or 0) / 60.0 / 5.0) * 5) or 5
    hours, rest = divmod(minutes, 60)
    if hours and rest:
        return f"{hours} h {rest:02d} min"
    if hours:
        return f"{hours} h"
    return f"{rest} min"
