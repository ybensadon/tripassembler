"""The visitor's fresh-trip state and the Ready to book list.

Every link here is one the plan already holds (a hotel's own site) or a search
URL built directly from the plan's places. Nothing asks the model for a URL.
"""
import html
import json
import re
from urllib.parse import urlencode

# The AI note ("This plan was put together with AI tools. ...") was removed at the
# owner's request. Only pages saved before the change still carry it, so it is
# stripped when the page is served.
_STORED_DISCLOSURE_RE = re.compile(
    r'\s*<p class="book-disclosure">(?:(?!</p>).)*</p>', re.S,
)


def strip_stored_disclosure(document):
    """Remove the Ready to book AI note baked into pages saved before it was removed."""
    if not document or 'class="book-disclosure"' not in document:
        return document
    return _STORED_DISCLOSURE_RE.sub("", document)


FORM_FIELDS = (
    "origin", "where", "budget", "who", "must", "when", "interests", "travel_mode", "flight_priority",
    "trip_style", "pace", "budget_level", "spend_more", "budget_total", "budget_currency",
)
GROUPS = (("stay", "Stay"), ("getting", "Getting there"), ("do", "Do"), ("map", "Map"))
_URL_RE = re.compile(r"^https?://[^\s\"'<>]+$", re.I)
# Plan fields that may hold an operator or ticket page the plan already knows.
_KNOWN_LINK_KEYS = ("official_url", "ticket_url", "booking_url", "url")


def _t(value, limit=200):
    return " ".join(str(value or "").split())[:limit].strip()


def esc(value):
    """Attribute-safe, and braces neutralized so PAGE_TEMPLATE.format stays safe."""
    return html.escape(str(value or ""), quote=True).replace("{", "&#123;").replace("}", "&#125;")


def http_url(value):
    url = _t(value, 2000)
    return url if _URL_RE.match(url) else ""


def _is_search_link(url):
    low = url.lower()
    return (
        "google.com/maps" in low
        or "google.com/search" in low
        or "booking.com/searchresults" in low
        or "booking.com/search" in low
    )


# What a Google Flights URL can reliably carry, checked live on 2026-12-16.
# The public `q` parameter is a natural-language search. These shapes filled
# the Google Flights form when the page loaded (a datacenter IP is often
# stopped by the "unusual traffic" interstitial, so each shape was checked
# on a load that got past it):
#   * "Flights from SFO to KIX" showed San Francisco (SFO) and Osaka (KIX).
#   * "on 2027-06-01 through 2027-06-08" filled Departure Tue, Jun 1 and
#     Return Tue, Jun 8, and selected Round trip.
#   * "One way flights from SFO to KIX on 2027-04-10" selected One way.
#   * "2 adults" showed passenger count 2. "2 adults 1 child" showed 3.
#   * "business class" and "first class" selected those cabins.
# "premium economy" did not. The form stayed on Economy, so that cabin is
# left out of the link. Date flexibility and a stops cap have no confirmed
# `q` form. The undocumented `tfs` protobuf can pack them, and its field
# numbers have changed before, so this builder does not write `tfs`.
# Infants use the same counted-people wording as children ("1 infant").
# That wording was not loaded on its own.
def _flight_people_phrase(adults=1, children=0, infants=0):
    try:
        adults = int(adults or 0)
        children = int(children or 0)
        infants = int(infants or 0)
    except (TypeError, ValueError):
        return ""
    adults = max(0, min(adults, 9))
    children = max(0, min(children, 9))
    infants = max(0, min(infants, 9))
    if adults == 1 and children == 0 and infants == 0:
        return ""
    parts = []
    if adults:
        parts.append("1 adult" if adults == 1 else f"{adults} adults")
    if children:
        parts.append("1 child" if children == 1 else f"{children} children")
    if infants:
        parts.append("1 infant" if infants == 1 else f"{infants} infants")
    return " ".join(parts)


