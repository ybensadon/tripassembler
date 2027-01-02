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

import hashlib
import json
import math
import os
import re
import threading

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT_DIR, "content", "programmatic")
KINDS = ("best-places", "between", "where-to-stay")
MIN_PLACES = 4
MIN_STOPS = 4
MIN_AREAS = 4
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# Search title and meta limits already used for these pages.
META_LIMIT = 155
TITLE_LIMIT = 60
TITLE_SUFFIX = " | TripAssembler"
# A cut that stops on one of these is still mid-sentence ("…and when to", "…with drive").
DANGLING_META_WORDS = frozenset({"to", "with", "and", "drive"})

_cache = {"stamp": None, "pages": None}


def _norm(text):
    return " ".join(str(text or "").split())


def _last_word(text):
    words = re.findall(r"[A-Za-z0-9']+", text or "")
    return words[-1].lower() if words else ""


def meta_is_complete(text, limit=META_LIMIT):
    """A meta that ends on a finished sentence and stays within the limit."""
    text = _norm(text)
    return bool(text) and len(text) <= limit and text[-1] in ".!?" and _last_word(text) not in DANGLING_META_WORDS


def fit_meta(variants, limit=META_LIMIT):
    """First complete sentence variant that fits. Never cuts mid-sentence or mid-word."""
    for raw in variants or []:
        text = _norm(raw)
        if meta_is_complete(text, limit):
            return text
    return ""


def fit_document_title(heading, extra="", limit=TITLE_LIMIT):
    """Original heading, plus the brand suffix only when the whole title fits.

    The heading is never shortened or reworded to make room for the brand.
    `extra` is an existing page suffix such as ", Page 2", kept in full.
    When the heading itself is already over the limit, it is returned unchanged.
    """
    text = _norm(heading) + (extra or "")
    branded = text + TITLE_SUFFIX
    if len(branded) <= limit:
        return branded
    return text


def _name_lead(h1, names, count, comma):
    shown = ", ".join(names[:count])
    return f"{h1}: {shown} and more" + ("," if comma else ".")


def compose_list_meta(kind, h1, names, distance_m=None, hotels=False, limit=META_LIMIT):
    """Meta for a best-places, between or where-to-stay page.

    The full template is used when it fits. Otherwise a shorter complete sentence:
    fewer example places, or the last clause dropped, still ending with a period.
    """
    names = [name for name in (names or []) if name]
    variants = []

    def counts(builder):
        for count in (3, 2, 1):
            if len(names) >= count:
                variants.append(builder(count))

    if kind == "between":
        if distance_m is not None:
            km = f"{round(distance_m / 1000):,}"
            counts(lambda n: f"{_name_lead(h1, names, n, False)} About {km} km with every stop, each leg mapped with drive times.")
            counts(lambda n: f"{_name_lead(h1, names, n, False)} About {km} km with every stop.")
        counts(lambda n: f"{_name_lead(h1, names, n, True)} mapped in order.")
    elif kind == "where-to-stay":
        tail = "with why each area fits, a map and example hotels." if hotels else "with why each area fits, a map and when to go."
        counts(lambda n: f"{_name_lead(h1, names, n, True)} {tail}")
        counts(lambda n: f"{_name_lead(h1, names, n, True)} with why each fits and a map.")
        counts(lambda n: f"{_name_lead(h1, names, n, True)} with a map.")
    else:
        counts(lambda n: (
            f"{_name_lead(h1, names, n, True)} with why each one fits, a map with every place, and when to go."
            if n >= 3 else
            f"{_name_lead(h1, names, n, True)} with why each fits, a map and when to go."
        ))
        counts(lambda n: (
            f"{_name_lead(h1, names, n, True)} with why each one fits, a map with every place."
            if n >= 3 else
            f"{_name_lead(h1, names, n, True)} with why each fits and a map."
        ))
        counts(lambda n: f"{_name_lead(h1, names, n, True)} with a map.")
    if names:
        variants.append(f"{h1}: {names[0]} and more.")
    variants.append(f"{h1}.")
    return fit_meta(variants, limit)


# _stamp() lists and stats every page file, and related-link building calls it thousands of
# times. On the web server the committed data never changes while the process runs, so the
# stamp is remembered per process. It is recomputed when the data folder's own mtime changes
# (a file added, removed or replaced), when DATA_DIR changes, when load_pages() finds its
# cache cleared (tests reset it after editing files), or after reset_data_caches().
_stamp_memo = {"dir": None, "sig": None, "value": None}


def reset_data_caches():
    """Forget remembered stamps and loaded data, e.g. after editing data files in local dev or tests."""
    _stamp_memo.update(dir=None, sig=None, value=None)
    _place_stamp_memo.update(dir=None, sig=None, value=None)
    _cache.update(stamp=None, pages=None)
    _place_cache.update(stamp=None, places=None, derived=None)
    _topup_cache.update(key=None, data=None, selected=None)


