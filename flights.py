"""The /flights page: airports and route patterns we already have, plus a
Google Flights link. No fares are invented or shown.
"""
from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime
from urllib.parse import urlencode

import programmatic
import trip_ready

ROOT = os.path.dirname(os.path.abspath(__file__))
TRIPS_DIR = os.path.join(ROOT, "content", "trips")

KINDS = ("round", "one")
CABINS = ("economy", "premium", "business", "first")
CABIN_LABELS = {
    "economy": "Economy",
    "premium": "Premium economy",
    "business": "Business",
    "first": "First",
}
FLEX = ("exact", "1", "3", "7")
FLEX_LABELS = {"exact": "Exact dates", "1": "± 1 day", "3": "± 3 days", "7": "± 1 week"}
STOPS = ("any", "nonstop", "1")
STOPS_LABELS = {"any": "Any", "nonstop": "Nonstop only", "1": "1 stop"}
STOP_CHIP_ARIA = {"1": "1 stop at most"}
STOPS_SUMMARY = {"any": "Any stops", "nonstop": "Nonstop only", "1": "1 stop at most"}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PRICE_RE = re.compile(r"[$€£¥]|(\b\d[\d,]*(?:\.\d+)?\s*(?:usd|eur|gbp|dollars|euros|pounds)\b)", re.I)

HANDOFF_NOTE = (
    "Opens Google Flights in a new tab with your route, dates and travelers. "
    "Set stops and date flexibility there. Google's terms and privacy policy apply there."
)


def esc(value):
    return html.escape(str(value or ""), quote=True)


def _clean(value, limit=180):
    return " ".join(str(value or "").split())[:limit].strip()


def _date_ok(value):
    text = _clean(value, 10)
    if not _DATE_RE.fullmatch(text):
        return ""
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return ""
    return text


def _count(value, default=0, cap=9):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = default
    return max(0, min(number, cap))


def normalize_query(raw):
    """Turn request query values into the form state. Does not decide errors."""
    kind = _clean(raw.get("kind"), 12).lower()
    if kind not in KINDS:
        kind = "round"
    cabin = _clean(raw.get("cabin"), 20).lower().replace(" ", "").replace("-", "").replace("_", "")
    aliases = {"premiumeconomy": "premium", "firstclass": "first", "businessclass": "business"}
    cabin = aliases.get(cabin, cabin)
    if cabin not in CABINS:
        cabin = "economy"
    flex = _clean(raw.get("flex"), 12).lower()
    if flex not in FLEX:
        flex = "exact"
    stops = _clean(raw.get("stops"), 12).lower().replace(" ", "").replace("-", "")
    if stops in {"nonstoponly", "nonstop"}:
        stops = "nonstop"
    elif stops in {"1stop", "onestop", "1"}:
        stops = "1"
    elif stops not in STOPS:
        stops = "any"
    adults = _count(raw.get("adults"), default=1)
    if adults < 1 and _count(raw.get("children")) == 0 and _count(raw.get("infants")) == 0:
        adults = 1
    return {
        "search": _clean(raw.get("search"), 4) in {"1", "true", "yes"},
        "kind": kind,
        "origin": _clean(raw.get("origin") or raw.get("from"), 120),
        "to": _clean(raw.get("to"), 180),
        "depart": _date_ok(raw.get("depart")),
        "return_date": _date_ok(raw.get("return") or raw.get("return_date")),
        "adults": adults,
        "children": _count(raw.get("children")),
        "infants": _count(raw.get("infants")),
        "cabin": cabin,
        "flex": flex,
        "stops": stops,
        "trip": _clean(raw.get("trip"), 80),
        "depart_raw": _clean(raw.get("depart"), 20),
        "return_raw": _clean(raw.get("return") or raw.get("return_date"), 20),
    }


