"""One-off fixes for visitor-generated trip pages that live on the Render disk.

Generated pages are stored as finished HTML on the persistent disk, so a code
fix does not reach a page that already exists. Each entry here describes an
exact, idempotent edit to one stored page. apply_page_repairs() in app.py runs
them at startup; a page that is already fixed, or missing, is left alone.

strip_prompt_example_leaks() also runs on serve in finish_served_page() so any
other stored non-Lisbon page that copied the old prompt example airport is
cleaned transparently without touching genuine Lisbon/Portugal trips.
"""
import json
import re

# Places that appeared only as examples in PROMPT's old JSON sample. If one
# shows up on a stored trip that is not there, the model copied the example.
PROMPT_EXAMPLE_PLACES = (
    ("Humberto Delgado Airport", ("lisbon", "lisboa", "portugal")),
)

REPAIRS = {
    # The model copied the airport from the prompt's JSON example (Lisbon) into
    # a Tokyo-only trip, and the title promised several cities.
    "best-walkable-cities-to-explore-in-japan-202612020501-c5eb": {
        "old_title": "Best Walkable Cities to Explore in Japan",
        "new_title": "Best Walkable Neighborhoods to Explore in Tokyo",
        "drop_place": "Humberto Delgado Airport",
        "drop_place_query": "Humberto+Delgado+Airport,Lisbon,Portugal",
    },
    # Other Dec 1-8 visitor-generated trips that copied the same Lisbon airport
    # example before PR #52 removed it from PROMPT.
    "best-walkable-hotels-in-tokyo-for-food-lovers-202612010117-99cc": {
        "drop_place": "Humberto Delgado Airport",
    },
    "best-wheelchair-accessible-hotels-in-chicago-202612022154-3463": {
        "drop_place": "Humberto Delgado Airport",
    },
    "best-walkable-hotels-in-tokyo-202612040242-f582": {
        "drop_place": "Humberto Delgado Airport",
    },
    "best-walkable-hotels-in-tokyo-for-couples-202612052222-fd1e": {
        "drop_place": "Humberto Delgado Airport",
    },
    "family-friendly-tokyo-and-kyoto-itinerary-202612080254-8a9f": {
        "drop_place": "Humberto Delgado Airport",
    },
}

_STOP_LI = re.compile(r'<li class="stop"[^>]*>(?:(?!</li>).)*?</li>', re.S)
_STOP_H3 = re.compile(r"<h3>([^<]*)</h3>", re.I)
_ROUTE_SECTION = re.compile(r'<section class="day" id="route-stops">.*?</section>', re.S)
_EMPTY_LIST = re.compile(r'<ol class="day-stops">\s*</ol>')
_TRIP_MAP_DATA = re.compile(
    r'(<script type="application/json" id="trip-map-data">)(.*?)(</script>)', re.S
)
_TITLE_OR_H1 = re.compile(r"<(?:title|h1\b[^>]*)>(.*?)</(?:title|h1)>", re.S | re.I)


def _drop_stop(document, place):
    changed = False
    needle = place.casefold()

    def keep(match):
        nonlocal changed
        block = match.group(0)
        heading = _STOP_H3.search(block)
        if heading and needle in heading.group(1).casefold():
            changed = True
            return ""
        return block

    document = _STOP_LI.sub(keep, document)
    if changed:
        # A route section left with no stops goes too.
        def tidy(match):
            return "" if _EMPTY_LIST.search(match.group(0)) else match.group(0)

        document = _ROUTE_SECTION.sub(tidy, document)
    return document, changed


def _drop_waypoint(document, query):
    changed = False
    for separator in ("|", "%7C", "%7c"):
        for pattern in (f"{query}{separator}", f"{separator}{query}"):
            if pattern in document:
                document = document.replace(pattern, "")
                changed = True
    # A route whose only waypoint was this one.
    for tail in (f"&amp;waypoints={query}", f"&waypoints={query}", f"\\u0026waypoints={query}"):
        if tail in document:
            document = document.replace(tail, "")
            changed = True
    return document, changed


