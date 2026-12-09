"""One-off fixes for visitor-generated trip pages that live on the Render disk.

Generated pages are stored as finished HTML on the persistent disk, so a code
fix does not reach a page that already exists. Each entry here describes an
exact, idempotent edit to one stored page. apply_page_repairs() in app.py runs
them at startup; a page that is already fixed, or missing, is left alone.
"""
import re

REPAIRS = {
    # The model copied the airport from the prompt's JSON example (Lisbon) into
    # a Tokyo-only trip, and the title promised several cities.
    "best-walkable-cities-to-explore-in-japan-202612020501-c5eb": {
        "old_title": "Best Walkable Cities to Explore in Japan",
        "new_title": "Best Walkable Neighborhoods to Explore in Tokyo",
        "drop_place": "Humberto Delgado Airport",
        "drop_place_query": "Humberto+Delgado+Airport,Lisbon,Portugal",
    },
}

_STOP_LI = re.compile(r'<li class="stop"[^>]*>(?:(?!</li>).)*?</li>', re.S)
_ROUTE_SECTION = re.compile(r'<section class="day" id="route-stops">.*?</section>', re.S)
_EMPTY_LIST = re.compile(r'<ol class="day-stops">\s*</ol>')


def _drop_stop(document, place):
    changed = False

    def keep(match):
        nonlocal changed
        block = match.group(0)
        if f"<h3>{place}</h3>" in block:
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
    for tail in (f"&amp;waypoints={query}", f"&waypoints={query}"):
        if tail in document:
            document = document.replace(tail, "")
            changed = True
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
    if place:
        document, hit = _drop_stop(document, place)
        changed = changed or hit
    query = spec.get("drop_place_query")
    if query:
        document, hit = _drop_waypoint(document, query)
        changed = changed or hit
    return document, changed