def _stamp():
    return _stamp_inner(force=_cache.get("pages") is None)


def _stamp_inner(force=False):
    sig = []
    for kind in KINDS:
        try:
            sig.append(os.stat(os.path.join(DATA_DIR, kind)).st_mtime_ns)
        except OSError:
            sig.append(None)
    sig = tuple(sig)
    memo = _stamp_memo
    if not force and memo["value"] is not None and memo["dir"] == DATA_DIR and memo["sig"] == sig:
        return memo["value"]
    value = _stamp_files()
    memo.update(dir=DATA_DIR, sig=sig, value=value)
    return value


def _stamp_files():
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


REDIRECTS_PATH = os.path.join(DATA_DIR, "redirects.json")
_redirects_state = {"stamp": None, "data": None}


def programmatic_redirects():
    """{"/old/path": "/new/path"} for merged programmatic pages. 301, out of the sitemap."""
    try:
        stamp = os.stat(REDIRECTS_PATH).st_mtime_ns
    except OSError:
        stamp = None
    if _redirects_state["stamp"] == stamp and _redirects_state["data"] is not None:
        return _redirects_state["data"]
    data = {}
    if stamp is not None:
        try:
            with open(REDIRECTS_PATH, encoding="utf-8") as handle:
                raw = json.load(handle) or {}
        except (OSError, ValueError):
            raw = {}
        if isinstance(raw, dict):
            for key, value in raw.items():
                old, new = str(key or ""), str(value or "")
                if old.startswith("/") and new.startswith("/") and old != new:
                    data[old] = new
    _redirects_state.update(stamp=stamp, data=data)
    return data


def is_redirected(path):
    return path in programmatic_redirects()