def validate(state):
    """Errors for a submitted search. Empty when the search was not submitted."""
    if not state.get("search"):
        return {}
    errors = {}
    if len(state.get("origin") or "") < 2:
        errors["origin"] = "Add a city or airport to leave from."
    if len(state.get("to") or "") < 2:
        errors["to"] = "Add a city or airport to fly to."
    if state.get("origin") and state.get("to") and state["origin"].casefold() == state["to"].casefold():
        errors["to"] = "From and To are the same place. Pick two different places."
    if not state.get("depart"):
        errors["depart"] = "Choose a departure date." if not state.get("depart_raw") else "Enter a real departure date."
    if state.get("kind") != "one":
        if not state.get("return_date"):
            errors["return"] = "Choose a return date." if not state.get("return_raw") else "Enter a real return date."
        elif state.get("depart") and state["return_date"] < state["depart"]:
            errors["return"] = "The return date has to be on or after the departure."
    return errors


def _fold(value):
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def match_place(destination):
    """The place record whose name is the destination, when we have one."""
    head = _fold(str(destination or "").split(",")[0])
    if len(head) < 3:
        return None
    found = None
    for place in programmatic.load_places().values():
        name = _fold(place.get("name"))
        if name == head:
            return place
        if head.startswith(name + " ") and (found is None or len(name) > len(_fold(found.get("name")))):
            found = place
    return found