def google_flights_url(origin, destination, depart="", return_date="", one_way=False,
                       adults=1, children=0, infants=0, cabin=""):
    """Google Flights link. Only the `q` parts checked above are included.

    A call with just origin and destination stays the historical
    "Flights from X to Y" link.
    """
    origin = _t(origin, 120)
    destination = _t(destination, 120)
    if one_way:
        sentence = f"One way flights from {origin} to {destination}"
    else:
        sentence = f"Flights from {origin} to {destination}"
    depart = _t(depart, 10)
    return_date = _t(return_date, 10)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", depart):
        sentence += f" on {depart}"
        if not one_way and re.fullmatch(r"\d{4}-\d{2}-\d{2}", return_date):
            sentence += f" through {return_date}"
    people = _flight_people_phrase(adults, children, infants)
    if people:
        sentence += f" {people}"
    # Economy is Google's default, and "premium economy" did not select a cabin.
    key = _t(cabin, 40).lower()
    if key in {"business", "business class"}:
        sentence += " business class"
    elif key in {"first", "first class"}:
        sentence += " first class"
    return "https://www.google.com/travel/flights?" + urlencode({"q": sentence})


def driving_url(origin, destination):
    return "https://www.google.com/maps/dir/?" + urlencode(
        {"api": "1", "origin": origin, "destination": destination, "travelmode": "driving"}
    )


def official_search_url(name, location):
    return "https://www.google.com/search?" + urlencode({"q": f"{name} {location} official site".strip()})


def _known_link(item):
    if not isinstance(item, dict):
        return ""
    for key in _KNOWN_LINK_KEYS:
        url = http_url(item.get(key))
        if url and not _is_search_link(url):
            return url
    return ""


def book_items(assembly, open_url="", origin="", mode="", airport=None):
    """[{group, title, label, url}] in page order, one per link, no duplicates."""
    assembly = assembly if isinstance(assembly, dict) else {}
    location = _t(assembly.get("location"), 120)
    items = []
    for hotel in assembly.get("hotels") or []:
        if not isinstance(hotel, dict):
            continue
        name = _t(hotel.get("name"), 120)
        if not name:
            continue
        url = http_url(hotel.get("url"))
        if url and not _is_search_link(url):
            items.append({"group": "stay", "title": name, "label": "Check availability", "url": url})
        else:
            items.append({
                "group": "stay", "title": name, "label": "Find the official site",
                "url": official_search_url(name, location),
            })

    block = assembly.get("getting_there") if isinstance(assembly.get("getting_there"), dict) else {}
    origin = _t(origin, 120)
    airport = airport if isinstance(airport, dict) else {}
    if origin and location:
        if mode != "drive":
            target = _t(airport.get("code")) or _t(airport.get("name")) or location
            shown = _t(airport.get("label")) or target
            items.append({
                "group": "getting", "title": f"Flights from {origin} to {shown}",
                "label": "Search Google Flights", "url": google_flights_url(origin, target),
            })
        drive = block.get("drive_option") if isinstance(block.get("drive_option"), dict) else {}
        # A drive trip's full-route map link below already starts at From.
        if (mode == "drive" and not http_url(open_url)) or (mode != "drive" and _t(drive.get("route"))):
            items.append({
                "group": "getting", "title": f"Driving route from {origin}",
                "label": "Get directions", "url": driving_url(origin, location),
            })
    ground = block.get("ground_transfer") if isinstance(block.get("ground_transfer"), dict) else {}
    operator = _known_link(ground)
    if operator:
        items.append({
            "group": "getting", "title": _t(ground.get("mode"), 80) or "Airport transfer",
            "label": "Operator site", "url": operator,
        })

    for sight in assembly.get("attractions") or []:
        url = _known_link(sight)
        name = _t((sight or {}).get("name"), 120) if isinstance(sight, dict) else ""
        if url and name:
            items.append({"group": "do", "title": name, "label": "Tickets", "url": url})

    route = http_url(open_url)
    if route:
        items.append({"group": "map", "title": "The full route", "label": "Open in Google Maps", "url": route})

    seen = set()
    out = []
    for item in items:
        if item["url"] in seen:
            continue
        seen.add(item["url"])
        out.append(item)
    return out


