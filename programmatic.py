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
        elif (oc in near or country in _neighbours(oc)) and _geo_tied(page, other):
            add(500, other["path"], other["h1"], "same-criterion")
        elif region and _region(oc) == region and _geo_tied(page, other):
            add(400, other["path"], other["h1"], "same-criterion")
    for path, title in stay_trip_links(page):
        add(870, path, title, "trips")
    for other in pages("best-places"):
        oc = other.get("country")
        if oc == country:
            add(600, other["path"], other["h1"], "best-places")
        elif (oc in near or country in _neighbours(oc)) and _geo_tied(page, other):
            add(320, other["path"], other["h1"], "nearby")
        elif region and _region(oc) == region and _geo_tied(page, other):
            add(260, other["path"], other["h1"], "nearby")
    for other in pages("where-to-stay"):
        oc = other.get("country")
        if other["path"] == page["path"]:
            continue
        if oc == country:
            add(600, other["path"], other["h1"], "same-criterion")
        elif (oc in near or country in _neighbours(oc)) and _geo_tied(page, other):
            add(300, other["path"], other["h1"], "nearby")
        elif region and _region(oc) == region and _geo_tied(page, other):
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
        elif (oc in near or country in _neighbours(oc)) and _geo_tied(page, other):
            add(450, other["path"], other["h1"], "criterion-lists")
        elif region and _region(oc) == region and _geo_tied(page, other):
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
            elif (oc in near or country in _neighbours(oc)) and _geo_tied(page, other):
                add(500, other["path"], other["h1"], "same-criterion")
            elif region and _region(oc) == region and _geo_tied(page, other):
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
    # One pass over where-to-stay pages. Rendering a place page used to rescan every
    # stay page, and each scan restated every data file, so a full place-page sweep hung.
    stay_by_place = {}
    for page in pages("where-to-stay"):
        for path, _name in _stay_place_matches(page, places, good):
            stay_by_place.setdefault(path, []).append((page["path"], page["h1"]))
    derived = {"problems": problems_by, "nearby": nearby, "by_item": by_item, "stay_by_place": stay_by_place}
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


# ---- Place pages: one best-time range, clean location line, where-to-stay links ----------

_MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
                "October", "November", "December"]
_MONTH_INDEX = {m.lower(): i + 1 for i, m in enumerate(_MONTH_NAMES)}
_MON = "(January|February|March|April|May|June|July|August|September|October|November|December)"
_PREFIX = r"(?:(?:late|early|mid)[ -]?)?"
_RANGE_RE = re.compile(_PREFIX + _MON + r"\s+(?:to|through|until)\s+" + _PREFIX + _MON, re.I)
_ONE_RE = re.compile(_MON, re.I)
_SEASON_WORDS = {"spring": {3, 4, 5}, "summer": {6, 7, 8}, "autumn": {9, 10, 11}, "fall": {9, 10, 11},
                 "winter": {12, 1, 2}}
_CLAUSE_SPLIT = re.compile(r"[.;]|\bplus\b|\balso\b|\bwhile\b|\bthough\b")
_TIME_THEMED = ("month-", "winter", "summer", "autumn", "spring")
_SKI_RE = re.compile(r"\bski", re.I)
_ACTIVITY_NOTES = ((_SKI_RE, "skiing"),)
_GENERAL_CRITS = ("general", "first-timers", "route")


def _month_span(a, b):
    out, m = set(), a
    while True:
        out.add(m)
        if m == b:
            break
        m = m % 12 + 1
    return out


def season_months(text):
    """Months a season phrase names, with 'A to B' expanded (wrapping over December)."""
    out, covered = set(), []
    for m in _RANGE_RE.finditer(text or ""):
        out |= _month_span(_MONTH_INDEX[m.group(1).lower()], _MONTH_INDEX[m.group(2).lower()])
        covered.append(m.span())
    for m in _ONE_RE.finditer(text or ""):
        if not any(s <= m.start() < e for s, e in covered):
            out.add(_MONTH_INDEX[m.group(1).lower()])
    if not out:
        for word, months in _SEASON_WORDS.items():
            if re.search(r"\b" + word + r"\b", text or "", re.I):
                out |= months
    if re.search(r"year[- ]round|any time of year|all year", text or "", re.I):
        out = set(range(1, 13))
    return out


def season_clauses(text):
    return [c.strip(" ,") for c in _CLAUSE_SPLIT.split(text or "") if c.strip(" ,")]


def disjoint_ranges(text):
    """How many separate (non-touching) month ranges a text names, on the circular year."""
    months = season_months(text)
    if not months:
        return 0
    if len(months) == 12:
        return 1
    return sum(1 for m in months if (m - 2) % 12 + 1 not in months)