def pages(kind=None, verified_only=True):
    redirected = programmatic_redirects()
    out = []
    for (page_kind, _slug), page in sorted(load_pages().items()):
        if kind and page_kind != kind:
            continue
        if page.get("path") in redirected:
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
        titled = with_article(label)
        if country == "Multi-country":
            title, heading = "Best Places to Visit in Multi-Country Regions", "Best places to visit across several countries"
        else:
            title, heading = f"Best Places to Visit in {titled}: Every List", f"Best places to visit in {titled}"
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
        titled = with_article(label)
        hub = _hub("between", "country", slug, f"Road Trip Stops in {titled}: Every Route", f"Road trip stops in {titled}",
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
        titled = with_article(label)
        hub = _hub("where-to-stay", "country", slug, f"Where to Stay in {titled}: Every Guide", f"Where to stay in {titled}",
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


LARGE_COUNTRIES = {"India", "United States", "Brazil", "Australia", "China", "Russia", "Canada"}
_SEASON_OF = {"winter": "winter", "summer": "summer", "autumn": "autumn"}
for _month, _season in (
    ("december", "winter"), ("january", "winter"), ("february", "winter"),
    ("march", "spring"), ("april", "spring"), ("may", "spring"),
    ("june", "summer"), ("july", "summer"), ("august", "summer"),
    ("september", "autumn"), ("october", "autumn"), ("november", "autumn"),
):
    _SEASON_OF["month-" + _month] = _season


def _page_seasons(page):
    return {_SEASON_OF[part] for part in criterion_parts(page or {}) if part in _SEASON_OF}


def _season_clash(page, other):
    """A month or season list should not be 'related' to a different season in the same country."""
    left, right = _page_seasons(page), _page_seasons(other)
    if not left or not right or left & right:
        return False
    return bool(set(page_countries(page)) & set(page_countries(other)))


def _too_far_in_large_country(page, other):
    """In a large country, sharing the country is not enough: stay within RELATED_NEAR_KM or the same region."""
    shared = set(page_countries(page)) & set(page_countries(other)) & LARGE_COUNTRIES
    if not shared:
        return False
    distance = _min_km(page_points(page), page_points(other))
    if distance is not None and distance <= RELATED_NEAR_KM:
        return False
    region_a = (page.get("region") or "").strip()
    region_b = (other.get("region") or "").strip()
    if region_a and region_a == region_b:
        return False
    return True


def _target_page(path):
    parts = [bit for bit in str(path or "").split("/") if bit]
    if len(parts) < 2 or parts[0] not in KINDS:
        return None
    return get(parts[0], parts[1])


def _pair_ok(page, path):
    other = _target_page(path)
    if other is None:
        return True
    if _season_clash(page, other) or _too_far_in_large_country(page, other):
        return False
    return True


def _static_inbound():
    """Inbound links that do not depend on related(): hubs, mentions, see-also, criterion lines."""
    key = (_cache.get("stamp"), _place_cache.get("stamp"), id(programmatic_redirects()))
    cached = _cache.get("static_inbound")
    if cached and cached[0] == key:
        return cached[1]
    counts = {}

    def bump(path):
        if path and not is_redirected(path):
            counts[path] = counts.get(path, 0) + 1

    for page in pages():
        hub = hub_for_page(page)
        if hub:
            bump(hub_link(hub)[0])
        for item in page.get("see_also") or []:
            if isinstance(item, dict):
                bump(item.get("to"))
        if page.get("kind") in ("best-places", "where-to-stay"):
            for path, _label in criterion_links(page):
                bump(path)
    for hub in hubs():
        bump(_hub_target(hub))
        for child in hub["children"]:
            bump(child["path"])
    for place in places():
        for mention in live_mentions(place):
            bump(place["path"])
            bump(mention.get("path"))
        parent = place_country_hub_link(place)
        if parent:
            bump(parent[0])
        for _km, other in nearby_places(place):
            bump(other["path"])
    _cache["static_inbound"] = (key, counts)
    return counts


_RELATED_PASS = {"base": False}
_scored_sink = {}
_topup_cache = {"key": None, "data": None, "selected": None}


# ---- Precomputed Related links --------------------------------------------------------
# _ensure_topup() ranks Related links for every page at once. On the small web instance that
# took minutes of CPU, and it ran inside the first request for a programmatic page after each
# deploy. scripts/programmatic/build_related.py runs it at build time and writes related.json,
# keyed by a hash of every input. At runtime the file is used when the key still matches;
# otherwise the links are computed as before (in a background thread when the app starts).

RELATED_FILE_NAME = "related.json"
RELATED_FORMAT = 1
_related_state = {"warming": False, "thread": None}
_topup_lock = threading.Lock()


def related_file_path():
    return os.path.join(DATA_DIR, RELATED_FILE_NAME)


def _hash_file(digest, label, path):
    digest.update(label.encode("utf-8") + b"\0")
    try:
        with open(path, "rb") as handle:
            digest.update(hashlib.sha256(handle.read()).digest())
    except OSError:
        digest.update(b"missing")
    digest.update(b"\0")


def related_data_key():
    """Hash of everything the Related links depend on: page data, places, redirects, countries, trips."""
    digest = hashlib.sha256()
    digest.update(f"related-format-{RELATED_FORMAT}\0".encode("utf-8"))
    for kind in KINDS + ("places",):
        folder = os.path.join(DATA_DIR, kind)
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".json"))
        except OSError:
            names = []
        for name in names:
            _hash_file(digest, f"{kind}/{name}", os.path.join(folder, name))
    _hash_file(digest, "redirects", os.path.join(DATA_DIR, "redirects.json"))
    _hash_file(digest, "countries", COUNTRIES_PATH)
    _hash_file(digest, "content/redirects", os.path.join(ROOT_DIR, "content", "redirects.json"))
    for name in ("private.json", "gone.json"):
        _hash_file(digest, "content/" + name, os.path.join(ROOT_DIR, "content", name))
    try:
        trips = sorted(n for n in os.listdir(TRIPS_DIR) if n.endswith(".json"))
    except OSError:
        trips = []
    for name in trips:
        _hash_file(digest, "trips/" + name, os.path.join(TRIPS_DIR, name))
    return digest.hexdigest()


def _topup_key():
    load_pages()
    load_places()
    return (_cache.get("stamp"), _place_cache.get("stamp"), id(_fill_ranked), id(programmatic_redirects()))


def _topup_ready():
    return _topup_cache["data"] is not None and _topup_cache["key"] == _topup_key()


def _related_warming():
    thread = _related_state["thread"]
    return bool(_related_state["warming"] and thread is not None and thread.is_alive())


def _load_precomputed_related():
    """Use content/programmatic/related.json when it was built from the current data."""
    if _fill_ranked is not _FILL_RANKED_ORIGINAL:
        return False  # tests replace the fill step to see the links without it
    try:
        with open(related_file_path(), encoding="utf-8") as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return False
    if not isinstance(stored, dict) or stored.get("format") != RELATED_FORMAT:
        return False
    if stored.get("key") != related_data_key():
        return False
    selected, extras = stored.get("selected"), stored.get("extras")
    if not isinstance(selected, dict) or not isinstance(extras, dict):
        return False
    pairs = lambda links: [(str(a), str(b)) for a, b in links]
    try:
        selected = {path: pairs(links) for path, links in selected.items()}
        extras = {path: pairs(links) for path, links in extras.items()}
    except (TypeError, ValueError):
        return False
    _topup_cache.update(key=_topup_key(), data=extras, selected=selected)
    return True