def _load_trip(slug):
    slug = _clean(slug, 80)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,180}", slug or ""):
        return None
    path = os.path.join(TRIPS_DIR, slug + ".json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if isinstance(data, dict):
        data["slug"] = slug
        return data
    return None


def match_trip(destination, slug=""):
    """A curated trip whose location is this destination, for route patterns."""
    pinned = _load_trip(slug)
    if pinned:
        return pinned
    head = _fold(str(destination or "").split(",")[0])
    if len(head) < 3 or not os.path.isdir(TRIPS_DIR):
        return None
    for name in sorted(os.listdir(TRIPS_DIR)):
        if not name.endswith(".json"):
            continue
        data = _load_trip(name[:-5])
        if not data:
            continue
        city = _fold(str(data.get("location") or "").split(",")[0])
        block = data.get("getting_there") if isinstance(data.get("getting_there"), dict) else {}
        if city == head and (block.get("flight_options") or block.get("ground_transfer")):
            return data
    return None


def format_drive(seconds):
    try:
        minutes = int(round(float(seconds) / 60.0))
    except (TypeError, ValueError):
        return ""
    if minutes <= 0:
        return ""
    if minutes < 60:
        return f"about {minutes} min"
    hours, mins = divmod(minutes, 60)
    if mins == 0:
        return f"about {hours} h"
    return f"about {hours} h {mins} min"


def _no_price(text):
    text = _clean(text, 400)
    if not text or _PRICE_RE.search(text):
        return ""
    return text


def _people_label(state):
    parts = []
    adults = state.get("adults") or 0
    children = state.get("children") or 0
    infants = state.get("infants") or 0
    if adults:
        parts.append("1 adult" if adults == 1 else f"{adults} adults")
    if children:
        parts.append("1 child" if children == 1 else f"{children} children")
    if infants:
        parts.append("1 infant" if infants == 1 else f"{infants} infants")
    return ", ".join(parts) or "1 adult"


def _pretty_date(iso):
    text = _date_ok(iso)
    if not text:
        return ""
    try:
        return datetime.strptime(text, "%Y-%m-%d").strftime("%a, %b %-d")
    except ValueError:
        return text


def google_url(state):
    return trip_ready.google_flights_url(
        state.get("origin"),
        state.get("to"),
        depart=state.get("depart") or "",
        return_date="" if state.get("kind") == "one" else (state.get("return_date") or ""),
        one_way=state.get("kind") == "one",
        adults=state.get("adults") or 1,
        children=state.get("children") or 0,
        infants=state.get("infants") or 0,
        cabin=state.get("cabin") or "",
    )


def _chip_row(name, options, selected, label):
    buttons = []
    for value, text in options:
        on = "true" if value == selected else "false"
        aria = STOP_CHIP_ARIA.get(value, "") if name == "stops" else ""
        aria_attr = f' aria-label="{esc(aria)}"' if aria else ""
        buttons.append(
            f'<button type="button" class="chip" data-field="{esc(name)}" data-label="{esc(text)}" '
            f'data-value="{esc(value)}" aria-pressed="{on}"{aria_attr}>{esc(text)}</button>'
        )
    return f'<div class="chips" role="group" aria-label="{esc(label)}">{"".join(buttons)}</div>'


def _field_error(key, errors):
    message = (errors or {}).get(key)
    if not message:
        return ""
    return f'<p class="field-error" role="alert">{esc(message)}</p>'


def form_html(state, errors, prefill_note=""):
    kind = state.get("kind") or "round"
    one_way = kind == "one"
    cabin = state.get("cabin") or "economy"
    options = []
    for value, label in CABIN_LABELS.items():
        selected = " selected" if value == cabin else ""
        options.append(f'<option value="{esc(value)}"{selected}>{esc(label)}</option>')
    note = f'<p class="fs-prefill" role="status">{esc(prefill_note)}</p>' if prefill_note else ""
    invalid = {key: ' aria-invalid="true"' for key in (errors or {})}
    return f'''<form id="fs-form" class="fs-card" action="/flights" method="get" aria-label="Flight search">
  {note}
  <div class="fs-top">
    <span class="choice-label" id="tripKindLabel">Trip</span>
    <div class="tf-type fs-kind" role="group" aria-labelledby="tripKindLabel">
      <button type="button" class="chip" data-field="kind" data-label="Round trip" data-value="round" aria-pressed="{"true" if not one_way else "false"}">Round trip</button>
      <button type="button" class="chip" data-field="kind" data-label="One way" data-value="one" aria-pressed="{"true" if one_way else "false"}">One way</button>
    </div>
    <input type="hidden" id="fsKind" name="kind" value="{esc(kind)}">
  </div>
  <div class="tf-grid fs-route">
    <div class="hp-field c6">
      <label for="fsFrom">From <span class="tf-req">required</span></label>
      <input id="fsFrom" type="text" name="from" value="{esc(state.get("origin"))}" placeholder="City or airport, e.g. SFO" autocomplete="off" required{invalid.get("origin", "")} role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="fsFromSuggest">
      <ul class="place-suggest" id="fsFromSuggest" role="listbox" aria-label="Matching airports and cities" hidden></ul>
      {_field_error("origin", errors)}
    </div>
    <button type="button" class="fs-swap" id="fsSwap" aria-label="Swap From and To"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M7 4v16"/><path d="M3 8l4-4 4 4"/><path d="M17 20V4"/><path d="M13 16l4 4 4-4"/></svg></button>
    <div class="hp-field c6">
      <label for="fsTo">To <span class="tf-req">required</span></label>
      <input id="fsTo" type="text" name="to" value="{esc(state.get("to"))}" placeholder="City or airport, e.g. Kyoto, Japan" autocomplete="off" required{invalid.get("to", "")} role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="fsToSuggest">
      <ul class="place-suggest" id="fsToSuggest" role="listbox" aria-label="Matching airports and cities" hidden></ul>
      {_field_error("to", errors)}
    </div>
  </div>
  <div class="tf-grid fs-row2">
    <div class="hp-field c3">
      <label for="fsDepart">Depart <span class="tf-req">required</span></label>
      <input id="fsDepart" type="date" name="depart" value="{esc(state.get("depart"))}" required{invalid.get("depart", "")}>
      {_field_error("depart", errors)}
    </div>
    <div class="hp-field c3">
      <label for="fsReturn">Return{"" if one_way else ' <span class="tf-req">required</span>'}</label>
      <input id="fsReturn" type="date" name="return" value="{esc("" if one_way else state.get("return_date"))}"{" disabled" if one_way else ""}{invalid.get("return", "")}>
      {_field_error("return", errors)}
    </div>
    <div class="hp-field c3">
      <span class="fs-label" id="paxLabel">Passengers</span>
      <div class="fs-stepper" role="group" aria-labelledby="paxLabel">
        <button type="button" class="fs-step" id="paxMinus" aria-label="Fewer adults">−</button>
        <output id="paxOut" aria-live="polite">{esc(_people_label(state))}</output>
        <button type="button" class="fs-step" id="paxPlus" aria-label="More adults">+</button>
      </div>
      <button type="button" class="fs-pax-more" id="paxMore" aria-expanded="false" aria-controls="paxDetail" aria-label="Adults, children, infants">Passengers</button>
      <div id="paxDetail" class="fs-pax-detail" hidden>
        <label>Adults <input id="fsAdults" name="adults" type="number" min="1" max="9" value="{int(state.get("adults") or 1)}"></label>
        <label>Children <input id="fsChildren" name="children" type="number" min="0" max="9" value="{int(state.get("children") or 0)}"></label>
        <label>Infants <input id="fsInfants" name="infants" type="number" min="0" max="9" value="{int(state.get("infants") or 0)}"></label>
      </div>
    </div>
    <div class="hp-field c3">
      <label for="fsCabin">Cabin</label>
      <select id="fsCabin" name="cabin" class="fs-select">{"".join(options)}</select>
    </div>
  </div>
  <div class="tf-grid fs-row3">
    <div class="hp-field c6">
      <span class="fs-label" id="flexLabel">Date flexibility</span>
      {_chip_row("flex", [(key, FLEX_LABELS[key]) for key in FLEX], state.get("flex") or "exact", "Date flexibility")}
      <input type="hidden" id="fsFlex" name="flex" value="{esc(state.get("flex") or "exact")}">
    </div>
    <div class="hp-field c6">
      <span class="fs-label" id="stopsLabel">Stops</span>
      {_chip_row("stops", [(key, STOPS_LABELS[key]) for key in STOPS], state.get("stops") or "any", "Stops")}
      <input type="hidden" id="fsStops" name="stops" value="{esc(state.get("stops") or "any")}">
    </div>
  </div>
  <input type="hidden" name="search" value="1">
  {f'<input type="hidden" name="trip" value="{esc(state.get("trip"))}">' if state.get("trip") else ""}
  <div class="fs-foot">
    <button type="submit" class="hp-submit">Search flights <span aria-hidden="true">→</span></button>
  </div>
</form>'''


def _airport_table(place):
    rows = []
    for airport in place.get("airports") or []:
        if not isinstance(airport, dict):
            continue
        code = _clean(airport.get("iata"), 8)
        name = _clean(airport.get("name"), 120)
        if not (code or name):
            continue
        km = airport.get("straight_km")
        distance = f"{km} km" if isinstance(km, (int, float)) else ""
        drive = format_drive(airport.get("drive_s"))
        rows.append(
            "<tr>"
            f'<th scope="row"><span class="fs-iata">{esc(code)}</span></th>'
            f"<td>{esc(name)}</td><td>{esc(distance)}</td><td>{esc(drive)}</td>"
            "</tr>"
        )
    if not rows:
        return ""
    city = _clean(place.get("name"), 80)
    return (
        '<div class="fs-block c7">'
        f"<h3>Airports that serve {esc(city)}</h3>"
        '<table class="fs-table"><thead><tr>'
        '<th scope="col">Code</th><th scope="col">Airport</th>'
        '<th scope="col">Distance</th><th scope="col">Drive into town</th>'
        "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
        '<p class="hint fs-credit">Airports: OurAirports (public domain). Distances are straight-line. '
        "Drive times are OSRM routing estimates without traffic, from our place data.</p>"
        "</div>"
    )


def _patterns(trip, city):
    block = trip.get("getting_there") if isinstance(trip.get("getting_there"), dict) else {}
    cards = []
    for item in block.get("flight_options") or []:
        if not isinstance(item, dict):
            continue
        routing = _no_price(item.get("routing"))
        if not routing:
            continue
        bits = []
        for label, key in (("Airlines", "airlines"), ("Travel time", "travel_time"), ("Stops", "stops")):
            text = _no_price(item.get(key))
            if text:
                bits.append(f"<div><dt>{label}</dt><dd>{esc(text)}</dd></div>")
        note = _no_price(item.get("tradeoff") or item.get("tip"))
        note_html = f'<p class="fs-pattern-note">{esc(note)}</p>' if note else ""
        cards.append(
            '<li class="fs-pattern">'
            f'<p class="fs-pattern-route">{esc(routing)}</p>'
            f'<dl>{"".join(bits)}</dl>{note_html}</li>'
        )
    if not cards:
        return ""
    place = _clean(city, 80) or "this destination"
    return (
        '<div class="fs-block c12">'
        f"<h3>Typical routes into {esc(place)}</h3>"
        '<p class="hint fs-src">General patterns from our trip guide, not tied to your dates. '
        "Fares move with the season and the day of the week. This is a pattern, not a quote.</p>"
        f'<ul class="fs-patterns">{"".join(cards)}</ul></div>'
    )


def _transfer(trip, slug, city):
    block = trip.get("getting_there") if isinstance(trip.get("getting_there"), dict) else {}
    ground = block.get("ground_transfer") if isinstance(block.get("ground_transfer"), dict) else {}
    mode = _no_price(ground.get("mode"))
    time = _no_price(ground.get("time"))
    detail = _no_price(ground.get("detail"))
    bits = []
    if mode:
        bits.append(f"<p><strong>{esc(mode)}.</strong></p>")
    if time:
        bits.append(f"<p>{esc(time)}</p>")
    if detail:
        bits.append(f"<p>{esc(detail)}</p>")
    back = "".join(bits)
    link = ""
    if slug and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,180}", slug):
        place = _clean(city, 80) or "your"
        link = (
            f'<p class="fs-back"><a href="/pages/{esc(slug)}.html">'
            f'Back to your {esc(place)} trip <span aria-hidden="true">→</span></a></p>'
        )
    if not (back or link):
        return ""
    return (
        '<div class="fs-block c12 fs-arrival"><h3>From the airport to where you stay</h3>'
        f"{back}{link}</div>"
    )