def _season_word(months, text=""):
    months = set(months)
    named = [w for w in ("winter", "summer", "spring", "autumn") if re.search(r"\b" + w + r"\b", text or "", re.I)]
    if len(named) == 1:
        return named[0].capitalize()
    if not months:
        return None
    if months <= {12, 1, 2}:
        return "Winter"
    if months <= {6, 7, 8}:
        return "Summer"
    if months <= {3, 4, 5}:
        return "Spring"
    if months <= {9, 10, 11}:
        return "Autumn"
    if len(months) == 1:
        return _MONTH_NAMES[next(iter(months)) - 1]
    return None


def _page_criterion(path):
    for page in pages(verified_only=False):
        if page.get("path") == path:
            return page.get("criterion") or ("route" if page.get("kind") == "between" else "general")
    return "general"


def season_candidates(place):
    out = []
    for m in live_mentions(place):
        text = (m.get("best_season") or "").strip()
        if not text:
            continue
        crit = _page_criterion(m["path"])
        parts = season_clauses(text)
        primary = parts[0] if parts else text
        extra = parts[1:]
        alt = re.split(r"\s+or\s+", primary, maxsplit=1)
        if len(alt) == 2 and season_months(alt[1]) and not (season_months(alt[0]) & season_months(alt[1])):
            primary, extra = alt[0].strip(" ,"), extra + [alt[1].strip(" ,")]
        out.append({
            "path": m["path"], "crit": crit, "text": text, "primary": primary, "extra": extra,
            "months": frozenset(season_months(primary)),
            "ski": bool(_SKI_RE.search(text)) or "skiing" in crit,
            "themed": any(t in crit for t in _TIME_THEMED),
        })
    return out


def place_best_time(place):
    """{"text", "sources"}: one best-time phrase quoted from the source pages.

    Seasons tied to skiing are set aside. Seasons from month-, winter- or summer-themed lists are used
    only when no general list or route mentions the place. The remaining candidates are clustered by
    overlapping months; the cluster most sources agree on wins, and inside it the exact month set most
    sources share. Ties go to a general or first-timer list. The text is always a source's own words.
    """
    cands = season_candidates(place)
    if not cands:
        return {"text": "", "sources": []}
    pool = [c for c in cands if not c["ski"]] or cands
    pool = [c for c in pool if not c["themed"]] or pool
    clusters = []
    for c in pool:
        hits = [g for g in clusters if any(c["months"] & o["months"] for o in g)]
        merged = [c]
        for g in hits:
            merged += g
            clusters.remove(g)
        clusters.append(merged)

    def rank(group):
        return (-len(group), 0 if any(c["crit"] in ("general", "first-timers") for c in group) else 1)

    win = sorted(clusters, key=rank)[0]
    exact = {}
    for c in win:
        exact.setdefault(c["months"], []).append(c)
    win = sorted(exact.values(), key=rank)[0]
    rep = sorted(win, key=lambda c: 0 if c["crit"] in ("general", "first-timers") else 1)[0]
    return {"text": rep["primary"], "sources": [c["path"] for c in win]}


def place_season_conflict(place):
    """True when the source pages give two best-time ranges that do not overlap at all."""
    sets = [c["months"] for c in season_candidates(place) if c["months"]]
    return any(not (a & b) for i, a in enumerate(sets) for b in sets[i + 1:])


_THE_COUNTRIES = {"Bahamas", "Czech Republic", "Gambia", "Maldives", "Netherlands", "Philippines",
                  "United Arab Emirates", "United Kingdom", "United States"}
_ADMIN = r"(gun|region|county|province|district|municipality|prefecture|emirate|voivodeship|oblast|canton|department|state)"
_PREFIXES = (r"(region of|city of|province of|county of|district of|municipality of|autonomous city of|"
             r"autonomous region of|special region of|metropolitan city of|prefecture of|emirate of)")
_JUNK_AREAS = {"capital district"}


def _norm_name(text):
    import unicodedata
    text = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def clean_area(area, name, country):
    """The admin area for a location line, or '' when it only repeats the place or the country or is junk.

    Drops "Region of X" / "X County" / "X Municipality" when X is the place, an area equal to the
    country, "Federation of <country>", "Capital District" left over from "Bogota, Capital District",
    and the second half of slash pairs such as "Valais/Wallis".
    """
    area = (area or "").strip()
    if not area:
        return ""
    if "/" in area:
        area = area.split("/")[0].strip()
    kept = []
    nn, nc = _norm_name(name), _norm_name(country)
    for part in [p.strip() for p in area.split(",") if p.strip()]:
        if _norm_name(part) in _JUNK_AREAS:
            continue
        core = re.sub(r"^" + _PREFIXES + r"\s+", "", _norm_name(part))
        core = re.sub(r"\s+" + _ADMIN + r"$", "", core)
        core = re.sub(r"^" + _ADMIN + r"\s+", "", core)
        if not core or core == nn or core == nc:
            continue
        if nn and re.search(r"(^| )" + re.escape(nn) + r"( |$)", core):
            continue
        if nc and core in ("federation of " + nc, "republic of " + nc, "kingdom of " + nc):
            continue
        kept.append(part)
    return ", ".join(kept)