def related_precomputed_status():
    """'fresh' when related.json matches the current data, else 'missing' or 'stale'."""
    path = related_file_path()
    if not os.path.isfile(path):
        return "missing"
    try:
        with open(path, encoding="utf-8") as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return "stale"
    if isinstance(stored, dict) and stored.get("format") == RELATED_FORMAT and stored.get("key") == related_data_key():
        return "fresh"
    return "stale"


def build_related_payload():
    """Compute the Related links for every page and return what related.json stores."""
    with _topup_lock:
        _topup_cache.update(key=None, data=None, selected=None)
        _compute_topup()
        selected = {path: [list(link) for link in links] for path, links in sorted(_topup_cache["selected"].items())}
        extras = {path: [list(link) for link in links] for path, links in sorted(_topup_cache["data"].items()) if links}
    return {"format": RELATED_FORMAT, "key": related_data_key(), "selected": selected, "extras": extras}


def start_related_warmup():
    """App startup: load related.json, or build the links in a background thread if it is missing or stale.

    Returns the precomputed status. Requests that arrive while the thread runs get the
    ranked links without the fill step (see related()).
    """
    with _topup_lock:
        if _topup_ready():
            return "fresh"
        if _load_precomputed_related():
            return "fresh"
    status = related_precomputed_status()
    if _related_warming():
        return status

    def run():
        try:
            _ensure_topup()
        finally:
            _related_state["warming"] = False

    thread = threading.Thread(target=run, name="related-links-warmup", daemon=True)
    _related_state.update(warming=True, thread=thread)
    thread.start()
    return status


def related(page):
    """Ranked, capped Related links for a page: [(path, label)]. Only indexable targets."""
    if _RELATED_PASS["base"]:
        return _related_select(page)
    if not _topup_ready():
        if _related_warming():
            # A background warm-up is still building the full links: answer now with the
            # ranked links only, instead of blocking every request until it finishes.
            return _related_select(page)
        _ensure_topup()
    out = list(_topup_cache["selected"].get(page.get("path"), []))
    have = {path for path, _label in out}
    for path, label in _topup_cache["data"].get(page.get("path"), []):
        if len(out) >= RELATED_CAP or path in have:
            continue
        out.append((path, label))
        have.add(path)
    return out


def _related_rank(item, inbound):
    score, _group, path, label = item
    return (-score, inbound.get(path, 0), path, label.lower())


def _related_select(page):
    kind = page["kind"]
    scored = []
    seen = {page.get("path")}

    def add(score, path, label, group):
        if path in seen or is_redirected(path):
            return
        if group not in ("hub", "country-hub") and not _pair_ok(page, path):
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
    inbound = _static_inbound()
    for score, group, path, label in sorted(scored, key=lambda s: _related_rank(s, inbound)):
        if used.get(group, 0) >= caps.get(group, 3):
            continue
        used[group] = used.get(group, 0) + 1
        out.append((path, label))
        if len(out) >= RELATED_CAP:
            break
    if kind == "where-to-stay" and len(out) < RELATED_MIN:
        have = {path for path, _label in out}
        inbound = _static_inbound()
        for score, group, path, label in sorted(scored, key=lambda s: _related_rank(s, inbound)):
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
            if is_redirected(path) or not _pair_ok(page, path):
                continue
            out.append((path, label))
            have.add(path)
    if _RELATED_PASS["base"]:
        _scored_sink[page.get("path")] = list(scored)
    return out


def _ensure_topup():
    """Add still-relevant links so indexable pages are not left under 3 contextual inbound."""
    if _topup_ready():
        return
    with _topup_lock:
        if _topup_ready():
            return
        if _load_precomputed_related():
            return
        _compute_topup()