def _drop_place_waypoints(document, place):
    """Drop any Google Maps waypoints= segment starting with place."""
    words = [re.escape(part) for part in place.split() if part]
    if not words:
        return document, False
    encoded = r"(?:\+|%20)".join(words)
    token = encoded + r"[^|&\"'<\s\\]*"
    changed = False
    # Leading waypoint followed by another waypoint.
    pattern_first = re.compile(rf"(waypoints=){token}(?:\||%7[Cc])", re.I)
    document, count = pattern_first.subn(r"\1", document)
    changed = changed or count > 0
    # Middle or trailing waypoint preceded by a separator.
    pattern_next = re.compile(rf"(?:\||%7[Cc]){token}", re.I)
    document, count = pattern_next.subn("", document)
    changed = changed or count > 0
    # Only waypoint in the URL (HTML-escaped, raw, or JSON-escaped ampersand).
    pattern_only = re.compile(rf"(?:&amp;|&|\\u0026)waypoints={token}", re.I)
    document, count = pattern_only.subn("", document)
    changed = changed or count > 0
    return document, changed


def _drop_map_point(document, place):
    """Remove stray points matching place from #trip-map-data JSON."""
    if not document or 'id="trip-map-data"' not in document:
        return document, False
    needle = place.casefold()
    changed = False

    def swap(match):
        nonlocal changed
        try:
            data = json.loads(match.group(2).replace("\\u003c", "<"))
        except ValueError:
            return match.group(0)
        points = data.get("points") if isinstance(data, dict) else None
        if not isinstance(points, list):
            return match.group(0)
        kept = [
            point for point in points
            if not (isinstance(point, dict) and needle in str(point.get("label") or "").casefold())
        ]
        if len(kept) == len(points):
            return match.group(0)
        changed = True
        data["points"] = kept
        payload = json.dumps(data, ensure_ascii=True).replace("<", "\\u003c")
        return match.group(1) + payload + match.group(3)

    document = _TRIP_MAP_DATA.sub(swap, document)
    return document, changed


def _drop_place(document, place, query=None):
    changed = False
    document, hit = _drop_stop(document, place)
    changed = changed or hit
    if query:
        document, hit = _drop_waypoint(document, query)
        changed = changed or hit
    document, hit = _drop_place_waypoints(document, place)
    changed = changed or hit
    document, hit = _drop_map_point(document, place)
    changed = changed or hit
    return document, changed


def _document_context_text(document, location="", slug=""):
    parts = [str(location or ""), str(slug or "")]
    for match in _TITLE_OR_H1.finditer(document or ""):
        parts.append(match.group(1))
    return " ".join(parts).casefold()


def strip_prompt_example_leaks(document, location="", slug=""):
    """Strip leaked prompt-example places from a non-matching stored trip page.

    Fast-paths out when none of the known example places appear in the HTML.
    Never modifies pages whose location, slug, title, or H1 belongs to the
    example place's home city/country. Idempotent.
    """
    if not document:
        return document, False
    folded = document.casefold()
    changed = False
    context = None
    for place, homes in PROMPT_EXAMPLE_PLACES:
        if place.casefold() not in folded:
            continue
        if context is None:
            context = _document_context_text(document, location=location, slug=slug)
        if any(home in context for home in homes):
            continue
        document, hit = _drop_place(document, place)
        if hit:
            changed = True
            folded = document.casefold()
    return document, changed


def repair_document(slug, document):
    """Return (document, changed) for a stored page. Idempotent."""
    spec = REPAIRS.get(slug)
    if not spec or not document:
        return document, False
    changed = False
    old, new = spec.get("old_title"), spec.get("new_title")
    if old and new and old in document:
        document = document.replace(old, new)
        changed = True
    place = spec.get("drop_place")
    query = spec.get("drop_place_query")
    if place:
        document, hit = _drop_place(document, place, query=query)
        changed = changed or hit
    elif query:
        document, hit = _drop_waypoint(document, query)
        changed = changed or hit
    return document, changed
