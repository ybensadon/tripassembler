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
import math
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
    return out


# ---- Place pages: /places/<slug> -------------------------------------------------------
# Built by scripts/programmatic/build_places.py from the verified list and route pages, reusing
# their build-time coordinates. Getting-there data is precomputed; nothing is geocoded or routed here.

PLACES_DIR = os.path.join(DATA_DIR, "places")
PLACES_PATH = "/places"
PLACES_LABEL = "Places to visit"
PLACE_MIN_MENTIONS = 2
PLACE_MIN_BLURBS = 2
PLACE_MIN_NEARBY = 2
PLACE_NEARBY_KM = 150.0
PLACE_NEARBY_CAP = 6
_place_cache = {"stamp": None, "places": None, "derived": None}


def _place_stamp():
    parts = []
    if os.path.isdir(PLACES_DIR):
        for name in sorted(os.listdir(PLACES_DIR)):
            if name.endswith(".json"):
                try:
                    st = os.stat(os.path.join(PLACES_DIR, name))
                except OSError:
                    continue
                parts.append((name, st.st_mtime_ns, st.st_size))
    return (tuple(parts), _stamp())


def load_places():
    """{slug: place}, cached until a place or page data file changes."""
    stamp = _place_stamp()
    if _place_cache["stamp"] == stamp and _place_cache["places"] is not None:
        return _place_cache["places"]
    out = {}
    if os.path.isdir(PLACES_DIR):
        for name in sorted(os.listdir(PLACES_DIR)):
            slug = name[:-5]
            if not name.endswith(".json") or not SLUG_RE.match(slug):
                continue
            try:
                with open(os.path.join(PLACES_DIR, name), encoding="utf-8") as handle:
                    place = json.load(handle)
            except (OSError, ValueError):
                continue
            if isinstance(place, dict) and place.get("kind") == "places" and place.get("slug") == slug \
                    and _coord_ok(place):
                out[slug] = place
    _place_cache.update(stamp=stamp, places=out, derived=None)
    return out


def _km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))


def live_mentions(place):
    """The place's mentions on list and route pages that are live (verified) right now."""
    live = {page["path"]: page for page in pages()}
    return [m for m in place.get("mentions") or [] if m.get("path") in live]


def _base_problems(place):
    found = []
    mentions = live_mentions(place)
    if len(mentions) < PLACE_MIN_MENTIONS:
        found.append(f"mentioned on fewer than {PLACE_MIN_MENTIONS} live pages")
    if len([m for m in mentions if m.get("why")]) < PLACE_MIN_BLURBS:
        found.append(f"fewer than {PLACE_MIN_BLURBS} descriptions")
    if not any(a.get("drive_s") for a in place.get("airports") or []) and not place.get("towns"):
        found.append("no road time from an airport or nearby town")
    return found


def _derived():
    places = load_places()
    if _place_cache["derived"] is not None:
        return _place_cache["derived"]
    base = {slug: _base_problems(p) for slug, p in places.items()}
    good = {slug for slug in places if not base[slug]}

    def near(slug, pool):
        place = places[slug]
        found = sorted(((round(_km(place, places[o]), 1), places[o]) for o in pool if o != slug),
                       key=lambda pair: (pair[0], pair[1]["slug"]))
        return [(d, o) for d, o in found if d <= PLACE_NEARBY_KM][:PLACE_NEARBY_CAP]

    # A thin place is never linked, so it cannot count as a neighbour; drop places until every
    # remaining one still has enough indexable neighbours.
    while True:
        lonely = {slug for slug in good if len(near(slug, good)) < PLACE_MIN_NEARBY}
        if not lonely:
            break
        good -= lonely
    nearby, problems_by = {}, {}
    for slug in places:
        nearby[slug] = near(slug, good)
        found = list(base[slug])
        if slug not in good and not found:
            found.append(f"fewer than {PLACE_MIN_NEARBY} nearby places")
        problems_by[slug] = found
    by_item = {}
    for slug, place in places.items():
        if problems_by[slug]:
            continue
        for m in live_mentions(place):
            by_item[(m["path"], slugify(m.get("item") or place["name"]))] = place
    derived = {"problems": problems_by, "nearby": nearby, "by_item": by_item}
    _place_cache["derived"] = derived
    return derived


def place_problems(place):
    """Reasons a place page is thin (noindex, out of the sitemap, never linked). Empty means indexable."""
    return list(_derived()["problems"].get(place.get("slug"), ["unknown place"]))


def place_indexable(place):
    return bool(place) and not place_problems(place)


def places(indexable_only=True):
    found = sorted(load_places().values(), key=lambda p: (p.get("country") or "", p["name"].lower()))
    return [p for p in found if place_indexable(p)] if indexable_only else found


def get_place(slug):
    return load_places().get(slug)


def nearby_places(place):
    """[(km in a straight line, place)] for indexable places within PLACE_NEARBY_KM, nearest first."""
    return list(_derived()["nearby"].get(place.get("slug")) or [])


def place_link(page, item):
    """Path of the indexable place page for a list place, route stop or endpoint on page, or ''."""
    place = _derived()["by_item"].get((page.get("path"), slugify((item or {}).get("name"))))
    return place["path"] if place else ""


def place_breadcrumbs(place):
    return [("Home", "/"), (PLACES_LABEL, PLACES_PATH), (place["name"], "")]