def _compute_topup():
    key = _topup_key()
    _RELATED_PASS["base"] = True
    _scored_sink.clear()
    selected = {}
    try:
        for page in pages():
            selected[page["path"]] = related(page)
    finally:
        _RELATED_PASS["base"] = False
    inbound = dict(_static_inbound())
    for links in selected.values():
        for path, _label in links:
            inbound[path] = inbound.get(path, 0) + 1
    extras = {path: [] for path in selected}
    labels = {}
    for path, scored in _scored_sink.items():
        for _score, _group, target, label in scored:
            labels.setdefault(target, label)
    under = [path for path, count in inbound.items() if count < 3 and path and not is_redirected(path)]
    under.sort(key=lambda path: (inbound.get(path, 0), path))
    for target in under:
        if inbound.get(target, 0) >= 3:
            continue
        sources = []
        for source, scored in _scored_sink.items():
            chosen = {path for path, _label in selected[source]}
            chosen |= {path for path, _label in extras[source]}
            if target in chosen or target == source:
                continue
            if not any(path == target for _score, _group, path, _label in scored):
                continue
            room = RELATED_CAP - len(selected[source]) - len(extras[source])
            if room <= 0:
                continue
            sources.append((len(selected[source]) + len(extras[source]), source))
        sources.sort()
        for _load, source in sources:
            if inbound.get(target, 0) >= 3:
                break
            if len(selected[source]) + len(extras[source]) >= RELATED_CAP:
                continue
            extras[source].append((target, labels.get(target, target)))
            inbound[target] = inbound.get(target, 0) + 1
    # Pages still under 3 distinct sources get one more relevant link, from a
    # same-country or neighbouring page that has room. Far pages are not candidates.
    by_path = {page["path"]: page for page in pages()}
    targets = related_targets()
    inbound_sources = {path: set() for path in by_path}
    for source, links in selected.items():
        for item, _label in links:
            if item in inbound_sources:
                inbound_sources[item].add(source)
    for source, links in extras.items():
        for item, _label in links:
            if item in inbound_sources:
                inbound_sources[item].add(source)
    for hub in hubs():
        owner = "hub:" + hub["path"]
        inbound_sources.setdefault(_hub_target(hub), set()).add("index:" + hub["kind"])
        for child in hub["children"]:
            inbound_sources.setdefault(child["path"], set()).add(owner)
    still = [path for path, found in inbound_sources.items() if len(found) < 3]
    still.sort(key=lambda path: (len(inbound_sources[path]), path))
    neighbour_of = {}
    for name in countries():
        neighbour_of[name] = _all_neighbours(name) | {name}
    for target in still:
        if len(inbound_sources.get(target, ())) >= 3:
            continue
        page = by_path.get(target)
        target_obj = targets.get(target)
        if page is None or target_obj is None:
            continue
        wanted = set()
        for name in page_country_set(page):
            wanted |= neighbour_of.get(name, {name})
        sources = []
        for source, other in by_path.items():
            if source == target or not (page_country_set(other) & wanted):
                continue
            if target in inbound_sources.get(source, ()) or any(item == target for item, _label in extras.get(source, ())):
                continue
            if any(item == target for item, _label in selected.get(source, ())):
                continue
            if len(selected.get(source, ())) + len(extras.get(source, ())) >= RELATED_CAP:
                continue
            if not _pair_ok(other, target):
                continue
            relevant, _tier, _km = related_relevance(
                page_country_set(other), page_points(other, endpoints_only=True),
                _criterion_slugs(other), target_obj,
            )
            if not relevant:
                continue
            sources.append((len(selected.get(source, ())) + len(extras.get(source, [])), source))
        sources.sort()
        label = labels.get(target) or target_obj.get("label") or target
        for _load, source in sources:
            if len(inbound_sources.get(target, ())) >= 3:
                break
            if len(selected.get(source, ())) + len(extras.get(source, ())) >= RELATED_CAP:
                continue
            extras.setdefault(source, []).append((target, label))
            inbound_sources.setdefault(target, set()).add(source)
    _topup_cache.update(key=key, data=extras, selected=selected)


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
# load_places() is called once per place while a hub decides which place pages to link.
# Restatting every place file on each of those calls made destination hubs take seconds.
_place_stamp_memo = {"dir": None, "sig": None, "value": None}


def _place_stamp():
    return _place_stamp_inner(force=_place_cache.get("places") is None)


def _place_stamp_inner(force=False):
    try:
        dir_mtime = os.stat(PLACES_DIR).st_mtime_ns
    except OSError:
        dir_mtime = None
    page_stamp = _stamp()
    sig = (dir_mtime, page_stamp)
    memo = _place_stamp_memo
    if not force and memo["value"] is not None and memo["dir"] == PLACES_DIR and memo["sig"] == sig:
        return memo["value"]
    parts = []
    if os.path.isdir(PLACES_DIR):
        for name in sorted(os.listdir(PLACES_DIR)):
            if name.endswith(".json"):
                try:
                    st = os.stat(os.path.join(PLACES_DIR, name))
                except OSError:
                    continue
                parts.append((name, st.st_mtime_ns, st.st_size))
    value = (tuple(parts), page_stamp)
    memo.update(dir=PLACES_DIR, sig=sig, value=value)
    return value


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


def _mention_pool(include_redirects=False):
    if include_redirects:
        return {page["path"]: page for page in load_pages().values() if is_verified(page)}
    return {page["path"]: page for page in pages()}


def live_mentions(place):
    """The place's mentions on list and route pages that are live (verified) right now."""
    live = _mention_pool(False)
    return [m for m in place.get("mentions") or [] if m.get("path") in live]


def grandfather_mentions(place):
    """Mentions on verified pages, including ones a merge has since redirected.

    A place that was on enough live pages before the merge stays indexable while it
    still has at least one mention. New places still need PLACE_MIN_MENTIONS.
    """
    live = _mention_pool(True)
    return [m for m in place.get("mentions") or [] if m.get("path") in live]


