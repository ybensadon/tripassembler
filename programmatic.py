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


# ---- Hubs, breadcrumbs and Related links (all derived from the page data) ----

COUNTRIES_PATH = os.path.join(ROOT_DIR, "content", "programmatic", "countries.json")
HUB_PAGE_SIZE = 30
HUB_MIN_CHILDREN = 2  # a hub with fewer indexable children is thin: noindex and left out of links
RELATED_CAP = 12
INDEX_LABEL = {"best-places": "Best places to visit", "between": "Road trip stops"}
INDEX_PATH = {"best-places": "/best-places", "between": "/between"}

# criteria value -> (hub slug after "for-", heading tail). Unknown values fall back to the slug.
CRITERIA = {
    "kids": ("kids", "with Kids"),
    "hiking": ("hikers", "for Hikers"),
    "couples-romantic": ("couples", "for Couples"),
    "first-timers": ("first-timers", "for First Timers"),
    "beaches": ("beaches", "for Beaches"),
    "nature-scenic": ("nature-lovers", "for Nature Lovers"),
    "winter": ("winter", "in Winter"),
    "summer": ("summer", "in Summer"),
    "autumn": ("autumn", "in Autumn"),
    "wildlife": ("wildlife", "for Wildlife"),
    "budget": ("budget-travel", "on a Budget"),
    "food": ("foodies", "for Foodies"),
    "nightlife": ("nightlife", "for Nightlife"),
    "solo": ("solo-travelers", "for Solo Travelers"),
    "water-sports": ("water-sports", "for Water Sports"),
    "digital-nomads": ("digital-nomads", "for Digital Nomads"),
    "skiing": ("skiing", "for Skiing"),
    "off-the-beaten-path": ("off-the-beaten-path", "Off the Beaten Path"),
    "pets": ("pets", "with Pets"),
    "history-culture": ("history-lovers", "for History Lovers"),
    "adventure": ("adventure", "for Adventure"),
    "wine": ("wine-lovers", "for Wine Lovers"),
}
for _m in ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december"):
    CRITERIA["month-" + _m] = (_m, "in " + _m.capitalize())

_countries_cache = {"stamp": None, "data": None}


def slugify(text):
    import unicodedata
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")


def countries():
    try:
        stamp = os.stat(COUNTRIES_PATH).st_mtime_ns
    except OSError:
        stamp = None
    if _countries_cache["stamp"] != stamp or _countries_cache["data"] is None:
        data = {}
        if stamp is not None:
            try:
                with open(COUNTRIES_PATH, encoding="utf-8") as handle:
                    data = (json.load(handle) or {}).get("countries") or {}
            except (OSError, ValueError):
                data = {}
        _countries_cache.update(stamp=stamp, data=data)
    return _countries_cache["data"]


def country_label(name):
    info = countries().get(name) or {}
    return info.get("label") or name


def country_for_code(cc):
    for name, info in countries().items():
        if info.get("cc") and info.get("cc") == cc:
            return name
    return None


def criterion_parts(page):
    return [p for p in str(page.get("criterion") or "general").split("+") if p]


def criterion_hub(part):
    """(slug, heading tail) for a criterion, or None for general lists."""
    if part == "general":
        return None
    slug, tail = CRITERIA.get(part, (slugify(part), part.replace("-", " ").title()))
    return "for-" + slug, tail


def page_countries(page):
    """Countries a page belongs to: its own country, plus route endpoint countries for between pages."""
    out = []
    if page.get("country"):
        out.append(page["country"])
    if page.get("kind") == "between":
        for side in ("start", "end"):
            name = country_for_code((page.get(side) or {}).get("country_code") or "")
            if name and name not in out:
                out.append(name)
    return out


def _in_bbox(point, bbox, pad=0.05):
    if not bbox or not point:
        return False
    try:
        lat, lon = float(point.get("lat")), float(point.get("lon"))
        s, n, w, e = (float(x) for x in bbox)
    except (TypeError, ValueError):
        return False
    if not (s - pad <= lat <= n + pad):
        return False
    return (e - w) >= 180 or (w - pad <= lon <= e + pad)


def _near(a, b, km_limit=20.0):
    import math
    try:
        la1, lo1, la2, lo2 = (math.radians(float(v)) for v in (a["lat"], a["lon"], b["lat"], b["lon"]))
    except (KeyError, TypeError, ValueError):
        return False
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h)) <= km_limit