def book_card_html(items):
    if not items:
        return ""
    parts = [
        '<div class="card book-card" id="book">',
        "<h2>Ready to book</h2>",
    ]
    index = 0
    for key, heading in GROUPS:
        rows = [item for item in items if item["group"] == key]
        if not rows:
            continue
        parts.append(f'<h3>{esc(heading)}</h3><ul class="book-list">')
        for item in rows:
            box_id = f"book-item-{index}"
            index += 1
            parts.append(
                '<li class="book-item">'
                f'<input type="checkbox" class="book-check" id="{box_id}">'
                f'<label for="{box_id}" class="book-title">{esc(item["title"])}</label> '
                f'<a class="book-link" href="{esc(item["url"])}" target="_blank" '
                f'rel="noopener noreferrer nofollow">{esc(item["label"])}</a>'
                f'<span class="book-url">{esc(item["url"])}</span>'
                "</li>"
            )
        parts.append("</ul>")
    parts.append(
        '<p class="book-tools"><button type="button" class="book-copy" data-book="copy-all" aria-label="Copy all links">'
        'Copy links</button> <span class="book-status" role="status" aria-live="polite"></span></p>'
    )
    parts.append("</div>")
    return "".join(parts)


def _first_sentence(text, limit=160):
    text = _t(text, 600)
    if not text:
        return ""
    match = re.match(r"(.+?[.!?])(\s|$)", text)
    sentence = match.group(1) if match else text
    if len(sentence) > limit:
        sentence = sentence[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "\u2026"
    return sentence


def day_summaries(assembly):
    """[{day, title, summary}] for the email's short day-by-day list."""
    out = []
    days = assembly.get("itinerary") if isinstance(assembly, dict) else None
    for index, day in enumerate(days if isinstance(days, list) else []):
        if not isinstance(day, dict):
            continue
        try:
            number = int(day.get("day") or index + 1)
        except (TypeError, ValueError):
            number = index + 1
        title = _t(day.get("title"), 120)
        summary = _first_sentence(day.get("description"))
        if title or summary:
            out.append({"day": number, "title": title, "summary": summary})
    return out[:14]


def page_data_script(title, days, items):
    """The email reads this back from the saved page. Same text the page shows."""
    payload = json.dumps(
        {"title": _t(title, 160), "days": days, "book": items},
        ensure_ascii=False, separators=(",", ":"),
    )
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/json" id="trip-ready-data">{payload}</script>'


_DATA_RE = re.compile(
    r'<script type="application/json" id="trip-ready-data">(.*?)</script>', re.S
)


def read_page_data(document):
    match = _DATA_RE.search(document or "")
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def change_href(location):
    location = _t(location, 120)
    query = urlencode({"where": location}) if location else ""
    return "/" + (f"?{query}" if query else "") + "#plan"


EMAIL_MARKER = "<!--ta-email-->"


def ready_panel_html(slug, location):
    """Hidden on every visit except the one right after /assemble (?new=1)."""
    return (
        f'<section class="card ready-panel" id="trip-ready" data-slug="{esc(slug)}" hidden '
        'aria-label="Your trip is ready">'
        '<p class="ready-title">Your trip is ready</p>'
        '<p class="ready-lede">It has its own link, so you can come back to it, share it, '
        "or change the details and assemble it again.</p>"
        f"{EMAIL_MARKER}"
        '<div class="ready-actions">'
        '<button type="button" class="ready-btn" data-ready="copy">Copy link</button>'
        f'<a class="ready-btn" data-ready="change" rel="nofollow" href="{esc(change_href(location))}">'
        "Change details</a>"
        '<button type="button" class="ready-close" data-ready="close" aria-label="Close">Close</button>'
        "</div>"
        '<p class="ready-status" role="status" aria-live="polite"></p>'
        "</section>"
    )


def plan_href(assembly):
    """'Make it mine': the form with as much of this plan filled in as fits it.
    From stays empty for the visitor, so the link lands on it."""
    assembly = assembly if isinstance(assembly, dict) else {}
    location = _t(assembly.get("location"), 120)
    if not location:
        return ""
    pairs = [("where", location)]
    budget = assembly.get("budget") if isinstance(assembly.get("budget"), dict) else {}
    lodging = _t(budget.get("lodging_per_night") or assembly.get("budget_lodging"), 60)
    if lodging:
        pairs.append(("budget", lodging if "night" in lodging.lower() else f"{lodging}/night"))
    raw = assembly.get("constraints")
    if isinstance(raw, str):
        raw = [raw]
    must = ", ".join(_t(item) for item in (raw if isinstance(raw, list) else []) if _t(item))
    if len(must) > 160:
        must = must[:160].rsplit(",", 1)[0]
    if must:
        pairs.append(("must", must))
    length = _t(assembly.get("length_label"), 40)
    if length:
        pairs.append(("when", length))
    return "/?" + urlencode(pairs) + "#plan"


def _div_end(document, start):
    """Index just past the </div> that closes the <div> opening at `start`."""
    depth = 0
    for match in re.compile(r"<(/?)div\b[^>]*>", re.I).finditer(document, start):
        depth += -1 if match.group(1) else 1
        if depth == 0:
            return match.end()
    return -1


def decorate_page(document, slug, assembly, items):
    """Add the fresh-trip panel, Ready to book (right after the stays card), the
    Book tab, the Make it mine prefill, and the data the email reads back."""
    assembly = assembly if isinstance(assembly, dict) else {}
    main = document.find('<div class="trip-main">')
    if main != -1:
        cut = main + len('<div class="trip-main">')
        panel = ready_panel_html(slug, assembly.get("location"))
        document = document[:cut] + "\n    " + panel + document[cut:]
    card = book_card_html(items)
    if card:
        stays = re.search(r'<div\b[^>]*\bid="stays"[^>]*>', document)
        at = _div_end(document, stays.start()) if stays else -1
        if at == -1:
            at = document.find('<div class="actions">', max(main, 0))
        if at != -1:
            document = document[:at] + "\n    " + card + document[at:]
            tab = '<a class="day-tab" href="#book">Book</a>'
            stays_tab = re.search(r'<a class="day-tab" href="#stays">[^<]*</a>', document)
            if stays_tab:
                document = document[:stays_tab.end()] + tab + document[stays_tab.end():]
            else:
                close = document.find("</div>", document.find('<div class="trip-tabs">'))
                if close != -1 and '<div class="trip-tabs">' in document:
                    document = document[:close] + tab + document[close:]
    mine = plan_href(assembly)
    if mine:
        document = re.sub(
            r'<a class="make-mine" href="[^"]*">',
            lambda _m: f'<a class="make-mine" href="{esc(mine)}">',
            document, count=1,
        )
    tail = page_data_script(assembly.get("title"), day_summaries(assembly), items) + "\n" + READY_SCRIPT + "\n"
    marker = "<!-- ta-enhanced v3 -->"
    if marker in document:
        document = document.replace(marker, tail + marker, 1)
    elif "</body>" in document:
        document = document.replace("</body>", tail + "</body>", 1)
    else:
        document += tail
    return document


READY_SCRIPT = r"""<script id="trip-ready-script">
(function () {
  var fields = ["where", "budget", "who", "must", "when", "interests", "travel_mode", "trip_style", "pace", "budget_level", "spend_more", "budget_total", "budget_currency", "origin"];
  function canonical() {
    var link = document.querySelector('link[rel="canonical"]');
    return (link && link.href) || (location.origin + location.pathname);
  }
  function copyText(text, done) {
    function fallback() {
      var area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) {}
      document.body.removeChild(area);
      done(ok);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { done(true); }, fallback);
    } else {
      fallback();
    }
  }
  function say(el, text) { if (el) el.textContent = text; }

  var panel = document.getElementById("trip-ready");
  if (panel) {
    var slug = panel.getAttribute("data-slug") || "";
    var key = "ta-new-" + slug;
    var params = new URLSearchParams(location.search);
    var fresh = params.get("new") === "1";
    try {
      if (fresh) sessionStorage.setItem(key, "1");
      else fresh = sessionStorage.getItem(key) === "1";
    } catch (e) {}
    if (params.has("new") && history.replaceState) {
      params.delete("new");
      var rest = params.toString();
      history.replaceState(null, "", location.pathname + (rest ? "?" + rest : "") + location.hash);
    }
    var status = panel.querySelector(".ready-status");
    var change = panel.querySelector('[data-ready="change"]');
    if (change) {
      try {
        var draft = JSON.parse(localStorage.getItem("tripassembler-draft") || "null");
        if (draft && draft.where) {
          var query = new URLSearchParams();
          var road = draft.trip_style === "road_trip_home" || draft.travel_mode === "drive";
          for (var i = 0; i < fields.length; i++) {
            var name = fields[i];
            if (name === "origin" && !road) continue;
            if (name === "flight_priority") continue;
            var value = String(draft[name] || "").trim();
            if (value) query.set(name, value);
          }
          change.href = "/?" + query.toString() + "#plan";
        }
      } catch (e) {}
    }
    if (fresh) {
      panel.hidden = false;
      document.body.classList.add("is-fresh-trip");
      if (typeof gtag === "function") gtag("event", "trip_ready_view", {});
    }
    panel.addEventListener("click", function (event) {
      var btn = event.target && event.target.closest ? event.target.closest("[data-ready]") : null;
      if (!btn) return;
      var what = btn.getAttribute("data-ready");
      if (what === "copy") {
        copyText(canonical(), function (ok) { say(status, ok ? "Link copied." : "Copy the link from the address bar."); });
      } else if (what === "close") {
        panel.hidden = true;
        document.body.classList.remove("is-fresh-trip");
        try { sessionStorage.removeItem(key); } catch (e) {}
      }
    });
    var form = panel.querySelector('form[data-ready="email"]');
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var out = form.querySelector(".ready-email-status");
        var email = (form.elements.email && form.elements.email.value || "").trim();
        var consent = form.elements.consent && form.elements.consent.checked;
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) { say(out, "Enter a valid email address."); return; }
        if (!consent) { say(out, "Tick the box so we can send it."); return; }
        var button = form.querySelector("button[type='submit']");
        if (button) button.disabled = true;
        say(out, "Sending\u2026");
        fetch("/api/trips/" + encodeURIComponent(slug) + "/email", {
          method: "POST",
          headers: {"Content-Type": "application/json", Accept: "application/json"},
          body: JSON.stringify({email: email, consent: true, website: (form.elements.website && form.elements.website.value) || ""})
        }).then(function (res) {
          return res.json().catch(function () { return {}; }).then(function (data) { return {ok: res.ok, data: data}; });
        }).then(function (result) {
          if (result.ok && result.data.ok) {
            say(out, "Sent. Check your inbox for the trip link and booking list.");
            if (typeof gtag === "function") gtag("event", "trip_email_sent", {});
          } else {
            say(out, (result.data && result.data.error) || "We couldn't send it. Try again in a minute.");
            if (button) button.disabled = false;
          }
        }, function () {
          say(out, "We couldn't send it. Try again in a minute.");
          if (button) button.disabled = false;
        });
      });
    }
  }

  var book = document.getElementById("book");
  if (book) {
    var bookKey = "ta-book-" + ((panel && panel.getAttribute("data-slug")) || location.pathname);
    var boxes = book.querySelectorAll(".book-check");
    var saved = {};
    try { saved = JSON.parse(localStorage.getItem(bookKey) || "{}") || {}; } catch (e) {}
    for (var b = 0; b < boxes.length; b++) {
      if (saved[boxes[b].id]) boxes[b].checked = true;
      boxes[b].addEventListener("change", function () {
        saved[this.id] = this.checked;
        try { localStorage.setItem(bookKey, JSON.stringify(saved)); } catch (e) {}
      });
    }
    var copyAll = book.querySelector('[data-book="copy-all"]');
    var bookStatus = book.querySelector(".book-status");
    if (copyAll) {
      copyAll.addEventListener("click", function () {
        var lines = [];
        var rows = book.querySelectorAll(".book-item");
        for (var r = 0; r < rows.length; r++) {
          var title = rows[r].querySelector(".book-title");
          var link = rows[r].querySelector(".book-link");
          if (link) lines.push((title ? title.textContent.trim() + ": " : "") + link.href);
        }
        lines.push("Trip: " + canonical());
        copyText(lines.join("\n"), function (ok) { say(bookStatus, ok ? "All links copied." : "Couldn't copy. Select the links below instead."); });
        if (typeof gtag === "function") gtag("event", "book_copy_all", {count: rows.length});
      });
    }
  }
})();
</script>"""


# --- Email me this trip -------------------------------------------------------
# Off until RESEND_API_KEY is set. One email per request: nobody is added to a list.

import hashlib
import hmac
import os
import threading
import time

RESEND_ENDPOINT = "https://api.resend.com/emails"
DEFAULT_FROM = "TripAssembler <info@tripassembler.com>"
DEFAULT_REPLY_TO = "info@tripassembler.com"
_EMAIL_RE = re.compile(r"^[^\s@<>\"',;]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


def email_enabled():
    if (os.getenv("TRIP_EMAIL_ENABLED") or "1").strip().lower() in {"0", "false", "off", "no"}:
        return False
    return bool((os.getenv("RESEND_API_KEY") or "").strip())


def email_from():
    return (os.getenv("TRIP_EMAIL_FROM") or "").strip() or DEFAULT_FROM


def valid_email(value):
    value = _t(value, 254)
    return value if _EMAIL_RE.match(value) and ".." not in value else ""


def email_token(secret_key, address):
    """Keyed hash of the address. Used as the unsubscribe token and the suppression key."""
    return hmac.new(secret_key, ("email|" + address.strip().lower()).encode("utf-8"), hashlib.sha256).hexdigest()[:32]


EMAIL_FORM_HTML = (
    '<form class="ready-email" data-ready="email" novalidate>'
    '<label for="ready-email-input">Email me this trip</label>'
    '<div class="ready-email-row">'
    '<input id="ready-email-input" type="email" name="email" autocomplete="email" '
    'inputmode="email" placeholder="you@example.com" required>'
    '<button type="submit" aria-label="Email me this trip">Email trip</button></div>'
    '<label class="ready-consent"><input type="checkbox" name="consent" required> '
    "<span>Send me this one email with the trip link and booking list from info@tripassembler.com. "
    "No newsletter. Every email has an unsubscribe link.</span></label>"
    '<input class="ready-hp" type="text" name="website" tabindex="-1" autocomplete="off" aria-hidden="true">'
    '<p class="ready-email-status" role="status" aria-live="polite"></p>'
    "</form>"
)


def with_email_form(document):
    """Swap the marker for the form when sending is configured. Done when the page is served."""
    if not document or EMAIL_MARKER not in document:
        return document
    return document.replace(EMAIL_MARKER, EMAIL_FORM_HTML if email_enabled() else "", 1)


class EmailLimits:
    """In-memory caps: per visitor, per address, and per day overall."""

    def __init__(self):
        self._lock = threading.Lock()
        self._by_ip = {}
        self._by_address = {}
        self._all = []

    def reset(self):
        with self._lock:
            self._by_ip.clear()
            self._by_address.clear()
            self._all.clear()

    def allow(self, ip_key, address_key, now=None):
        now = time.time() if now is None else now
        per_ip = int(os.getenv("TRIP_EMAIL_PER_IP_HOUR") or 5)
        per_address = int(os.getenv("TRIP_EMAIL_PER_ADDRESS_DAY") or 3)
        per_day = int(os.getenv("TRIP_EMAIL_DAILY_CAP") or 300)
        with self._lock:
            self._all = [t for t in self._all if now - t < 86400]
            ip_hits = [t for t in self._by_ip.get(ip_key, []) if now - t < 3600]
            address_hits = [t for t in self._by_address.get(address_key, []) if now - t < 86400]
            if len(self._all) >= per_day:
                return "daily"
            if ip_key and len(ip_hits) >= per_ip:
                return "visitor"
            if len(address_hits) >= per_address:
                return "address"
            self._all.append(now)
            if ip_key:
                self._by_ip[ip_key] = ip_hits + [now]
            self._by_address[address_key] = address_hits + [now]
            if len(self._by_ip) > 5000:
                self._by_ip.clear()
            if len(self._by_address) > 5000:
                self._by_address.clear()
            return ""


class Suppressions:
    """Hashed addresses that unsubscribed. Lives next to the pages on the persistent disk."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return set()
        return set(data) if isinstance(data, list) else set()

    def has(self, token):
        with self._lock:
            return token in self._load()

    def add(self, token):
        with self._lock:
            items = self._load()
            if token in items:
                return
            items.add(token)
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(sorted(items), handle)
            os.replace(tmp, self.path)


def build_email(data, page_url, unsubscribe_url):
    """(subject, html, text). Everything comes from the saved page's own data."""
    data = data if isinstance(data, dict) else {}
    title = _t(data.get("title"), 160) or "Your trip"
    days = [d for d in data.get("days") or [] if isinstance(d, dict)]
    book = [b for b in data.get("book") or [] if isinstance(b, dict) and http_url(b.get("url"))]
    subject = f"Your trip: {title}"[:150]

    text = [title, "", f"Your trip page: {page_url}", ""]
    rows = []
    if days:
        text.append("Day by day")
        for day in days:
            line = f"Day {day.get('day')}: {_t(day.get('title'))}".rstrip(": ")
            summary = _t(day.get("summary"))
            text.append(f"- {line}" + (f". {summary}" if summary else ""))
            rows.append(
                f'<li style="margin:0 0 8px"><strong>{html.escape(line)}</strong>'
                + (f"<br>{html.escape(summary)}" if summary else "")
                + "</li>"
            )
        text.append("")
    book_html = []
    if book:
        text.append("Ready to book")
        for key, heading in GROUPS:
            group = [b for b in book if b.get("group") == key]
            if not group:
                continue
            text.append(f"{heading}:")
            book_html.append(f'<p style="margin:14px 0 4px;font-weight:600">{html.escape(heading)}</p><ul style="margin:0;padding-left:18px">')
            for item in group:
                url = http_url(item.get("url"))
                text.append(f"- {_t(item.get('title'))} ({_t(item.get('label'))}): {url}")
                book_html.append(
                    f'<li style="margin:0 0 6px">{html.escape(_t(item.get("title")))}: '
                    f'<a href="{html.escape(url, quote=True)}" style="color:#A93C1C">{html.escape(_t(item.get("label")))}</a></li>'
                )
            book_html.append("</ul>")
        text.append("")
    footer = (
        "You're getting this one email because someone asked for it on tripassembler.com. "
        "We didn't add you to a mailing list."
    )
    text += [footer, f"Unsubscribe: {unsubscribe_url}", "TripAssembler · info@tripassembler.com"]

    body = (
        '<div style="font-family:Inter,Arial,sans-serif;color:#1C1A17;max-width:600px;margin:0 auto;line-height:1.5">'
        f'<h1 style="font-family:Georgia,serif;font-size:24px;margin:0 0 12px">{html.escape(title)}</h1>'
        f'<p><a href="{html.escape(page_url, quote=True)}" style="display:inline-block;background:#D2512B;color:#fff;'
        'padding:10px 18px;border-radius:999px;text-decoration:none;font-weight:600">Open your trip</a></p>'
        + (f'<h2 style="font-size:18px;margin:24px 0 8px">Day by day</h2><ul style="padding-left:18px">{"".join(rows)}</ul>' if rows else "")
        + (
            '<h2 style="font-size:18px;margin:24px 0 8px">Ready to book</h2>'
            + "".join(book_html)
            if book_html else ""
        )
        + f'<p style="font-size:12px;color:#8A8378;margin-top:32px">{html.escape(footer)} '
        f'<a href="{html.escape(unsubscribe_url, quote=True)}" style="color:#8A8378">Unsubscribe</a>.<br>'
        "TripAssembler · info@tripassembler.com</p></div>"
    )
    return subject, body, "\n".join(text)


async def send_email(http_client, to, subject, html_body, text_body, unsubscribe_url):
    """POST to Resend. Returns True on a 2xx. Never logs the key or the address."""
    key = (os.getenv("RESEND_API_KEY") or "").strip()
    if not key:
        return False
    payload = {
        "from": email_from(),
        "to": [to],
        "subject": subject,
        "html": html_body,
        "text": text_body,
        "reply_to": (os.getenv("TRIP_EMAIL_REPLY_TO") or "").strip() or DEFAULT_REPLY_TO,
        "headers": {
            "List-Unsubscribe": f"<{unsubscribe_url}>, <mailto:info@tripassembler.com?subject=unsubscribe>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    }
    response = await http_client.post(
        RESEND_ENDPOINT, json=payload, headers={"Authorization": f"Bearer {key}"}, timeout=10.0,
    )
    return 200 <= response.status_code < 300