def _grandfathered(place):
    historical = grandfather_mentions(place)
    current = live_mentions(place)
    return len(historical) >= PLACE_MIN_MENTIONS and len(current) >= 1


def _base_problems(place):
    found = []
    mentions = live_mentions(place)
    kept = _grandfathered(place)
    if len(mentions) < PLACE_MIN_MENTIONS and not kept:
        found.append(f"mentioned on fewer than {PLACE_MIN_MENTIONS} live pages")
    blurbs = [m for m in mentions if m.get("why")]
    hist_blurbs = [m for m in grandfather_mentions(place) if m.get("why")]
    blurb_kept = kept and len(hist_blurbs) >= PLACE_MIN_BLURBS and len(blurbs) >= 1
    if len(blurbs) < PLACE_MIN_BLURBS and not blurb_kept:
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
# Regions and island groups that take "the" in titles, the same way the country list does.
_ARTICLE_NAMES = _THE_COUNTRIES | {
    "Algarve", "Azores", "Cayman Islands", "Cook Islands", "Dominican Republic",
    "Faroe Islands", "Seychelles",
}


def article_names():
    return set(_ARTICLE_NAMES)


def with_article(name):
    """'Philippines' -> 'the Philippines'. Leaves a name that already starts with 'the'."""
    text = str(name or "").strip()
    if not text or text.lower().startswith("the "):
        return text
    if text in _ARTICLE_NAMES:
        return "the " + text
    return text


def with_article_text(text):
    """Insert 'the' before article-names that are not already preceded by it."""
    out = str(text or "")
    for name in sorted(_ARTICLE_NAMES, key=len, reverse=True):
        out = re.sub(rf"(?i)(?<![A-Za-z])(?<!the ){re.escape(name)}(?![A-Za-z])", "the " + name, out)
    return out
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
    country = with_article(country)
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


def criterion_links(page):
    """[(path, label)] for the trip-style hubs a best-places or where-to-stay page belongs to."""
    if page.get("kind") not in ("best-places", "where-to-stay"):
        return []
    out, seen = [], set()
    for part in criterion_parts(page):
        info = criterion_hub(part)
        if not info:
            continue
        hub = get_hub(page["kind"], info[0])
        if not hub or not hub["indexable"]:
            continue
        path, _label = hub_link(hub)
        if path in seen or is_redirected(path):
            continue
        seen.add(path)
        tail = (hub.get("tail") or hub.get("crumb") or "trip").strip()
        out.append((path, f"More {tail[0].lower() + tail[1:]} guides"))
    return out


def place_country_hub_link(place):
    """(path, 'More in {country}') when the country best-places hub is indexable."""
    hub = get_hub("best-places", slugify(place.get("country") or ""))
    if not hub or not hub["indexable"]:
        return None
    path, _label = hub_link(hub)
    if is_redirected(path):
        return None
    country = place.get("country") or ""
    return path, f"More in {country}"


def related_hub_links(hub):
    """Three sibling trip-style hubs and the three largest country hubs, for the hub page."""
    kind = hub["kind"]
    crits = [item for item in hubs(kind) if item["type"] == "criterion" and item["path"] != hub["path"]]
    countries = [item for item in hubs(kind) if item["type"] == "country" and item["path"] != hub["path"]]
    crits.sort(key=lambda item: (-len(item["children"]), item["slug"]))
    countries.sort(key=lambda item: (-len(item["children"]), item["slug"]))
    out, seen = [], set()
    for item in crits[:3] + countries[:3]:
        path, label = hub_link(item)
        if path in seen or path == hub.get("path") or is_redirected(path):
            continue
        seen.add(path)
        out.append((path, label))
    return out


def _live_programmatic_path(kind, slug):
    """Canonical path when the page is verified, indexable and not redirected."""
    page = get(kind, slug)
    if not page or not is_verified(page):
        return None
    path = page.get("path") or ""
    if not path or is_redirected(path):
        return None
    return page


def seasonal_shift_links(page):
    """[(path, h1)] from a December page to its live January and February matches."""
    if not page or page.get("kind") not in KINDS:
        return []
    slug = page.get("slug") or ""
    if "december" not in slug or is_redirected(page.get("path") or ""):
        return []
    out = []
    for month in ("january", "february"):
        target_slug = slug.replace("december", month)
        if target_slug == slug:
            continue
        target = _live_programmatic_path(page["kind"], target_slug)
        if not target:
            continue
        out.append((target["path"], target.get("h1") or target["path"]))
    return out