def _hub(kind, hub_type, slug, title, heading, children, merged=None, crumb=None):
    path = f"{INDEX_PATH[kind]}/{slug}"
    children = sorted(children, key=lambda p: (p.get("h1") or "").lower())
    indexable = (merged is not None and is_verified(merged)) or len(children) >= HUB_MIN_CHILDREN
    pages_n = max(1, -(-len(children) // HUB_PAGE_SIZE))
    return {"kind": kind, "type": hub_type, "slug": slug, "path": path, "title": title, "heading": heading,
            "crumb": crumb or heading, "children": children, "merged": merged, "indexable": indexable,
            "page_count": pages_n}


def hub_page_path(hub, number):
    return hub["path"] if number <= 1 else f"{hub['path']}/page/{number}"


def hub_paths(hub):
    return [hub_page_path(hub, n) for n in range(1, hub["page_count"] + 1)]


def _derive():
    """Hubs and lookups, cached together with the page data."""
    load_pages()
    if _cache.get("derived_stamp") == (_cache["stamp"], _countries_cache.get("stamp")) and _cache.get("derived"):
        return _cache["derived"]
    countries()
    hubs = {}
    best = pages("best-places")
    routes = pages("between")
    by_slug = {p["slug"]: p for p in pages("best-places", verified_only=False)}
    # Country hubs for best-places. A general country list with the same slug is the hub itself.
    groups = {}
    for page in best:
        groups.setdefault(page.get("country") or "Multi-country", []).append(page)
    for country, members in groups.items():
        slug = slugify(country)
        merged = by_slug.get(slug)
        if merged is not None and (merged.get("country") != country or merged.get("destination") != country):
            merged = None
        children = [p for p in members if merged is None or p["slug"] != merged["slug"]]
        label = country_label(country)
        if country == "Multi-country":
            title, heading = "Best Places to Visit in Multi-Country Regions", "Best places to visit across several countries"
        else:
            title, heading = f"Best Places to Visit in {label}: Every List", f"Best places to visit in {label}"
        hubs[("best-places", slug)] = _hub("best-places", "country", slug, title, heading, children,
                                           merged=merged if merged is not None and is_verified(merged) else None, crumb=label)
        hubs[("best-places", slug)]["country"] = country
    # Criterion hubs.
    crit = {}
    for page in best:
        for part in criterion_parts(page):
            info = criterion_hub(part)
            if info:
                crit.setdefault(info, []).append(page)
    for (slug, tail), members in crit.items():
        hub = _hub("best-places", "criterion", slug, f"Best Places to Visit {tail} | By Country",
                   f"Best places to visit {tail[0].lower() + tail[1:] if tail.split(' ')[0] in ('for', 'with', 'in', 'on') else tail}",
                   members, crumb=tail[0].upper() + tail[1:])
        hub["tail"] = tail
        hubs[("best-places", slug)] = hub
    # Country hubs for between pages: a route belongs to each endpoint country.
    rgroups = {}
    for page in routes:
        for country in page_countries(page):
            rgroups.setdefault(country, []).append(page)
    for country, members in rgroups.items():
        slug = slugify(country)
        label = country_label(country)
        hub = _hub("between", "country", slug, f"Road Trip Stops in {label}: Every Route", f"Road trip stops in {label}",
                   members, crumb=label)
        hub["country"] = country
        hubs[("between", slug)] = hub
    derived = {"hubs": hubs}
    _cache["derived"] = derived
    _cache["derived_stamp"] = (_cache["stamp"], _countries_cache.get("stamp"))
    return derived


def hubs(kind=None, indexable_only=True):
    out = [h for (k, _s), h in sorted(_derive()["hubs"].items()) if (kind is None or k == kind)]
    return [h for h in out if h["indexable"] or not indexable_only]


def get_hub(kind, slug):
    return _derive()["hubs"].get((kind, (slug or "").lower()))


def hub_for_page(page):
    """Parent country hub for a page, or None when that hub is thin (or is the page itself)."""
    if page.get("kind") == "best-places":
        hub = get_hub("best-places", slugify(page.get("country") or "Multi-country"))
    else:
        hub = get_hub("between", slugify(page.get("country") or ""))
    if not hub or not hub["indexable"]:
        return None
    if hub.get("merged") is not None and hub["merged"]["path"] == page.get("path"):
        return None
    return hub


def hub_link(hub):
    """Path and label for a link to a hub (the merged list page when there is one)."""
    target = hub["merged"]["path"] if hub.get("merged") is not None else hub["path"]
    return target, hub["heading"][0].upper() + hub["heading"][1:]


def breadcrumbs(page):
    kind = page["kind"]
    crumbs = [("Home", "/"), (INDEX_LABEL[kind], INDEX_PATH[kind])]
    hub = hub_for_page(page)
    if hub:
        crumbs.append((hub["crumb"], hub_link(hub)[0]))
    crumbs.append((page["h1"], ""))
    return crumbs


def hub_breadcrumbs(hub, number=1):
    crumbs = [("Home", "/"), (INDEX_LABEL[hub["kind"]], INDEX_PATH[hub["kind"]])]
    if number > 1:
        crumbs.append((hub["crumb"], hub["path"]))
        crumbs.append((f"Page {number}", ""))
    else:
        crumbs.append((hub["crumb"], ""))
    return crumbs


def _neighbours(country):
    return set((countries().get(country) or {}).get("neighbours") or [])


def _region(country):
    return (countries().get(country) or {}).get("region") or ""


def _route_points(route):
    return [route.get("start") or {}, route.get("end") or {}] + list(route.get("stops") or [])


def related(page):
    """Ranked, capped Related links for a page: [(path, label)]. Only indexable targets."""
    kind = page["kind"]
    scored = []
    seen = {page.get("path")}

    def add(score, path, label, group):
        if path in seen:
            return
        seen.add(path)
        scored.append((score, group, path, label))

    hub = hub_for_page(page)
    if hub:
        path, label = hub_link(hub)
        add(1000, path, label, "hub")
    country = page.get("country")
    if kind == "best-places":
        dest = slugify(page.get("destination"))
        bbox = (page.get("verification") or {}).get("region_bbox")
        codes = set(page.get("country_codes") or [])
        parts = set(criterion_parts(page))
        for other in pages("best-places"):
            if other["path"] == page["path"]:
                continue
            if slugify(other.get("destination")) == dest:
                add(900, other["path"], other["h1"], "same-destination")
        for route in pages("between"):
            if not codes & set(route.get("country_codes") or []):
                continue
            ends = [route.get("start") or {}, route.get("end") or {}]
            if any(_in_bbox(e, bbox) for e in ends):
                add(800, route["path"], route["h1"], "route")
            elif any(_in_bbox(s, bbox) for s in route.get("stops") or []):
                add(700, route["path"], route["h1"], "route")
        near = _neighbours(country)
        region = _region(country)
        for other in pages("best-places"):
            if other["path"] == page["path"] or not parts & set(criterion_parts(other)):
                continue
            oc = other.get("country")
            if oc == country and slugify(other.get("destination")) != dest:
                add(600, other["path"], other["h1"], "same-criterion")
            elif oc in near or country in _neighbours(oc):
                add(500, other["path"], other["h1"], "same-criterion")
            elif region and _region(oc) == region:
                add(400, other["path"], other["h1"], "same-criterion")
    else:
        ends = [page.get("start") or {}, page.get("end") or {}]
        stops = list(page.get("stops") or [])
        for other in pages("between"):
            if other["path"] == page["path"]:
                continue
            oends = [other.get("start") or {}, other.get("end") or {}]
            if any(_near(a, b) for a in ends for b in oends):
                add(900, other["path"], other["h1"], "route")
            elif any(_near(a, b) for a in ends for b in other.get("stops") or []) or \
                    any(_near(a, b) for a in oends for b in stops):
                add(800, other["path"], other["h1"], "route")
        codes = set(page.get("country_codes") or [])
        end_countries = page_countries(page)
        for other in pages("best-places"):
            if not codes & set(other.get("country_codes") or []):
                continue
            bbox = (other.get("verification") or {}).get("region_bbox")
            is_country_list = other.get("destination") == other.get("country")
            if not is_country_list and any(_in_bbox(e, bbox) for e in ends):
                add(850, other["path"], other["h1"], "best-places")
            elif is_country_list and other.get("country") in end_countries:
                add(600, other["path"], other["h1"], "best-places")
        for name in end_countries:
            bh = get_hub("best-places", slugify(name))
            if bh and bh["indexable"]:
                path, label = hub_link(bh)
                add(700, path, label, "country-hub")
    caps = {"hub": 1, "same-destination": 5, "route": 4, "same-criterion": 5, "best-places": 5, "country-hub": 2}
    used = {}
    out = []
    for score, group, path, label in sorted(scored, key=lambda s: (-s[0], s[3].lower())):
        if used.get(group, 0) >= caps.get(group, 3):
            continue
        used[group] = used.get(group, 0) + 1
        out.append((path, label))
        if len(out) >= RELATED_CAP:
            break
    return out