def results_html(state):
    place = match_place(state.get("to"))
    trip = match_trip(state.get("to"), state.get("trip"))
    city = _clean((place or {}).get("name") or (str(state.get("to") or "").split(",")[0]), 80)
    kind = "One way" if state.get("kind") == "one" else "Round trip"
    dates = [f"Depart {_pretty_date(state.get('depart'))}"]
    if state.get("kind") != "one" and state.get("return_date"):
        dates.append(f"Return {_pretty_date(state.get('return_date'))}")
    sub = " · ".join([
        kind,
        *dates,
        _people_label(state),
        CABIN_LABELS.get(state.get("cabin"), "Economy"),
        FLEX_LABELS.get(state.get("flex"), "Exact dates"),
        STOPS_SUMMARY.get(state.get("stops"), "Any stops"),
    ])
    arrow = "→" if state.get("kind") == "one" else "⇄"
    airports = _airport_table(place) if place else ""
    missing = ""
    if not airports:
        missing = (
            '<div class="fs-block c7"><h3>Airports</h3>'
            "<p>We don't have airport details for this destination yet.</p></div>"
        )
    patterns = _patterns(trip, city) if trip else ""
    transfer = _transfer(trip or {}, (trip or {}).get("slug") or "", city) if trip else ""
    url = google_url(state)
    handoff = (
        '<div class="fs-block c5 fs-handoff">'
        "<h3>Compare flights and fares</h3>"
        "<p>TripAssembler doesn't show live fares or schedules. Open this search on Google Flights "
        "to see current flights, times, and prices.</p>"
        f'<a class="hp-submit fs-out" href="{esc(url)}" target="_blank" rel="noopener noreferrer" aria-label="Search Google Flights">'
        'Google Flights <span aria-hidden="true">↗</span></a>'
        f'<p class="hint">{esc(HANDOFF_NOTE)}</p>'
        "</div>"
    )
    return (
        '<section class="fs-results" aria-labelledby="fs-results-title">'
        '<div class="fs-results-head"><div>'
        '<p class="eyebrow">Your search</p>'
        f'<h2 id="fs-results-title">{esc(state.get("origin"))} '
        f'<span class="fs-swap-icon" aria-hidden="true">{arrow}</span> '
        f'<span class="fs-vh">to</span>{esc(state.get("to"))}</h2>'
        f'<p class="fs-results-sub">{esc(sub)}</p></div>'
        '<a class="fs-edit" href="#fs-form">Edit search</a></div>'
        '<div class="tf-grid fs-results-grid">'
        f"{airports or missing}{handoff}{patterns}{transfer}"
        "</div></section>"
    )