def hub_place_links(hub):
    """Indexable place pages that belong on this country hub."""
    if not hub or hub.get("type") != "country":
        return []
    country = hub.get("country") or ""
    if not country or country == "Multi-country":
        return []
    out = []
    if hub.get("kind") == "between":
        seen = set()
        child_paths = {child.get("path") for child in hub.get("children") or []}
        for place in places():
            if place.get("path") in seen:
                continue
            mentions = {m.get("path") for m in live_mentions(place)}
            if mentions & child_paths:
                seen.add(place["path"])
                out.append((place["path"], place["name"]))
    else:
        for place in places():
            if (place.get("country") or "") == country:
                out.append((place["path"], place["name"]))
    out.sort(key=lambda pair: pair[1].lower())
    return out


def hub_route_links(hub):
    """Road-trip pages for a best-places or where-to-stay country hub."""
    if not hub or hub.get("type") != "country" or hub.get("kind") == "between":
        return []
    other = get_hub("between", hub.get("slug") or "")
    if not other or not other.get("indexable"):
        return []
    return [(child["path"], child.get("h1") or child["path"]) for child in other.get("children") or []]


def hub_stay_links(hub):
    """Where-to-stay guides for a best-places or between country hub."""
    if not hub or hub.get("type") != "country" or hub.get("kind") == "where-to-stay":
        return []
    other = get_hub("where-to-stay", hub.get("slug") or "")
    if not other or not other.get("indexable"):
        return []
    return [(child["path"], child.get("h1") or child["path"]) for child in other.get("children") or []]


def hub_style_links(hub):
    """Indexable trip-style hubs used by this country hub's children."""
    if not hub or hub.get("type") != "country":
        return []
    out, seen = [], set()
    for child in hub.get("children") or []:
        for part in criterion_parts(child):
            info = criterion_hub(part)
            if not info:
                continue
            other = get_hub(hub["kind"], info[0])
            if not other or not other.get("indexable"):
                continue
            path, label = hub_link(other)
            if path in seen or is_redirected(path):
                continue
            seen.add(path)
            out.append((path, label))
    out.sort(key=lambda pair: pair[1].lower())
    return out


def hub_list_links(hub):
    """Best-places lists for a between or where-to-stay country hub."""
    if not hub or hub.get("type") != "country" or hub.get("kind") == "best-places":
        return []
    other = get_hub("best-places", hub.get("slug") or "")
    if not other or not other.get("indexable"):
        return []
    links = []
    merged = other.get("merged")
    if merged is not None:
        links.append((merged["path"], merged.get("h1") or merged["path"]))
    for child in other.get("children") or []:
        links.append((child["path"], child.get("h1") or child["path"]))
    return links


def _first_sentence(text):
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    return re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0].strip()


def _word_count(text):
    return len(re.findall(r"[^\W_]+", text or "", flags=re.UNICODE))


def _hub_pages(hub):
    """The merged list (when the hub is that page) plus every child list."""
    sources, seen = [], set()
    merged = hub.get("merged")
    if merged:
        sources.append(merged)
        seen.add(merged.get("path"))
    for child in hub.get("children") or []:
        if child.get("path") in seen:
            continue
        sources.append(child)
        seen.add(child.get("path"))
    return sources


def hub_intro_text(hub):
    """150 to 250 words from this hub's own lists. No facts beyond that data."""
    sources = _hub_pages(hub)
    kind = hub.get("kind")
    noun = {"best-places": "list", "between": "route", "where-to-stay": "guide"}.get(kind, "page")
    count = len(sources)
    nouns = noun if count == 1 else noun + "s"
    countries = []
    for child in sources:
        for name in page_countries(child):
            if name and name != "Multi-country" and name not in countries:
                countries.append(name)
    titled = with_article(hub.get("crumb") or "")
    if hub.get("type") == "criterion":
        opener = (
            f"{hub.get('crumb') or 'These'} guides are grouped one destination at a time, "
            "because the best months are not the same everywhere. "
            f"This page collects {count} {nouns}"
        )
    else:
        opener = f"This page collects {count} {nouns} for {titled or 'this country'}"
    if countries:
        shown = ", ".join(countries[:8])
        extra = len(countries) - min(8, len(countries))
        opener += f" across {shown}" + (f" and {extra} more" if extra else "")
    opener += ". Each one ranks the places, says why each place fits, puts them on a map and gives the best months."

    lines = []
    for child in sources:
        heading = child.get("h1") or child.get("destination") or ""
        season = " ".join((child.get("best_season") or "").split())
        intro = " ".join((child.get("intro") or "").split())
        if heading and season:
            lines.append(f"{heading}: {season if season.endswith('.') else season + '.'}")
        if heading and intro and intro != season:
            lines.append(f"{heading}. {intro if intro.endswith('.') else intro + '.'}")
        items = child.get("places") or child.get("stops") or child.get("areas") or []
        for item in items:
            name = item.get("name") or ""
            why = " ".join((item.get("why") or "").split())
            if name and why:
                lines.append(f"{name}: {why if why.endswith('.') else why + '.'}")
        for faq in child.get("faqs") or []:
            question = " ".join((faq.get("question") or "").split())
            answer = " ".join((faq.get("answer") or "").split())
            if question and answer:
                lines.append(f"{question} {answer if answer.endswith('.') else answer + '.'}")
    names = [child.get("h1") for child in sources if child.get("h1")]
    if names:
        lines.append("The pages collected here are " + ", ".join(names) + ".")
    lines.append(
        f"There {'is' if count == 1 else 'are'} {count} {nouns} linked below, "
        "each with its own map and its own best months."
    )
    chosen = []
    total = _word_count(opener)
    for line in lines:
        extra = _word_count(line)
        if total + extra > 250 and total >= 150:
            break
        if total + extra > 250:
            need = 160 - total
            if need > 0:
                chosen.append(" ".join(line.split()[:need]))
                total += need
            break
        chosen.append(line)
        total += extra
        if total >= 220:
            break
    while total < 150 and lines:
        # The lists are short. Add the structural line again only if it is not already last.
        filler = (
            f"The {count} {nouns} below are the whole set, with the best months taken from each page."
        )
        extra = _word_count(filler)
        if total + extra > 250:
            break
        chosen.append(filler)
        total += extra
        if total >= 150:
            break
        # Still short: repeat place lines, which are already on the lists.
        for line in lines:
            if total >= 150 or total + _word_count(line) > 250:
                break
            chosen.append(line)
            total += _word_count(line)
        break
    detail = " ".join(chosen)
    if detail:
        return opener + "\n\n" + detail
    return opener


