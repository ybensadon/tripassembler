"""Programmatic SEO pages: "best places to visit in X for Y", "stops between A and B" and
"where to stay in X for Y".

Every page is a JSON file under content/programmatic/{best-places,between,where-to-stay}/<slug>.json,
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
KINDS = ("best-places", "between", "where-to-stay")
MIN_PLACES = 4
MIN_STOPS = 4
MIN_AREAS = 4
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
    elif page.get("kind") == "where-to-stay":
        areas = [p for p in page.get("areas") or [] if _coord_ok(p) and (p.get("osm") or {}).get("id")]
        if len(areas) < MIN_AREAS:
            found.append(f"fewer than {MIN_AREAS} geocoded areas")
        for hotel in page.get("hotels") or []:
            source = (hotel.get("source") or {}).get("path") or ""
            if not str(hotel.get("url") or "").startswith("https://") or not source.startswith("/pages/"):
                found.append("example hotel without an official link or a source trip")
                break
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
RELATED_MIN = 8  # where-to-stay pages fill up to this many from the remaining ranked candidates
INDEX_LABEL = {"best-places": "Best places to visit", "between": "Road trip stops", "where-to-stay": "Where to stay"}
INDEX_PATH = {"best-places": "/best-places", "between": "/between", "where-to-stay": "/where-to-stay"}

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
    # Where-to-stay hubs: one per country and one per trip style.
    stays = pages("where-to-stay")
    sgroups = {}
    for page in stays:
        sgroups.setdefault(page.get("country") or "Multi-country", []).append(page)
    for country, members in sgroups.items():
        slug = slugify(country)
        label = country_label(country)
        hub = _hub("where-to-stay", "country", slug, f"Where to Stay in {label}: Every Guide", f"Where to stay in {label}",
                   members, crumb=label)
        hub["country"] = country
        hubs[("where-to-stay", slug)] = hub
    scrit = {}
    for page in stays:
        for part in criterion_parts(page):
            info = criterion_hub(part)
            if info:
                scrit.setdefault(info, []).append(page)
    for (slug, tail), members in scrit.items():
        low = tail[0].lower() + tail[1:] if tail.split(" ")[0] in ("for", "with", "in", "on") else tail
        hub = _hub("where-to-stay", "criterion", slug, f"Where to Stay {tail} | By Destination", f"Where to stay {low}",
                   members, crumb=tail[0].upper() + tail[1:])
        hub["tail"] = tail
        hubs[("where-to-stay", slug)] = hub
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
    elif page.get("kind") == "where-to-stay":
        hub = get_hub("where-to-stay", slugify(page.get("country") or "Multi-country"))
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


TRIPS_DIR = os.path.join(ROOT_DIR, "content", "trips")
_trips_cache = {"stamp": None, "data": None}


def trips():
    """Public curated trips as [{slug, title, location, path}], for linking stay pages to the trip pages they draw on."""
    try:
        names = sorted(n for n in os.listdir(TRIPS_DIR) if n.endswith(".json"))
    except OSError:
        names = []
    stamp = tuple(names)
    if _trips_cache["stamp"] == stamp and _trips_cache["data"] is not None:
        return _trips_cache["data"]
    hidden = set()
    for name, key in (("private.json", "private"), ("gone.json", "gone")):
        try:
            with open(os.path.join(ROOT_DIR, "content", name), encoding="utf-8") as handle:
                hidden |= set((json.load(handle) or {}).get(key) or [])
        except (OSError, ValueError):
            pass
    out = []
    for name in names:
        try:
            with open(os.path.join(TRIPS_DIR, name), encoding="utf-8") as handle:
                trip = json.load(handle)
        except (OSError, ValueError):
            continue
        slug = trip.get("slug") or name[:-5]
        if slug in hidden or not SLUG_RE.match(slug):
            continue
        out.append({"slug": slug, "title": trip.get("title") or slug, "location": trip.get("location") or "",
                    "path": f"/pages/{slug}.html"})
    _trips_cache.update(stamp=stamp, data=out)
    return out


def stay_trip_links(page):
    """Trip pages a stay page draws on: hotel source trips first, then other trips for the same destination."""
    out = []
    for hotel in page.get("hotels") or []:
        source = hotel.get("source") or {}
        if source.get("path") and (source["path"], source.get("title") or "") not in out:
            out.append((source["path"], source.get("title") or source["path"]))
    dest = slugify(page.get("destination"))
    for trip in trips():
        if dest and slugify(trip["location"].split(",")[0]) == dest and (trip["path"], trip["title"]) not in out:
            out.append((trip["path"], trip["title"]))
    return out


def _related_stay(page, add):
    """Related candidates for a where-to-stay page (see related())."""
    country = page.get("country")
    dest = slugify(page.get("destination"))
    codes = set(page.get("country_codes") or [])
    areas = list(page.get("areas") or [])
    parts = set(criterion_parts(page))
    near = _neighbours(country)
    region = _region(country)
    for other in pages("where-to-stay"):
        if other["path"] != page["path"] and slugify(other.get("destination")) == dest:
            add(950, other["path"], other["h1"], "same-destination")
    for other in pages("best-places"):
        if not codes & set(other.get("country_codes") or []):
            continue
        bbox = (other.get("verification") or {}).get("region_bbox")
        is_country_list = other.get("destination") == other.get("country")
        if slugify(other.get("destination")) == dest:
            add(900, other["path"], other["h1"], "same-destination")
        elif not is_country_list and any(_in_bbox(a, bbox) for a in areas):
            add(850, other["path"], other["h1"], "best-places")
        elif is_country_list and other.get("country") == country:
            add(650, other["path"], other["h1"], "best-places")
    for route in pages("between"):
        if not codes & set(route.get("country_codes") or []):
            continue
        ends = [route.get("start") or {}, route.get("end") or {}]
        if any(_near(a, e, 25.0) for a in areas for e in ends):
            add(800, route["path"], route["h1"], "route")
        elif any(_near(a, s, 25.0) for a in areas for s in route.get("stops") or []):
            add(750, route["path"], route["h1"], "route")
    bh = get_hub("best-places", slugify(country or ""))
    if bh and bh["indexable"]:
        path, label = hub_link(bh)
        add(700, path, label, "country-hub")
    for other in pages("where-to-stay"):
        if other["path"] == page["path"] or not parts & set(criterion_parts(other)):
            continue
        oc = other.get("country")
        if oc == country:
            add(600, other["path"], other["h1"], "same-criterion")
        elif oc in near or country in _neighbours(oc):
            add(500, other["path"], other["h1"], "same-criterion")
        elif region and _region(oc) == region:
            add(400, other["path"], other["h1"], "same-criterion")
    for path, title in stay_trip_links(page):
        add(870, path, title, "trips")
    # Last resort for sparse countries: the same trip style elsewhere (used only to reach RELATED_MIN).
    for part in parts:
        info = criterion_hub(part)
        if not info:
            continue
        for hub_kind, score in (("where-to-stay", 200), ("best-places", 190)):
            hub = get_hub(hub_kind, info[0])
            if hub and hub["indexable"]:
                path, label = hub_link(hub)
                add(score, path, label, "style")
    for other in pages("where-to-stay"):
        if other["path"] != page["path"] and parts & set(criterion_parts(other)):
            add(180, other["path"], other["h1"], "style")
    for other in pages("best-places"):
        if parts & set(criterion_parts(other)):
            add(170, other["path"], other["h1"], "style")
    for other in pages("best-places"):
        oc = other.get("country")
        if oc == country:
            add(600, other["path"], other["h1"], "best-places")
        elif oc in near or country in _neighbours(oc):
            add(320, other["path"], other["h1"], "nearby")
        elif region and _region(oc) == region:
            add(260, other["path"], other["h1"], "nearby")
    for other in pages("where-to-stay"):
        oc = other.get("country")
        if other["path"] == page["path"]:
            continue
        if oc == country:
            add(600, other["path"], other["h1"], "same-criterion")
        elif oc in near or country in _neighbours(oc):
            add(300, other["path"], other["h1"], "nearby")
        elif region and _region(oc) == region:
            add(240, other["path"], other["h1"], "nearby")
    for route in pages("between"):
        if codes & set(route.get("country_codes") or []):
            add(300, route["path"], route["h1"], "route")
    for other in pages("best-places"):
        if not parts & set(criterion_parts(other)):
            continue
        oc = other.get("country")
        if oc == country:
            add(550, other["path"], other["h1"], "criterion-lists")
        elif oc in near or country in _neighbours(oc):
            add(450, other["path"], other["h1"], "criterion-lists")
        elif region and _region(oc) == region:
            add(350, other["path"], other["h1"], "criterion-lists")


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
    if kind == "where-to-stay":
        _related_stay(page, add)
    elif kind == "best-places":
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
        for stay in pages("where-to-stay"):
            if not codes & set(stay.get("country_codes") or []):
                continue
            if slugify(stay.get("destination")) == dest or any(_in_bbox(a, bbox) for a in stay.get("areas") or []):
                add(880, stay["path"], stay["h1"], "stay")
            elif stay.get("country") == country:
                add(450, stay["path"], stay["h1"], "stay")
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
        for stay in pages("where-to-stay"):
            if not codes & set(stay.get("country_codes") or []):
                continue
            if any(_near(a, e, 25.0) for a in stay.get("areas") or [] for e in ends):
                add(550, stay["path"], stay["h1"], "stay")
    caps = {"hub": 1, "same-destination": 5, "route": 4, "same-criterion": 5, "best-places": 5, "country-hub": 2,
            "stay": 2, "criterion-lists": 4, "style": 0}
    if kind == "where-to-stay":
        caps.update({"best-places": 4, "route": 3, "country-hub": 1, "same-criterion": 4, "trips": 3, "nearby": 4})
    used = {}
    out = []
    for score, group, path, label in sorted(scored, key=lambda s: (-s[0], s[3].lower())):
        if used.get(group, 0) >= caps.get(group, 3):
            continue
        used[group] = used.get(group, 0) + 1
        out.append((path, label))
        if len(out) >= RELATED_CAP:
            break
    if kind == "where-to-stay" and len(out) < RELATED_MIN:
        have = {path for path, _label in out}
        for score, group, path, label in sorted(scored, key=lambda s: (-s[0], s[3].lower())):
            if len(out) >= RELATED_MIN:
                break
            if path not in have:
                out.append((path, label))
                have.add(path)
    if len(out) < RELATED_MIN and is_verified(page):
        # Too few ranked links (for example US routes, whose nearest other route is hundreds of km away):
        # add relevant targets nearest first, by country tier, shared trip style and stored coordinates.
        have = {page.get("path")} | {path for path, _label in out}
        for path, label in _fill_ranked(page_country_set(page), page_points(page, endpoints_only=True),
                                        _criterion_slugs(page), have):
            if len(out) >= RELATED_MIN:
                break
            out.append((path, label))
            have.add(path)
    return out


_hub_sources = {}


def _hub_source(hub, own):
    key = (hub["kind"], hub["slug"])
    source = _hub_sources.get(key)
    if source is None or source["hub"] is not hub:
        source = {"path": own, "label": "", "page": None, "hub": hub}
        _hub_sources[key] = source
    return source


def hub_related(hub):
    """Related links for a hub page: the hub's own cross-links first (as before), then relevant
    hubs and pages nearest first, up to RELATED_MIN and never more than RELATED_CAP."""
    kind = hub["kind"]
    out = []
    if hub["type"] == "country" and kind == "between":
        bh = get_hub("best-places", hub["slug"])
        if bh and bh["indexable"]:
            out.append(hub_link(bh))
    if hub["type"] == "country" and kind == "best-places":
        rh = get_hub("between", hub["slug"])
        if rh and rh["indexable"]:
            out.append(hub_link(rh))
    if hub["type"] == "country":
        for other_kind in ("best-places", "between", "where-to-stay"):
            if other_kind == kind or (kind != "where-to-stay" and other_kind != "where-to-stay"):
                continue
            oh = get_hub(other_kind, hub["slug"])
            if oh and oh["indexable"] and hub_link(oh) not in out:
                out.append(hub_link(oh))
    if hub["type"] == "criterion":
        for other_kind in KINDS:
            if other_kind == kind:
                continue
            oh = get_hub(other_kind, hub["slug"])
            if oh and oh["indexable"] and oh["type"] == "criterion" and hub_link(oh) not in out:
                out.append(hub_link(oh))
    own = _hub_target(hub)
    # The hub's own children are listed on the hub itself, so they are not repeated here.
    exclude = {own} | {p["path"] for p in hub["children"]} | {p for p, _ in out}
    source = _hub_source(hub, own)
    source_countries = target_countries(source)
    if hub["type"] == "criterion":
        # A trip-style hub is about the countries its lists cover.
        source_countries = set()
        for child in hub["children"]:
            source_countries |= page_country_set(child)
    for path, label in _fill_ranked(source_countries, target_points(source), target_criteria(source),
                                    exclude, source_is_criterion_hub=hub["type"] == "criterion"):
        if len(out) >= RELATED_MIN:
            break
        out.append((path, label))
    return out[:RELATED_CAP]



# ---- Related links: distance-ranked fill for pages and hubs that have too few ----

RELATED_NEAR_KM = 600.0  # a page this close by stored coordinates counts as nearby, whatever the country
RELATED_FALLBACK_KM = 2000.0  # last-resort nearest links, only on the same continent


def page_points(page, endpoints_only=False):
    """Stored build-time coordinates of a page: route endpoints (and stops), places or stay areas."""
    if page.get("kind") == "between":
        points = [page.get("start") or {}, page.get("end") or {}]
        if not endpoints_only:
            points += list(page.get("stops") or [])
        return [p for p in points if p.get("lat") is not None and p.get("lon") is not None]
    key = "areas" if page.get("kind") == "where-to-stay" else "places"
    return [p for p in page.get(key) or [] if p.get("lat") is not None and p.get("lon") is not None]


_rad_cache = {}


def _radians(point):
    import math
    try:
        key = (float(point["lat"]), float(point["lon"]))
    except (KeyError, TypeError, ValueError):
        return None
    cached = _rad_cache.get(key)
    if cached is None:
        cached = (math.radians(key[0]), math.radians(key[1]))
        _rad_cache[key] = cached
    return cached


def _km_rad(a, b):
    import math
    la1, lo1 = a
    la2, lo2 = b
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


_min_km_cache = {}


def _min_km(points_a, points_b):
    """Smallest great-circle distance between two lists of stored points (cached per list pair)."""
    key = (id(points_a), id(points_b))
    hit = _min_km_cache.get(key)
    if hit is not None and hit[0] is points_a and hit[1] is points_b:
        return hit[2]
    rad_a = [r for r in (_radians(p) for p in points_a) if r is not None]
    rad_b = [r for r in (_radians(p) for p in points_b) if r is not None]
    best = None
    for a in rad_a:
        for b in rad_b:
            d = _km_rad(a, b)
            if best is None or d < best:
                best = d
    _min_km_cache[key] = (points_a, points_b, best)
    return best


def _code_countries():
    return {info.get("cc"): name for name, info in countries().items() if info.get("cc")}


def page_country_set(page):
    """Every country a page is about: its country, route endpoint countries and country codes."""
    out = set(page_countries(page))
    lookup = _code_countries()
    for cc in page.get("country_codes") or []:
        if lookup.get(cc):
            out.add(lookup[cc])
    out.discard("")
    region = page.get("region")
    if page.get("country") == "Multi-country" and region:
        out |= {name for name, info in countries().items() if info.get("region") == region}
    return out


def _hub_target(hub):
    return hub["merged"]["path"] if hub.get("merged") is not None else hub["path"]


_targets_cache = {"key": None, "data": None}


def related_targets():
    """Every indexable link target for Related blocks: verified pages, curated trips and indexable hubs."""
    load_pages()
    key = (_cache.get("stamp"), _countries_cache.get("stamp"), _trips_cache.get("stamp"))
    if _targets_cache["key"] == key and _targets_cache["data"] is not None:
        return _targets_cache["data"]
    out = {}
    for page in pages():
        out[page["path"]] = {"path": page["path"], "label": page["h1"], "page": page, "hub": None}
    for trip in trips():
        out.setdefault(trip["path"], {"path": trip["path"], "label": trip["title"], "page": None, "hub": None})
    for hub in hubs():
        path = _hub_target(hub)
        if path in out:
            out[path]["hub"] = out[path]["hub"] or hub
            continue
        out[path] = {"path": path, "label": hub["heading"][0].upper() + hub["heading"][1:], "page": None, "hub": hub}
    _targets_cache.update(key=key, data=out)
    return out


def target_countries(target):
    hub = target.get("hub")
    if hub is not None and hub.get("merged") is None:
        if hub["type"] == "country":
            return {hub.get("country")} - {None, ""}
        return set()  # a trip-style hub spans many countries; it matches on style, not country
    if target.get("page") is not None:
        return page_country_set(target["page"])
    return set()


def target_points(target, endpoints_only=False):
    cache = target.setdefault("_points", {})
    if endpoints_only in cache:
        return cache[endpoints_only]
    hub = target.get("hub")
    points = []
    if hub is not None and hub.get("merged") is None:
        for child in hub["children"]:
            points += page_points(child, endpoints_only)
    elif target.get("page") is not None:
        points = page_points(target["page"], endpoints_only)
    cache[endpoints_only] = points
    return points


def _all_neighbours(country):
    """Neighbour countries from countries.json, read in both directions."""
    out = set(_neighbours(country))
    for name, info in countries().items():
        if country in (info.get("neighbours") or []):
            out.add(name)
    out.discard(country)
    return out


CONTINENTS = {
    "Africa": {"North Africa", "West Africa", "East Africa", "Southern Africa", "Indian Ocean"},
    "Europe": {"Northern Europe", "Western Europe", "Central Europe", "Eastern Europe", "Southern Europe",
               "Southeast Europe", "Caucasus"},
    "Asia": {"Middle East", "Central Asia", "South Asia", "Southeast Asia", "East Asia", "Caucasus"},
    "North America": {"North America", "Central America", "Caribbean"},
    "South America": {"South America"},
    "Oceania": {"Oceania"},
}


def _continents(names):
    out = set()
    for name in names:
        region = _region(name)
        for continent, regions in CONTINENTS.items():
            if region in regions:
                out.add(continent)
    return out


def _same_continent(mine, theirs):
    return bool(_continents(mine) & _continents(theirs))


def country_tier(mine, theirs):
    """0 same country, 1 neighbouring country, 2 same region or neighbour of a neighbour, 3 otherwise."""
    mine = {m for m in mine if m and m != "Multi-country"}
    theirs = {t for t in theirs if t and t != "Multi-country"}
    if not mine or not theirs:
        return 3
    if mine & theirs:
        return 0
    near_mine = set().union(*(_all_neighbours(m) for m in mine))
    if theirs & near_mine:
        return 1
    regions = {_region(m) for m in mine} - {""}
    if any(_region(t) in regions for t in theirs):
        return 2
    return 3


def _criterion_slugs(page):
    out = set()
    for part in criterion_parts(page or {}):
        info = criterion_hub(part)
        if info:
            out.add(info[0])
    return out


def target_criteria(target):
    hub = target.get("hub")
    if hub is not None and hub.get("merged") is None:
        if hub["type"] == "criterion":
            return {hub["slug"]}
        out = set()
        for child in hub["children"]:
            out |= _criterion_slugs(child)
        return out
    if target.get("page") is not None:
        return _criterion_slugs(target["page"])
    return set()


def _is_criterion_hub(target):
    hub = target.get("hub")
    return hub is not None and hub.get("merged") is None and hub["type"] == "criterion"


def related_relevance(source_countries, source_points, source_criteria, target, source_is_criterion_hub=False):
    """(relevant, tier, km) for a candidate link. Relevant means same country, a neighbouring country,
    the same region, within RELATED_NEAR_KM by stored coordinates, or a hub for the same trip style."""
    tier = country_tier(source_countries, target_countries(target))
    km = _min_km(source_points, target_points(target))
    style = bool(source_criteria & target_criteria(target))
    if _is_criterion_hub(target):
        # A trip-style hub gathers lists from every continent, so being close to one of its lists is no
        # geographic tie: it is relevant only for the same trip style (or a country/region tie).
        relevant = style or tier <= 2
    else:
        relevant = tier <= 2 or (km is not None and km <= RELATED_NEAR_KM)
        if source_is_criterion_hub and style:
            relevant = True
    if not relevant and km is not None and km <= RELATED_FALLBACK_KM and \
            _same_continent(source_countries, target_countries(target)):
        # Last resort for sparse places (for example Senegal, whose nearest guide is in Morocco).
        relevant = True
        tier = 3
    return relevant, tier, km


def _fill_ranked(source_countries, source_points, source_criteria, exclude, source_is_criterion_hub=False):
    ranked = []
    for path, target in related_targets().items():
        if path in exclude or path in INDEX_PATH.values():
            continue
        relevant, tier, km = related_relevance(source_countries, source_points, source_criteria, target,
                                               source_is_criterion_hub)
        style = 0 if source_criteria & target_criteria(target) else 1
        if not relevant:
            continue
        hub = target.get("hub")
        hub_rank = 2
        if hub is not None and hub.get("merged") is None:
            hub_rank = 0 if hub["type"] == "country" else 1
        ranked.append(((tier, style, km if km is not None else 1e9, hub_rank,
                        target["label"].lower()), path, target["label"]))
    ranked.sort(key=lambda r: r[0])
    return [(path, label) for _key, path, label in ranked]