def place_location_parts(place):
    """[place name, cleaned admin area?, country with 'the' where English needs it]."""
    country = place.get("country") or ""
    area = clean_area(place.get("area"), place.get("name"), country)
    if country in _THE_COUNTRIES:
        country = "the " + country
    return [bit for bit in (place.get("name"), area, country) if bit]


def place_location_line(place):
    """'Bratislava, Slovakia'."""
    return ", ".join(place_location_parts(place))


def place_location_tail(place):
    """The location line without the place name, for the eyebrow above the heading."""
    return ", ".join(place_location_parts(place)[1:])


STAY_MATCH_KM = 30.0


def _stay_centroid(page):
    pts = [a for a in page.get("areas") or [] if isinstance(a.get("lat"), (int, float))]
    if not pts:
        return None
    return {"lat": sum(a["lat"] for a in pts) / len(pts), "lon": sum(a["lon"] for a in pts) / len(pts)}


def _stay_place_matches(page, by_slug, indexable):
    """Indexable places a where-to-stay page names, as [(path, name)].

    ``indexable`` is the set of place slugs that may be linked. Matching is by name, and the
    place must sit within STAY_MATCH_KM of the stay page so a namesake on another continent
    (Granada in Nicaragua vs Spain) never links.
    """
    if page.get("kind") != "where-to-stay":
        return []
    centre = _stay_centroid(page)
    found = []
    cands = [(page.get("destination") or "", centre)]
    cands += [(a.get("name") or "", a if isinstance(a.get("lat"), (int, float)) else centre)
              for a in page.get("areas") or []]
    for name, at in cands:
        place = by_slug.get(slugify(name))
        if not place or place.get("slug") not in indexable or at is None:
            continue
        if _km(at, place) > STAY_MATCH_KM:
            continue
        if all(place["path"] != path for path, _ in found):
            found.append((place["path"], place["name"]))
    return found


def stay_place_links(page):
    """Indexable place pages for a where-to-stay page's destination or its areas, as [(path, name)]."""
    derived = _derived()
    indexable = {slug for slug, problems in derived["problems"].items() if not problems}
    return _stay_place_matches(page, load_places(), indexable)


def place_stay_links(place):
    """Live where-to-stay pages whose destination or areas are this place, as [(path, h1)]."""
    if not place_indexable(place):
        return []
    return list(_derived()["stay_by_place"].get(place.get("path")) or [])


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
RELATED_REGION_KM = 1500.0  # a neighbouring-country or same-region link must also be this close by stored coordinates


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


def geo_tie(tier, km):
    """Whether a candidate link has a geographic tie: the same country, a nearby page by stored
    coordinates, or a neighbouring country / same region that is also within RELATED_REGION_KM."""
    if tier == 0:
        return True
    if km is not None and km <= RELATED_NEAR_KM:
        return True
    if tier <= 2:
        return km is None and tier == 1 or (km is not None and km <= RELATED_REGION_KM)
    return False


def _geo_countries(target, source_is_criterion_hub=False):
    """Countries a link target is about. A trip-style hub is about the countries its lists cover."""
    hub = target.get("hub")
    if hub is not None and hub.get("merged") is None and hub["type"] == "criterion":
        out = set()
        for child in hub["children"]:
            out |= page_country_set(child)
        return out
    return target_countries(target)


def _geo_tied(page, other):
    """Geographic tie between two pages, for neighbouring-country and same-region candidates."""
    targets = related_targets()
    ta, tb = targets.get(page.get("path")), targets.get(other.get("path"))
    pts_a = target_points(ta, False) if ta and ta.get("page") is page else page_points(page)
    pts_b = target_points(tb, False) if tb and tb.get("page") is other else page_points(other)
    tier = country_tier(page_country_set(page), page_country_set(other))
    return geo_tie(tier, _min_km(pts_a, pts_b))


def related_relevance(source_countries, source_points, source_criteria, target, source_is_criterion_hub=False):
    """(relevant, tier, km) for a candidate link: the same country, a neighbouring country or the same
    region that is also reasonably close by stored coordinates, or a page nearby by coordinates. A
    trip-style hub needs the same trip style AND a geographic tie to one of its lists. A trip-style hub
    as the source only links lists of its own style."""
    tier = country_tier(source_countries, _geo_countries(target))
    km = _min_km(source_points, target_points(target))
    style = bool(source_criteria & target_criteria(target))
    if source_is_criterion_hub:
        relevant = style
    elif _is_criterion_hub(target):
        relevant = style and geo_tie(tier, km)
    else:
        relevant = geo_tie(tier, km)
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
        if _is_criterion_hub(target) and not source_is_criterion_hub:
            tier = 3  # a trip-style hub spans every country: rank it after the local pages
        hub = target.get("hub")
        hub_rank = 2
        if hub is not None and hub.get("merged") is None:
            hub_rank = 0 if hub["type"] == "country" else 1
        ranked.append(((tier, style, km if km is not None else 1e9, hub_rank,
                        target["label"].lower()), path, target["label"]))
    ranked.sort(key=lambda r: r[0])
    return [(path, label) for _key, path, label in ranked]