def prefill_note(state):
    """Status line when a trip link filled the form and the visitor has not searched yet."""
    if state.get("search") or not (state.get("to") or state.get("origin") or state.get("depart")):
        return ""
    city = _clean(str(state.get("to") or "").split(",")[0], 80) or "your"
    if state.get("trip"):
        return f"Filled from your {city} trip. Check the details, then search."
    if state.get("to") or state.get("depart"):
        return "Filled from your trip. Check the details, then search."
    return ""


def page_body(raw):
    state = normalize_query(raw)
    errors = validate(state)
    show_results = bool(state.get("search") and not errors)
    note = prefill_note(state)
    parts = [
        '<section class="fs-head"><div class="wrap">',
        '<nav class="crumbs" aria-label="Breadcrumb"><a href="/">Home</a> '
        '<span aria-hidden="true">/</span> <span aria-current="page">Flights</span></nav>',
        "<h1>Search <em>flights</em></h1>",
        "<p class=\"lede\">Find the airports that serve your destination, how long the ride into town takes, "
        "and typical routes. Compare live fares on Google Flights.</p>",
        "</div></section>",
        '<main class="wrap fs-main" id="fs-form">',
        form_html(state, errors, note),
        results_html(state) if show_results else "",
        "</main>",
    ]
    return "\n".join(parts), state, errors