def see_also_problems(record, limit=2):
    """Reasons a page's see_also block is invalid. Empty means it can be rendered.

    `limit` is the most sentences allowed: 2 on programmatic and places pages,
    5 on trip pages."""
    items = record.get("see_also") or []
    if not isinstance(items, list):
        return ["see_also is not a list"]
    found = []
    if len(items) > limit:
        found.append(f"more than {limit} see_also sentences")
    anchors = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            found.append("see_also entry is not an object")
            continue
        target = str(item.get("to") or "")
        sentence = str(item.get("sentence") or "")
        anchor = str(item.get("anchor") or "")
        if sentence.count("{link}") != 1:
            found.append(f"{target} sentence must contain {{link}} once")
        if not anchor:
            found.append(f"{target} is missing an anchor")
        elif anchor.strip().casefold() in seen:
            found.append(f"{target} repeats the anchor {anchor!r}")
        seen.add(anchor.strip().casefold())
        anchors.append(anchor)
        if not _see_also_target_ok(target):
            found.append(f"{target} is missing, redirected or noindex")
    return found


def _see_also_target_ok(path):
    if not path or not path.startswith("/") or is_redirected(path):
        return False
    parts = [bit for bit in path.split("/") if bit]
    if not parts:
        return False
    if parts[0] in KINDS and len(parts) >= 2:
        slug = parts[1]
        page = get(parts[0], slug)
        if page and is_verified(page) and not is_redirected(page.get("path")):
            return True
        hub = get_hub(parts[0], slug)
        return bool(hub and hub["indexable"] and not is_redirected(_hub_target(hub)))
    if parts[0] == "places" and len(parts) >= 2:
        place = get_place(parts[1])
        return place_indexable(place)
    if parts[0] == "destinations" and len(parts) == 2 and SLUG_RE.match(parts[1]):
        return True
    if parts[0] == "pages" and len(parts) == 2 and parts[1].endswith(".html"):
        return SLUG_RE.match(parts[1][:-5]) is not None
    return False


def jaccard(left, right):
    a, b = set(left), set(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def list_overlap(page, others, threshold=0.80):
    """Path of an existing same-country list whose place names overlap this one by >= threshold."""
    if page.get("kind") != "best-places":
        return None
    names = [item.get("name") for item in page.get("places") or [] if item.get("name")]
    country = page.get("country")
    redirected = programmatic_redirects()
    for other in others:
        if other.get("kind") != "best-places" or other.get("path") == page.get("path"):
            continue
        if other.get("path") in redirected or other.get("country") != country:
            continue
        other_names = [item.get("name") for item in other.get("places") or [] if item.get("name")]
        if jaccard(names, other_names) >= threshold:
            return other.get("path")
    return None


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
    inbound = _static_inbound()
    for path, target in related_targets().items():
        if path in exclude or path in INDEX_PATH.values() or is_redirected(path):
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
                        inbound.get(path, 0), path), path, target["label"]))
    ranked.sort(key=lambda r: r[0])
    return [(path, label) for _key, path, label in ranked]


_FILL_RANKED_ORIGINAL = _fill_ranked