def flights_href(to="", depart="", return_date="", origin="", slug=""):
    """Prefill link from the trip form or a trip page. No search is run yet."""
    params = {}
    to = _clean(to, 180)
    origin = _clean(origin, 120)
    if to:
        params["to"] = to
    if origin:
        params["from"] = origin
    if _date_ok(depart):
        params["depart"] = depart
    if _date_ok(return_date):
        params["return"] = return_date
    slug = _clean(slug, 80)
    if slug:
        params["trip"] = slug
    if not params:
        return "/flights"
    return "/flights?" + urlencode(params)


FORM_SCRIPT = r"""
<script id="flights-form-script">
(function () {
  var form = document.getElementById("fs-form");
  if (!form) return;
  var kind = document.getElementById("fsKind");
  var ret = document.getElementById("fsReturn");
  var adults = document.getElementById("fsAdults");
  var children = document.getElementById("fsChildren");
  var infants = document.getElementById("fsInfants");
  var out = document.getElementById("paxOut");

  function word(n, one, many) { return n + " " + (n === 1 ? one : many); }
  function label() {
    var parts = [];
    var a = parseInt(adults.value, 10) || 0;
    var c = parseInt(children.value, 10) || 0;
    var i = parseInt(infants.value, 10) || 0;
    if (a) parts.push(word(a, "adult", "adults"));
    if (c) parts.push(word(c, "child", "children"));
    if (i) parts.push(word(i, "infant", "infants"));
    out.textContent = parts.join(", ") || "1 adult";
  }
  function syncKind() {
    var one = kind.value === "one";
    ret.disabled = one;
    if (one) ret.removeAttribute("required");
    else ret.setAttribute("required", "");
    var chips = form.querySelectorAll('[data-field="kind"]');
    for (var n = 0; n < chips.length; n++) {
      chips[n].setAttribute("aria-pressed", chips[n].getAttribute("data-value") === kind.value ? "true" : "false");
    }
  }
  form.addEventListener("click", function (event) {
    var btn = event.target.closest ? event.target.closest("[data-field]") : null;
    if (!btn) return;
    var field = btn.getAttribute("data-field");
    var input = document.getElementById(field === "kind" ? "fsKind" : field === "flex" ? "fsFlex" : field === "stops" ? "fsStops" : "");
    if (!input) return;
    input.value = btn.getAttribute("data-value") || "";
    var group = btn.parentNode.querySelectorAll("[data-field]");
    for (var g = 0; g < group.length; g++) {
      group[g].setAttribute("aria-pressed", group[g] === btn ? "true" : "false");
    }
    if (field === "kind") syncKind();
  });
  document.getElementById("paxMinus").addEventListener("click", function () {
    adults.value = String(Math.max(1, (parseInt(adults.value, 10) || 1) - 1));
    label();
  });
  document.getElementById("paxPlus").addEventListener("click", function () {
    adults.value = String(Math.min(9, (parseInt(adults.value, 10) || 1) + 1));
    label();
  });
  [adults, children, infants].forEach(function (input) {
    input.addEventListener("input", label);
  });
  document.getElementById("paxMore").addEventListener("click", function () {
    var box = document.getElementById("paxDetail");
    var open = box.hidden;
    box.hidden = !open;
    this.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) adults.focus();
  });
  document.getElementById("fsSwap").addEventListener("click", function () {
    var from = document.getElementById("fsFrom");
    var to = document.getElementById("fsTo");
    var swap = from.value;
    from.value = to.value;
    to.value = swap;
  });
  function mark(id, message) {
    var input = document.getElementById(id);
    if (!input) return;
    input.setAttribute("aria-invalid", "true");
    var p = document.createElement("p");
    p.className = "field-error";
    p.setAttribute("role", "alert");
    p.textContent = message;
    input.insertAdjacentElement("afterend", p);
  }
  form.addEventListener("submit", function (event) {
    var old = form.querySelectorAll(".field-error");
    for (var i = 0; i < old.length; i++) old[i].remove();
    ["fsFrom", "fsTo", "fsDepart", "fsReturn"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.removeAttribute("aria-invalid");
    });
    var first = null;
    function bad(id, message) { if (!first) first = document.getElementById(id); mark(id, message); }
    if (!document.getElementById("fsFrom").value.trim()) bad("fsFrom", "Add a city or airport to leave from.");
    if (!document.getElementById("fsTo").value.trim()) bad("fsTo", "Add a city or airport to fly to.");
    else if (document.getElementById("fsFrom").value.trim().toLowerCase() === document.getElementById("fsTo").value.trim().toLowerCase()) {
      bad("fsTo", "From and To are the same place. Pick two different places.");
    }
    if (!document.getElementById("fsDepart").value) bad("fsDepart", "Choose a departure date.");
    if (kind.value !== "one") {
      if (!ret.value) bad("fsReturn", "Choose a return date.");
      else if (document.getElementById("fsDepart").value && ret.value < document.getElementById("fsDepart").value) {
        bad("fsReturn", "The return date has to be on or after the departure.");
      }
    }
    if (first) { event.preventDefault(); first.focus(); }
  });
  syncKind();
  var fromBox = document.getElementById("fsFrom");
  if (fromBox && !fromBox.value.trim()) fromBox.focus();
})();
</script>
<script id="place-suggest-script">
(function () {
  function setup(inputId, listId) {
    var input = document.getElementById(inputId);
    var list = document.getElementById(listId);
    if (!input || !list) return;
    var field = input.parentNode;
    if (field && getComputedStyle(field).position === "static") field.style.position = "relative";
    var items = [];
    var active = -1;
    var timer = null;
    var seq = 0;
    function close() { list.hidden = true; input.setAttribute("aria-expanded", "false"); active = -1; }
    function choose(index) {
      var item = items[index];
      if (!item) return;
      input.value = item.label;
      close();
    }
    function render() {
      list.innerHTML = "";
      items.forEach(function (item, index) {
        var li = document.createElement("li");
        li.setAttribute("role", "option");
        li.textContent = item.label;
        if (index === active) li.className = "is-active";
        li.addEventListener("mousedown", function (event) { event.preventDefault(); choose(index); });
        list.appendChild(li);
      });
      list.hidden = !items.length;
      input.setAttribute("aria-expanded", items.length ? "true" : "false");
    }
    function search() {
      var q = input.value.trim();
      if (q.length < 2) { items = []; close(); return; }
      var mine = ++seq;
      fetch("/api/place-suggest?q=" + encodeURIComponent(q), { headers: { "Accept": "application/json" } })
        .then(function (r) { return r.ok ? r.json() : { suggestions: [] }; })
        .then(function (data) {
          if (mine !== seq || document.activeElement !== input) return;
          items = (data && data.suggestions) || [];
          active = -1;
          render();
        }).catch(function () {});
    }
    input.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(search, 250); });
    input.addEventListener("keydown", function (event) {
      if (list.hidden || !items.length) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        active = (active + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        render();
      } else if (event.key === "Enter" && active >= 0) { event.preventDefault(); choose(active); }
      else if (event.key === "Escape") close();
    });
    input.addEventListener("blur", function () { setTimeout(close, 120); });
  }
  setup("fsFrom", "fsFromSuggest");
  setup("fsTo", "fsToSuggest");
})();
</script>
"""
