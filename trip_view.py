"""Trip page hero, day timeline, and MapLibre panel.

The day plan is rendered once. Morning, afternoon, and evening win. The
activities list is used only when those fields are empty, because on
curated trips it repeats them.
"""

import html
import json
import re

import city_guides
import trip_geo
import trip_photos
import page_dates
import trip_seo
import page_perf


_PERIODS = (
    ("Morning", "morning"),
    ("Late morning", "late_morning"),
    ("Afternoon", "afternoon"),
    ("Evening", "evening"),
)


def esc(value):
    return html.escape(str(value or ""), quote=True)


def _text(value):
    return " ".join(str(value or "").split())


def _attr(url):
    url = str(url or "").strip()
    if url.startswith("https://") or url.startswith("http://"):
        return esc(url)
    return ""


def day_plan_stops(day):
    """One ordered list of stops for a day. Never both periods and activities."""
    if not isinstance(day, dict):
        return []
    stops = []
    for label, key in _PERIODS:
        text = _text(day.get(key))
        if text:
            stops.append({"when": label, "text": text})
    if stops:
        return stops
    activities = day.get("activities") or []
    if isinstance(activities, str):
        activities = [activities]
    if not isinstance(activities, list):
        return []
    urls = day.get("activity_urls") if isinstance(day.get("activity_urls"), list) else []
    for index, activity in enumerate(activities):
        text = _text(activity)
        if not text:
            continue
        url = ""
        if index < len(urls):
            url = str(urls[index] or "").strip()
        stops.append({"when": "", "text": text, "info_url": url})
    return stops


def _place_name(label):
    return _text(str(label or "").split(",")[0])


def _known_places(assembly, records):
    """Specific places. The trip city itself is not one of them."""
    location = _text((assembly or {}).get("location"))
    city = location.split(",")[0].strip().casefold()
    found = []
    seen = set()

    def add(name, label, coords=None, image=None, kind="place"):
        name = _text(name)
        key = name.casefold()
        if len(name) < 3 or key == city or key in seen:
            return
        seen.add(key)
        found.append({
            "name": name,
            "label": _text(label) or name,
            "coords": coords,
            "image": image if isinstance(image, dict) else None,
            "kind": kind,
        })

    for record in records or []:
        if not isinstance(record, dict):
            continue
        add(_place_name(record.get("label")), record.get("label"), trip_geo.lat_lng(record), record.get("image"))
    for item in (assembly or {}).get("attractions") or []:
        if isinstance(item, dict):
            add(item.get("name"), item.get("name"), trip_geo.lat_lng(item), item.get("image"))
    for item in (assembly or {}).get("hotels") or []:
        if isinstance(item, dict):
            add(item.get("name"), item.get("name"), trip_geo.lat_lng(item), item.get("image"), kind="hotel")
    for day in (assembly or {}).get("itinerary") or []:
        if isinstance(day, dict) and day.get("wiki_title"):
            add(day.get("wiki_title"), day.get("wiki_title"), trip_geo.lat_lng(day), day.get("image"))
    return found


def _mention(text, name):
    if not name:
        return False
    return re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", text) is not None


def _match_place(text, places):
    """Earliest sight in the sentence. A hotel is used only when nothing else is named."""
    hits = []
    for place in places:
        found = re.search(rf"(?i)(?<!\w){re.escape(place['name'])}(?!\w)", text or "")
        if found:
            hits.append((found.start(), place))
    if not hits:
        return None
    sights = [hit for hit in hits if hit[1].get("kind") != "hotel"]
    pool = sights or hits
    pool.sort(key=lambda hit: hit[0])
    return pool[0][1]


def _description_copy(name, text):
    """The original stop sentence. Only the card title is shortened."""
    text = _text(text)
    if not text or text.casefold() == _text(name).casefold():
        return ""
    return text


# Words a stop heading must never end on, and words a heading may stop in front of.
HEADING_DANGLING = frozenset(
    "a an the of or and to with as than if when while until unless before after because so but "
    "that which who where whom whose for from by at in on into onto over under near about around "
    "is are was were be been it its your you their this these those not no only then too very "
    "per via can will have has do does just also like yet nor not both either neither "
    "they we he she them whatever whichever what how why".split()
)
HEADING_BOUNDARY = frozenset(
    "and or but then if when while until unless before after because since although though that "
    "which who where as only instead rather with without for from to at in on by into onto "
    "toward towards through across along near about around over under beside behind between "
    "once whenever".split()
)
# Weaker breaks, used only when no connecting word is in reach.
_CLAUSE_STARTERS = frozenset("you your we they it is are was were has have had can will would should does do not".split())
# "as soon as", "as far as", "as well as": never stop between the two halves.
_OPEN_PHRASE_END = frozenset("soon far well long much many early late such same".split())
# "if you need to", "want to": the "to" belongs to the verb before it.
_TAKES_INFINITIVE = frozenset("need needs want wants have has going able try tried ready used how like".split())
_HEADING_MAX_WORDS = 8
_HEADING_MAX_CHARS = 52
_HEADING_MIN_WORDS = 2
_ABBREVIATIONS = frozenset("st mt dr mr mrs ms jr sr vs no ft approx".split())
_CLAUSE_BREAK = re.compile(r"[,;:\u2013\u2014]|\s-\s")


def _first_sentence_of(text):
    """First sentence, without splitting on St. Paul or 8.30."""
    text = _text(text)
    start = 0
    for match in re.finditer(r"[.!?](?=\s|$)", text):
        head = text[start:match.start()]
        last = re.findall(r"[A-Za-z]+$", head)
        if last and last[0].lower() in _ABBREVIATIONS and match.group() == ".":
            continue
        return text[:match.start()].strip()
    return text


def _word_key(word):
    return re.sub(r"[^a-z']", "", word.lower())


_PARTICLE_ENDINGS = frozenset("in out up off back down over on".split())


def _heading_ok(words):
    if len(words) < _HEADING_MIN_WORDS and len(" ".join(words)) < 10:
        return False
    last = _word_key(words[-1])
    # "Check in", "Dinner in": a two-word phrase ending in a particle is whole.
    if len(words) == 2 and last in _PARTICLE_ENDINGS:
        return True
    return last not in HEADING_DANGLING


def _trim_dangling(words):
    while len(words) > 1 and _word_key(words[-1]) in HEADING_DANGLING:
        words = words[:-1]
    return words


def _short_clause(text):
    """Card title for a stop that names no known place.

    The whole first sentence when it is short. Otherwise the longest leading
    phrase that fits and ends at a clause break (comma, colon, dash) or just
    before a connecting word, so a title never stops on "a", "as", "than" and
    the like. The full sentence stays in the card text.
    """
    text = _text(text)
    sentence = _first_sentence_of(text).rstrip(" ,;:-\u2013\u2014")
    words = sentence.split()
    if not words:
        return text[:_HEADING_MAX_CHARS]
    if len(words) <= _HEADING_MAX_WORDS and len(sentence) <= _HEADING_MAX_CHARS:
        return sentence
    limit_words = words[:_HEADING_MAX_WORDS + 1]

    def fits(count):
        return count <= _HEADING_MAX_WORDS and len(" ".join(words[:count])) <= _HEADING_MAX_CHARS

    # 1. A comma, semicolon, colon or dash right after the phrase.
    best = 0
    for count in range(1, len(limit_words) + 1):
        if not fits(count):
            break
        if _CLAUSE_BREAK.search(words[count - 1][-1:]) and _heading_ok(
            [words[count - 1].rstrip(",;:")] if count == 1 else words[:count - 1] + [words[count - 1].rstrip(",;:")]
        ):
            best = count
    if best:
        return " ".join(words[:best]).rstrip(" ,;:-\u2013\u2014")
    # 2. Just before a connecting word, when the phrase before it can stand alone.
    #    Failing that, just before a verb or pronoun that starts a new clause.
    for connectors in (HEADING_BOUNDARY, _CLAUSE_STARTERS):
        best = 0
        for count in range(1, len(limit_words)):
            if not fits(count):
                break
            if (
                _word_key(words[count]) in connectors
                and _heading_ok(words[:count])
                and not (_word_key(words[count]) in {"as", "that"} and _word_key(words[count - 1]) in _OPEN_PHRASE_END)
                and not (_word_key(words[count]) == "to" and _word_key(words[count - 1]) in _TAKES_INFINITIVE)
            ):
                best = count
        if best:
            return " ".join(words[:best]).rstrip(" ,;:-\u2013\u2014")
    # 3. No break in reach: what fits, minus any trailing connecting words.
    count = 0
    while count < len(words) and fits(count + 1):
        count += 1
    kept = _trim_dangling(words[:max(count, 1)])
    return " ".join(kept).rstrip(" ,;:-\u2013\u2014") or text[:_HEADING_MAX_CHARS]


# Itinerary lines that are instructions, meals, or transit, not a place.
_ACTIVITY_OPENER = re.compile(
    r"(?ix)^(?:"
    r"cook|take|walk|eat|use|return|explore|buy|enjoy|visit|see|"
    r"head|go|get|catch|ride|board|leave|arrive|spend|have|try|grab|"
    r"pick\s+up|drop\s+off|continue|make|do|start|finish|"
    r"shop|browse|wander|stroll|hike|climb|swim|drive|fly|travel|"
    r"shuttle|unpack|pack|rest|relax|"
    r"check(?:\s+in|\s+out)|"
    r"dinner|dining|lunch|breakfast|brunch|supper|"
    r"back(?:\s+(?:in|to|at))?"
    r")\b"
)
_NOT_A_PLACE = re.compile(
    r"(?ix)("
    r"\bfrom\b.+\bto\b"
    r"|\bafter\s+dark\b"
    r"|\bby\s+late\b"
    r"|\beaten\b"
    r"|\bin\s+the\s+fridge\b"
    r"|\bfor\s+(?:dinner|lunch|breakfast|fruit|the\s+free)\b"
    r"|\btrain\s+to\b"
    r"|\bbus\s+to\b"
    r")"
)


def is_mappable_place(name, text=""):
    """True when a Maps search for this stop would land on a real place.

    Activity lines such as 'Cook dinner' or 'Back in Osaka by late afternoon'
    are not places. A known sight still uses its own label, not this check.
    """
    label = _text(name)
    if len(label) < 2:
        return False
    if trip_geo.is_generic_hotel_stop(name, text):
        return False
    if _ACTIVITY_OPENER.search(label) or _NOT_A_PLACE.search(label):
        return False
    return True


def _maps_href(label, encode_place):
    label = _text(label)
    if not is_mappable_place(label):
        return ""
    query = encode_place(label)
    if not query:
        return ""
    return "https://www.google.com/maps/search/?api=1&query=" + query


def _candidate_photos(stop, day, place):
    photos = []
    if place and place.get("image"):
        photos.append(place["image"])
    if isinstance(day, dict) and isinstance(day.get("image"), dict):
        title = _text(day.get("wiki_title") or (day.get("image") or {}).get("title"))
        if title and _mention(stop["text"], title):
            photos.append(day["image"])
    return photos


def _photo_for(stop, day, place, city):
    """Venue hook, then a good existing photo, then Unsplash, then nothing."""
    hooked = trip_photos.venue_photo({
        "name": stop.get("name") or "",
        "text": stop.get("text") or "",
        "lat": (stop.get("coords") or (None, None))[0],
        "lng": (stop.get("coords") or (None, None))[1],
    })
    if trip_photos.usable_photo(hooked):
        return hooked
    for image in _candidate_photos(stop, day, place):
        if trip_photos.usable_photo(image):
            return image
    # Only search for stops we could place on the map. Sentences such as
    # "Back to the hotel" are not places, and each search spends the
    # Unsplash hourly limit.
    if not stop.get("coords"):
        return None
    query = ", ".join(bit for bit in (stop.get("name"), city) if bit)
    photo = trip_photos.search_photo(query, reserve=trip_photos.STOP_RESERVE)
    if trip_photos.usable_photo(photo):
        return photo
    return None


def _img(photo, alt, eager=False):
    src = _attr(photo.get("src"))
    if not src:
        return ""
    try:
        width = int(photo.get("width") or 1200)
        height = int(photo.get("height") or 800)
    except (TypeError, ValueError):
        width, height = 1200, 800
    width = max(400, min(width, 2400))
    height = max(200, min(height, 1800))
    loading = "eager" if eager else "lazy"
    priority = ' fetchpriority="high"' if eager else ""
    srcset_html = ""
    raw_src = html.unescape(src)
    if "images.unsplash.com" in raw_src:
        srcset = page_perf.unsplash_srcset(raw_src, (480, 640, 824, 1280, 1600), height=height, base_width=width)
        if srcset:
            display = raw_src
            if eager:
                display = page_perf.unsplash_url(raw_src, 824)
            src = _attr(display)
            srcset_html = (
                f' srcset="{html.escape(srcset, quote=True)}" sizes="100vw"'
            )
    return (
        f'<img src="{src}"{srcset_html} width="{width}" height="{height}" alt="{esc(alt)}" '
        f'loading="{loading}" decoding="async"{priority} '
        f'onerror="this.parentNode.classList.add(\'no-photo\');this.remove()">'
    )


def _credit(photo):
    credit = trip_photos.attribution_html(photo, esc)
    if not credit:
        return ""
    return f'<p class="photo-credit">{credit}</p>'


def _stop_html(stop, seq, encode_place):
    photo = stop.get("photo")
    name = stop.get("name") or "Stop"
    when = stop.get("when") or ""
    when_html = f'<span class="when-chip">{esc(when)}</span>' if when else ""
    description = _description_copy(name, stop.get("text") or "")
    desc_html = f'<p>{esc(description)}</p>' if description else ""
    info = _attr(stop.get("info_url"))
    info_html = ""
    if info:
        info_html = f'<a class="info-link" href="{info}">Info</a>'
    maps = _maps_href(stop.get("maps_label"), encode_place)
    maps_html = ""
    if maps:
        maps_html = f'<a class="maps-link" href="{esc(maps)}" aria-label="Open in Maps">Open Maps</a>'
    heart = (
        '<button type="button" class="stop-heart" data-action="save" data-heart="1" '
        'aria-label="Save this trip">♡</button>'
    )
    if photo:
        media = (
            f'<div class="stop-photo">{_img(photo, name)}'
            f'<div class="photo-shade"></div>'
            f'<div class="photo-chips">{when_html}</div>'
            f'{_credit(photo)}</div>'
        )
    else:
        media = f'<div class="stop-photo no-photo"><div class="photo-chips">{when_html}</div></div>'
    return (
        f'<li class="stop" id="stop-{seq}">'
        f'<span class="pin" aria-hidden="true">{seq}</span>'
        f'<article class="stop-card{" is-plain" if not photo else ""}">{media}'
        f'<div class="stop-copy"><div class="stop-title-row"><h3>{esc(name)}</h3>{heart}</div>'
        f'{desc_html}<div class="stop-links">{maps_html}{info_html}</div></div>'
        f'</article></li>'
    )


def _leg_html(label):
    return f'<li class="leg"><span class="leg-chip">{esc(label)}</span></li>'


def _lookup_geocode(assembly, *names):
    data = (assembly or {}).get("_geocodes") or {}
    for name in names:
        key = _text(name).casefold()
        if not key:
            continue
        hit = data.get(key)
        pair = trip_geo.lat_lng(hit) if isinstance(hit, dict) else None
        if pair:
            return pair
    return None


_HOTEL_NOISE = {
    "hotel", "the", "a", "an", "inn", "ryokan", "resort", "and", "at", "by",
}


def _hotel_phrase(hotel, city):
    """The part of a hotel name a day might actually write, such as 'Aman' or 'Hiiragiya'."""
    name = _text((hotel or {}).get("name"))
    noise = set(_HOTEL_NOISE)
    if city:
        noise.add(city.casefold())
    words = [word for word in name.split() if word.casefold() not in noise]
    return " ".join(words)


def _hotel_mentioned(text, hotel, city):
    name = _text((hotel or {}).get("name"))
    if name and _mention(text, name):
        return True
    phrase = _hotel_phrase(hotel, city)
    return bool(phrase) and len(phrase) >= 4 and _mention(text, phrase)


def _hotel_pair(hotel):
    """Coordinates only when we trust them.

    A lat/lng that came with the trip is trusted. A geocode of the hotel's
    own name is trusted only when the caller has already decided this is
    the one hotel for the day.
    """
    pair = trip_geo.lat_lng(hotel)
    if not pair:
        return None
    source = (hotel or {}).get("_coord_source") or "given"
    return pair, source


def _day_home(stops, assembly, city):
    """The single hotel pin for a day, or None when that would be a guess.

    Vague lines such as 'Back to the hotel' do not choose among several hotels.
    A geocoded hotel is used only when the day names that one hotel.
    """
    hotels = [hotel for hotel in (assembly or {}).get("hotels") or [] if isinstance(hotel, dict)]
    if not hotels:
        return None
    blob = " ".join(_text(stop.get("text")) for stop in stops)
    named = [hotel for hotel in hotels if _hotel_mentioned(blob, hotel, city)]
    if len(named) == 1:
        resolved = _hotel_pair(named[0])
        return resolved[0] if resolved else None
    if len(named) > 1:
        return None
    if len(hotels) == 1:
        resolved = _hotel_pair(hotels[0])
        return resolved[0] if resolved else None
    primary = _hotel_pair(hotels[0])
    if primary and primary[1] == "given":
        return primary[0]
    return None


def _finalize_day_hotels(stops, assembly, city):
    """At most one home pin, and none when the hotel is not clear.

    A stop that already has a sight keeps that sight. 'Back to the hotel'
    can take the home pin. A sentence that only mentioned a hotel name does not.
    """
    pair = _day_home(stops, assembly, city)
    target = None
    if pair:
        for stop in stops:
            if not trip_geo.is_generic_hotel_stop(stop.get("name"), stop.get("text")):
                continue
            if stop.get("coords") and not stop.get("hotel_coords_only"):
                continue
            target = stop
            break
    for stop in stops:
        if stop is target:
            stop["hotel"] = True
            stop["coords"] = pair
            continue
        stop["hotel"] = False
        if stop.get("hotel_coords_only"):
            stop["coords"] = None


def _build_stop(raw, day, places, city, assembly):
    place = _match_place(raw["text"], places)
    # The card shows the place name. The Maps link keeps the full label.
    # The description stays the original sentence, edited nowhere.
    hotel_coords_only = False
    if place and place.get("kind") != "hotel":
        name = place["name"]
        maps_label = place["label"]
        coords = place.get("coords")
    elif place and place.get("kind") == "hotel":
        name = place["name"]
        maps_label = place["label"]
        coords = None
        hotel_coords_only = True
    else:
        name = _short_clause(raw["text"])
        # Only link a Maps search when the title itself is a place, not
        # a sentence such as "Cook dinner".
        maps_label = name if is_mappable_place(name, raw["text"]) else ""
        coords = None
    if coords is None and not hotel_coords_only and isinstance(day, dict):
        title = _text(day.get("wiki_title"))
        if title and _mention(raw["text"], title):
            coords = trip_geo.lat_lng(day)
    if (
        coords is None
        and not hotel_coords_only
        and not trip_geo.is_generic_hotel_stop(name, raw["text"])
    ):
        coords = _lookup_geocode(assembly, name, maps_label, f"{name}, {city}" if city else "")
    stop = {
        "when": raw.get("when") or "",
        "text": raw["text"],
        "name": name,
        "maps_label": maps_label,
        "coords": coords,
        "hotel": False,
        "hotel_coords_only": hotel_coords_only,
        "info_url": raw.get("info_url") or "",
    }
    stop["photo"] = _photo_for(stop, day, place, city)
    return stop


def _route_start(records, assembly_bits):
    if not records:
        return None
    first = records[0]
    if not isinstance(first, dict):
        return None
    label = _text(first.get("label"))
    if not label:
        return None
    blob = " ".join(assembly_bits)
    if _mention(blob, _place_name(label)) or _mention(blob, label):
        return None
    return {
        "when": "Start",
        "text": label,
        "name": _place_name(label),
        "maps_label": label,
        "coords": trip_geo.lat_lng(first),
        "hotel": False,
        "info_url": "",
        "photo": first.get("image") if trip_photos.usable_photo(first.get("image")) else None,
    }


def day_fold_html(section_id, kicker, title_html, summary_html, body_html, is_open=False):
    """One day as a <details> fold. Every word stays in the HTML for crawlers
    and print; only the display is collapsed. The heading lives in <summary>."""
    return (
        f'<section class="day" id="{section_id}">'
        f'<details class="day-fold"{" open" if is_open else ""}>'
        f'<summary class="day-head"><span class="day-kicker">{kicker}</span>'
        f'<h2>{title_html}</h2>{summary_html}<span class="day-chevron" aria-hidden="true"></span></summary>'
        f'<div class="day-body">{body_html}</div></details></section>'
    )


_DAY_SCRIPT = r"""
<script id="day-fold-script">
(function () {
  var days = [].slice.call(document.querySelectorAll("details.day-fold"));
  if (!days.length) return;
  var tools = document.querySelector(".day-tools");
  var button = document.querySelector("[data-day-toggle]");
  function sync() {
    if (!button) return;
    var all = days.every(function (d) { return d.open; });
    button.textContent = all ? "Collapse all" : "Expand all";
    button.setAttribute("aria-expanded", all ? "true" : "false");
  }
  if (button) {
    if (tools) tools.hidden = false;
    button.addEventListener("click", function () {
      var all = days.every(function (d) { return d.open; });
      days.forEach(function (d) { d.open = !all; });
      sync();
    });
    days.forEach(function (d) { d.addEventListener("toggle", sync); });
    sync();
  }
  function openFor(hash) {
    if (!hash || hash.length < 2) return;
    var target = null;
    try { target = document.getElementById(decodeURIComponent(hash.slice(1))); } catch (e) { return; }
    var fold = target && target.closest ? target.closest("details.day-fold") : null;
    if (fold) fold.open = true;
  }
  document.addEventListener("click", function (event) {
    var link = event.target && event.target.closest ? event.target.closest('a[href^="#"]') : null;
    if (link) openFor(link.getAttribute("href"));
  });
  window.addEventListener("hashchange", function () { openFor(location.hash); });
  openFor(location.hash);
  var before = [];
  window.addEventListener("beforeprint", function () {
    before = days.map(function (d) { return d.open; });
    days.forEach(function (d) { d.open = true; });
  });
  window.addEventListener("afterprint", function () {
    days.forEach(function (d, i) { d.open = before[i]; });
    sync();
  });
})();
</script>
"""


def day_tools_html():
    """Expand all / Collapse all. Hidden until the script that drives it runs."""
    return (
        '<div class="day-tools" hidden>'
        '<button type="button" class="day-toggle" data-day-toggle aria-expanded="false">Expand all</button>'
        "</div>"
    )


def _render_section(number, title, summary, tip, built, seq, estimator, encode_place, points, is_open=False):
    items = []
    previous = None
    any_leg = False
    day_number = number if isinstance(number, int) else None
    for stop in built:
        if previous is not None:
            leg = estimator.measure(previous.get("coords"), stop.get("coords"))
            if leg and leg.get("label"):
                items.append(_leg_html(leg["label"]))
                any_leg = True
        seq += 1
        stop["n"] = seq
        stop["day"] = day_number
        coords = stop.get("coords")
        if coords:
            points.append({
                "n": seq,
                "label": stop.get("maps_label") or stop.get("name") or "",
                "lat": coords[0],
                "lng": coords[1],
                "day": day_number,
                "hotel": bool(stop.get("hotel")),
            })
        if stop.get("photo") and stop["photo"].get("provider") == "unsplash":
            trip_photos.trigger_download(stop["photo"])
        items.append(_stop_html(stop, seq, encode_place))
        previous = stop
    tip_html = ""
    if tip:
        tip_html = (
            '<div class="day-note"><span class="note-mark" aria-hidden="true">✦</span>'
            f'<p><strong>Local note.</strong> {esc(tip)}</p></div>'
        )
    summary_html = f'<span class="day-sub">{esc(summary)}</span>' if summary else ""
    if isinstance(number, int):
        kicker = f"Day {number}"
        section_id = f"day{number}"
    else:
        kicker = "Route"
        section_id = "route-stops"
    section = day_fold_html(
        section_id, kicker, esc(title), summary_html,
        f'<ol class="day-stops">{"".join(items)}</ol>{tip_html}', is_open,
    )
    return section, seq, any_leg


def _record_stop(record):
    label = _text(record.get("label"))
    image = record.get("image") if trip_photos.usable_photo(record.get("image")) else None
    return {
        "when": "",
        "text": label,
        "name": _place_name(label) or label,
        "maps_label": label,
        "coords": trip_geo.lat_lng(record),
        "hotel": False,
        "info_url": "",
        "photo": image,
    }


def geocode_queries(assembly, records):
    """Names worth sending to a geocoder. Generic hotel lines are left out.

    Each item is the query string. The destination is appended when the
    name does not already contain it, so 'Kiyomizu-dera' is asked as
    'Kiyomizu-dera, Kyoto, Japan'.
    """
    location = _text((assembly or {}).get("location"))
    places = _known_places(assembly, records)
    city = location.split(",")[0].strip()
    queries = []
    seen = set()

    def add(name):
        name = _text(name)
        if not name or len(name) > 80 or name.count(" ") > 12:
            return
        if trip_geo.is_generic_hotel_stop(name):
            return
        query = name
        if location and location.casefold() not in name.casefold():
            query = f"{name}, {location}"
        key = query.casefold()
        if key in seen:
            return
        seen.add(key)
        queries.append(query)

    for hotel in (assembly or {}).get("hotels") or []:
        if isinstance(hotel, dict) and not trip_geo.lat_lng(hotel):
            add(hotel.get("name"))
    for record in records or []:
        if isinstance(record, dict) and not trip_geo.lat_lng(record):
            add(_place_name(record.get("label")) or record.get("label"))
    days = (assembly or {}).get("itinerary") if isinstance(assembly, dict) else None
    for day in days or []:
        if not isinstance(day, dict):
            continue
        for raw in day_plan_stops(day):
            place = _match_place(raw["text"], places)
            if place and place.get("coords"):
                continue
            name = place["name"] if place else _short_clause(raw["text"])
            if place and place.get("kind") != "hotel" and trip_geo.is_generic_hotel_stop(name, raw["text"]):
                continue
            if trip_geo.is_generic_hotel_stop(name, raw["text"]) and not place:
                continue
            if not place and not is_mappable_place(name, raw["text"]):
                continue
            add(name)
    return queries[:24]


def timeline_html(assembly, records, encode_place, estimator=None):
    """Day sections plus the map points that use the same stop numbers.

    Each plan line appears once. Legs only when both ends have coordinates.
    Route stops the day text never names are still listed, in route order,
    so the arrival airport or the From city stays first.
    """
    estimator = estimator or trip_geo.LegEstimator()
    points = []
    days = assembly.get("itinerary") if isinstance(assembly, dict) else None
    if not isinstance(days, list):
        days = []
    places = _known_places(assembly, records)
    city = _text((assembly or {}).get("location")).split(",")[0].strip()
    parts = []
    seq = 0
    any_leg = False
    shown = set()
    for index, day in enumerate(days):
        if not isinstance(day, dict):
            continue
        number = day.get("day") or (index + 1)
        try:
            number = int(number)
        except (TypeError, ValueError):
            number = index + 1
        raw_stops = day_plan_stops(day)
        built = []
        if index == 0:
            blob = [item["text"] for item in raw_stops]
            blob.append(_text(day.get("title")))
            start = _route_start(records, blob)
            if start:
                if not start.get("coords"):
                    start["coords"] = _lookup_geocode(assembly, start.get("name"), start.get("maps_label"))
                built.append(start)
                shown.add(start["maps_label"].casefold())
        for raw in raw_stops:
            stop = _build_stop(raw, day, places, city, assembly)
            built.append(stop)
            shown.add(_text(stop.get("maps_label")).casefold())
        if not built:
            continue
        _finalize_day_hotels(built, assembly, city)
        title = _text(day.get("title")) or f"Day {number}"
        section, seq, leg = _render_section(
            number, title, _text(day.get("description")), _text(day.get("tips")),
            built, seq, estimator, encode_place, points, is_open=not parts,
        )
        parts.append(section)
        any_leg = any_leg or leg
    missing = []
    for record in records or []:
        if not isinstance(record, dict):
            continue
        label = _text(record.get("label"))
        if not label or label.casefold() in shown:
            continue
        if any(_mention(label, name) or _mention(name, _place_name(label)) for name in shown):
            continue
        item = _record_stop(record)
        if not item.get("coords"):
            item["coords"] = _lookup_geocode(assembly, item.get("name"), item.get("maps_label"))
        missing.append(item)
        shown.add(label.casefold())
    if missing:
        if parts:
            # Keep route order on the last day without a second copy of the plan.
            section, seq, leg = _render_section(
                "route", "Also on the route", "", "", missing, seq, estimator, encode_place, points,
            )
        else:
            section, seq, leg = _render_section(
                1, "Route", "", "", missing, seq, estimator, encode_place, points, is_open=True,
            )
        parts.append(section)
        any_leg = any_leg or leg
    note = ""
    if any_leg:
        note = (
            '<p class="leg-note">Walk times are approximate: straight-line distance × 1.3, '
            'at 4.8 km/h. A routing service can replace that estimate.</p>'
        )
    tools = day_tools_html() if len(parts) > 1 else ""
    return tools + "".join(parts) + note + (_DAY_SCRIPT if parts else ""), points


def _first_sentence(text, limit=96):
    text = _text(text)
    if not text:
        return ""
    sentence = re.split(r"(?<=[.!?])\s+", text)[0].strip()
    sentence = sentence.rstrip(".")
    if len(sentence) > limit:
        sentence = sentence[:limit].rsplit(" ", 1)[0]
    return sentence


def _weather_chip(assembly):
    weather = assembly.get("weather") if isinstance(assembly, dict) else None
    if not isinstance(weather, dict):
        return ""
    summary = _text(weather.get("summary") or weather.get("label"))
    if not summary:
        return ""
    return f'<span class="hero-chip">{esc(summary)}</span>'


def _best_chip(assembly):
    text = _first_sentence((assembly or {}).get("best_time"), 88)
    if not text:
        return ""
    return f'<span class="hero-chip">Best: {esc(text)}</span>'


def _arrival_chip(assembly, route):
    route = route or {}
    airport = route.get("airport") or {}
    code = _text(airport.get("code"))
    mode = route.get("mode") or ""
    origin = _text(route.get("origin"))
    if mode == "drive" and origin:
        return f'<span class="hero-chip">Drive from {esc(origin)}</span>'
    if code and mode != "drive":
        return f'<span class="hero-chip">Fly into {esc(code)}</span>'
    return ""


def _golden_chip(assembly, points):
    when = trip_geo.trip_date(assembly)
    if when is None or not points:
        return ""
    lats = [point["lat"] for point in points]
    lngs = [point["lng"] for point in points]
    label = trip_geo.golden_hour_label(sum(lats) / len(lats), sum(lngs) / len(lngs), when)
    if not label:
        return ""
    return f'<span class="hero-chip">{esc(label)}</span>'


def curated_hero(assembly, slug=""):
    """The hand-picked Unsplash photo for this trip or its city, or None.

    A search for "Kyoto, Japan" can return a Mt Fuji shot, so a verified
    pick from city_guides wins whenever the city has one.
    """
    assembly = assembly or {}
    slug = _text(slug or assembly.get("slug"))
    location = _text(assembly.get("location"))
    if not slug and not location:
        return None
    token = trip_seo.destination_token(slug, location)
    item = city_guides.trip_photo(slug, token) if (slug or token) else None
    if not item:
        return None
    return trip_photos.curated_photo(
        item,
        city_guides.photo_src(item, width=1600),
        city_guides.photographer_url(item),
        city_guides.unsplash_url(),
    )


def _hero_photo(assembly, records, slug=""):
    curated = curated_hero(assembly, slug)
    if curated:
        trip_photos.trigger_download(curated)
        return curated
    if trip_photos.access_key():
        photo = trip_photos.search_photo(_text((assembly or {}).get("location")))
        if trip_photos.usable_photo(photo):
            trip_photos.trigger_download(photo)
            return photo
    ordered = []
    card = (assembly or {}).get("card_image")
    if isinstance(card, dict):
        ordered.append(card)
    for day in (assembly or {}).get("itinerary") or []:
        if isinstance(day, dict) and isinstance(day.get("image"), dict):
            ordered.append(day["image"])
    for record in records or []:
        if isinstance(record, dict) and isinstance(record.get("image"), dict):
            ordered.append(record["image"])
    for image in ordered:
        if trip_photos.usable_photo(image):
            return image
    return None


_STYLE_LINE = {
    "one_base": "One base",
    "several_stops": "Several stops",
    "road_trip_home": "Road trip from home",
}


def _planned_as_html(assembly):
    """'Planned as: Several stops · Change' when a style was chosen or inferred."""
    assembly = assembly if isinstance(assembly, dict) else {}
    raw = assembly.get("trip_style")
    if isinstance(raw, dict):
        raw = raw.get("choice") or raw.get("style") or ""
    style = str(raw or "").strip()
    if style not in _STYLE_LINE:
        return ""
    if style == "road_trip_home":
        origin = ""
        block = assembly.get("getting_there") if isinstance(assembly.get("getting_there"), dict) else {}
        origin = str(block.get("origin") or assembly.get("origin") or "").strip()
        if len(origin) < 2:
            return ""
    other = "several_stops" if style == "one_base" else "one_base"
    location = _text(assembly.get("location"))
    pairs = []
    if location:
        pairs.append(("where", location))
    pairs.append(("trip_style", other))
    from urllib.parse import urlencode
    href = "/?" + urlencode(pairs) + "#plan"
    return (
        f'<p class="planned-as">Planned as: {esc(_STYLE_LINE[style])} · '
        f'<a href="{esc(href)}">Change</a></p>'
    )


def hero_html(assembly, records, route, points, crumbs="", slug="", updated="", created=""):
    title = _text((assembly or {}).get("title")) or "Your trip"
    summary = _text((assembly or {}).get("summary"))
    location = _text((assembly or {}).get("location"))
    nights = (assembly or {}).get("length_label") or ""
    if not nights and (assembly or {}).get("nights"):
        nights = trip_seo.plural((assembly or {}).get("nights"), "night")
    kicker = " · ".join(bit for bit in (_text(nights), location) if bit)
    photo = _hero_photo(assembly, records, slug)
    chips = "".join((
        _weather_chip(assembly),
        _best_chip(assembly),
        _golden_chip(assembly, points),
        _arrival_chip(assembly, route),
    ))
    chip_row = f'<div class="hero-chips">{chips}</div>' if chips else ""
    summary_html = f'<p class="hero-summary">{esc(summary)}</p>' if summary else ""
    kicker_html = f'<p class="hero-kicker">{esc(kicker)}</p>' if kicker else ""
    location_html = ""
    if location:
        location_html = f'<p class="trip-location"><strong>Location:</strong> {esc(location)}</p>'
    created_html = page_dates.created_line(created, css="hero-updated") if created else ""
    planned_html = _planned_as_html(assembly)
    if photo:
        media = _img(photo, title or location or "Trip", eager=True)
        credit = _credit(photo)
        return (
            f'<section class="trip-hero has-photo">{media}'
            f'<div class="hero-shade"></div><div class="hero-copy">{crumbs}{kicker_html}'
            f'<h1 class="trip-title">{esc(title)}</h1>{created_html}{planned_html}{summary_html}{chip_row}{location_html}</div>'
            f'{credit}</section>'
        )
    return (
        f'<section class="trip-hero no-photo"><div class="hero-copy">{crumbs}{kicker_html}'
        f'<h1 class="trip-title">{esc(title)}</h1>{created_html}{planned_html}{summary_html}{chip_row}{location_html}</div></section>'
    )


def _budget_text(assembly):
    budget = assembly.get("budget") if isinstance(assembly.get("budget"), dict) else {}
    lodging = _text(budget.get("lodging_per_night") or assembly.get("budget_lodging"))
    daily = _text(budget.get("per_day_total") or assembly.get("budget_daily"))
    return " · ".join(bit for bit in (
        f"{lodging} lodging" if lodging else "",
        f"{daily} per day" if daily else "",
    ) if bit)


def _length_text(assembly):
    length = _text(assembly.get("length_label"))
    if not length and assembly.get("nights"):
        length = trip_seo.plural(assembly.get("nights"), "night")
    return length


def glance_items(assembly):
    """(label, text) pairs for the Overview. Each fact appears once, in full.

    The ground transfer lives in the Getting there card and the summary in
    the hero, so neither is repeated here."""
    assembly = assembly or {}
    return [
        ("Who it's for", _text(assembly.get("who"))),
        ("Best time", _text(assembly.get("best_time"))),
        ("Suggested length", _length_text(assembly)),
        ("Budget", _budget_text(assembly)),
    ]


def overview_markup(items, built_html=""):
    """The one Overview card. `items` are (label, already-escaped html) pairs.

    The hero already shows the summary, so it is not repeated here."""
    cards = "".join(
        f'<div class="glance"><p class="glance-label">{esc(label)}</p>'
        f'<p class="glance-value">{value}</p></div>'
        for label, value in items if str(value or "").strip()
    )
    grid = f'<div class="glance-grid">{cards}</div>' if cards else ""
    built = ""
    if str(built_html or "").strip():
        built = (
            '<p class="overview-built"><span class="glance-label">Built around</span> '
            f"{built_html}</p>"
        )
    return (
        '<div id="overview"><div class="card overview-card"><h2>Overview</h2>'
        f"{grid}{built}</div></div>"
    )


def constraints_text(assembly):
    raw = (assembly or {}).get("constraints") or []
    if isinstance(raw, str):
        raw = [raw]
    elif not isinstance(raw, list):
        raw = []
    items = [_text(item) for item in raw if _text(item)]
    glue = "; " if any("," in item for item in items) else ", "
    return glue.join(items)


def overview_html(assembly, route=None):
    items = [(label, esc(value)) for label, value in glance_items(assembly)]
    return overview_markup(items, esc(constraints_text(assembly)))


def _tip_items(assembly):
    out = []
    for item in (assembly or {}).get("tips") or []:
        text = item if isinstance(item, str) else ""
        if isinstance(item, dict):
            text = item.get("text") or item.get("tip") or ""
        text = _text(text)
        if text:
            out.append(text)
    return out


def _has_tips_costs(assembly):
    return bool(_tip_items(assembly) or _text((assembly or {}).get("budget_notes")))


def tips_costs_html(assembly):
    """One card for practical tips and budget notes."""
    tips = _tip_items(assembly)
    notes = _text((assembly or {}).get("budget_notes"))
    if not (tips or notes):
        return ""
    parts = ['<div class="card" id="tips"><h2>Tips &amp; costs</h2>']
    if tips:
        parts.append("<ul>" + "".join(f"<li>{esc(tip)}</li>" for tip in tips) + "</ul>")
    if notes:
        parts.append(("<h3>Costs</h3>" if tips else "") + f"<p>{esc(notes)}</p>")
    parts.append("</div>")
    return "".join(parts)


def stays_html(assembly, hotels_html):
    """One card: the neighborhoods to stay in, then the properties."""
    areas = []
    for item in (assembly or {}).get("neighborhoods") or []:
        if isinstance(item, dict) and _text(item.get("name")):
            why = _text(item.get("why"))
            tail = f" {esc(why)}" if why else ""
            areas.append(f"<p><strong>{esc(_text(item.get('name')))}.</strong>{tail}</p>")
    hotels_html = hotels_html or ""
    if not (areas or hotels_html.strip()):
        return ""
    body = ""
    if areas:
        body += "<h3>Best neighborhoods</h3>" + "".join(areas)
        if hotels_html.strip():
            body += "<h3>Recommended stays</h3>"
    return f'<div class="card" id="stays"><h2>Where to stay</h2>{body}{hotels_html}</div>'


def _plan_href(location):
    from urllib.parse import urlencode
    location = _text(location)
    if not location:
        return ""
    return "/?" + urlencode({"where": location}) + "#plan"


def nav_html(assembly, actions_html):
    days = assembly.get("itinerary") if isinstance(assembly, dict) else None
    if not isinstance(days, list):
        days = []
    tabs = ['<a class="day-tab" href="#overview">Overview</a>']
    seen = set()
    for index, day in enumerate(days):
        if not isinstance(day, dict):
            continue
        number = day.get("day") or (index + 1)
        try:
            number = int(number)
        except (TypeError, ValueError):
            number = index + 1
        if number in seen:
            continue
        seen.add(number)
        tabs.append(f'<a class="day-tab" href="#day{number}">Day {number}</a>')
    if (assembly or {}).get("hotels") or (assembly or {}).get("neighborhoods"):
        tabs.append('<a class="day-tab" href="#stays">Stays</a>')
    if isinstance((assembly or {}).get("getting_there"), dict):
        tabs.append('<a class="day-tab" href="#getting-there">Getting there</a>')
    elif _text((assembly or {}).get("transport")):
        tabs.append('<a class="day-tab" href="#getting-around">Getting around</a>')
    if _has_tips_costs(assembly):
        tabs.append('<a class="day-tab" href="#tips" aria-label="Tips and costs">Tips</a>')
    mine = _plan_href((assembly or {}).get("location"))
    mine_html = f'<a class="make-mine" href="{esc(mine)}" aria-label="Make it mine">Make mine</a>' if mine else ""
    return (
        '<div class="trip-nav"><div class="trip-nav-inner">'
        f'<div class="trip-tabs">{"".join(tabs)}</div>'
        f'<div class="trip-nav-tools">{actions_html}{mine_html}</div>'
        "</div></div>"
    )


_MAP_CSS_HREF = "/vendor/maplibre-gl/maplibre-gl.css"
_MAP_JS_HREF = "/vendor/maplibre-gl/maplibre-gl.js"

_MAP_LOADER = r"""
<script id="trip-map-loader">
(function () {
  var started = false;
  function ready(fn) {
    if (window.maplibregl) { fn(); return; }
    window.__taMapLibreWait = window.__taMapLibreWait || [];
    window.__taMapLibreWait.push(fn);
    if (window.__taMapLibreLoading) return;
    window.__taMapLibreLoading = true;
    var link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = "/vendor/maplibre-gl/maplibre-gl.css";
    document.head.appendChild(link);
    var script = document.createElement("script");
    script.src = "/vendor/maplibre-gl/maplibre-gl.js";
    script.async = true;
    script.onload = function () {
      var wait = window.__taMapLibreWait || [];
      window.__taMapLibreWait = [];
      window.__taMapLibreLoading = false;
      wait.forEach(function (cb) { try { cb(); } catch (e) {} });
    };
    document.head.appendChild(script);
  }
  function start() {
    if (started) return;
    started = true;
    ready(function () {
      if (typeof window.__taInitTripMap === "function") window.__taInitTripMap();
    });
  }
  function watch(el) {
    if (!el) return;
    if ("IntersectionObserver" in window) {
      var io = new IntersectionObserver(function (entries) {
        if (entries.some(function (e) { return e.isIntersecting; })) {
          io.disconnect();
          start();
        }
      }, { rootMargin: "240px" });
      io.observe(el);
    }
  }
  function arm() {
    watch(document.querySelector(".trip-map"));
    watch(document.getElementById("map-sheet"));
    if (!("IntersectionObserver" in window)) start();
  }
  var sheet = document.getElementById("map-sheet");
  var toggle = document.getElementById("sheet-toggle");
  if (sheet && toggle) {
    toggle.addEventListener("click", function () {
      var open = sheet.classList.toggle("is-open");
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      start();
      if (typeof window.__taResizeTripMaps === "function") window.__taResizeTripMaps();
    });
  }
  function startWhenIdle() {
    var hero = document.querySelector('img[fetchpriority="high"]');
    function go() {
      if ("requestIdleCallback" in window) requestIdleCallback(arm, { timeout: 2000 });
      else setTimeout(arm, 1);
    }
    if (hero && !hero.complete) hero.addEventListener("load", go, { once: true });
    else go();
  }
  if (document.readyState === "complete") startWhenIdle();
  else window.addEventListener("load", startWhenIdle);
})();
</script>
"""

_MAP_SCRIPT = r"""
<script id="trip-map-script">
window.__taInitTripMap = function () {
  if (window.__taTripMapStarted) return;
  var dataEl = document.getElementById("trip-map-data");
  if (!dataEl || typeof maplibregl === "undefined") return;
  var data;
  try { data = JSON.parse(dataEl.textContent || ""); }
  catch (e) { return; }
  var points = (data && data.points) || [];
  if (!points.length) return;
  window.__taTripMapStarted = true;
  var active = (points[0] && points[0].day) || 1;
  var whole = false;
  var maps = [];

  function brandify(map) {
    var style = map.getStyle();
    if (!style || !style.layers) return;
    style.layers.forEach(function (layer) {
      try {
        var id = layer.id || "";
        if (layer.type === "background") map.setPaintProperty(id, "background-color", "#F4EFE6");
        if (/water/.test(id) && layer.type === "fill") map.setPaintProperty(id, "fill-color", "#CFE0E3");
        if (/water/.test(id) && layer.type === "line") map.setPaintProperty(id, "line-color", "#BFD5D9");
        if (/park|landcover|wood|grass/.test(id) && layer.type === "fill") map.setPaintProperty(id, "fill-color", "#E3E8D6");
        if (/landuse/.test(id) && layer.type === "fill") map.setPaintProperty(id, "fill-opacity", 0.35);
        if (/building/.test(id) && layer.type === "fill") map.setPaintProperty(id, "fill-color", "#ECE5D9");
        if (/highway|road|street|transportation/.test(id) && layer.type === "line") map.setPaintProperty(id, "line-color", "#FFFFFF");
        if (/shield|highway-name|airport|label_village|label_other/.test(id)) map.setLayoutProperty(id, "visibility", "none");
        if (id === "highway_minor") map.setPaintProperty(id, "line-color", "#FBF8F3");
        if (/^railway/.test(id)) map.setPaintProperty(id, "line-opacity", 0.35);
        if (layer.type === "symbol" && /label|name/.test(id)) {
          map.setPaintProperty(id, "text-color", /water/.test(id) ? "#5C8C96" : "#8F877B");
          map.setPaintProperty(id, "text-halo-color", "#F4EFE6");
        }
      } catch (err) {}
    });
  }

  function selected() {
    if (whole) return points;
    var dayPoints = points.filter(function (point) { return point.day === active; });
    return dayPoints.length ? dayPoints : points;
  }

  function line(list) {
    var coords = list.map(function (point) { return [point.lng, point.lat]; });
    if (coords.length === 1) coords = [coords[0], coords[0]];
    if (!coords.length) coords = [[0, 0], [0, 0]];
    return { type: "Feature", geometry: { type: "LineString", coordinates: coords } };
  }

  function dayTitle() {
    return whole ? "Whole trip" : ("Day " + active);
  }

  function paint(map) {
    var dayLine = selected();
    var route = map.getSource("route");
    var trip = map.getSource("trip");
    if (route) route.setData(line(dayLine));
    if (trip) trip.setData(line(points));
    (map._taMarkers || []).forEach(function (marker) { marker.remove(); });
    map._taMarkers = [];
    dayLine.forEach(function (point) {
      var pin = document.createElement("div");
      pin.className = "map-pin" + (point.hotel ? " hotel" : "");
      pin.textContent = point.hotel ? "\u2302" : String(point.n);
      map._taMarkers.push(new maplibregl.Marker({ element: pin, anchor: "center" }).setLngLat([point.lng, point.lat]).addTo(map));
    });
    if (dayLine.length) {
      var bounds = new maplibregl.LngLatBounds([dayLine[0].lng, dayLine[0].lat], [dayLine[0].lng, dayLine[0].lat]);
      dayLine.forEach(function (point) { bounds.extend([point.lng, point.lat]); });
      map.fitBounds(bounds, { padding: 56, duration: 0, maxZoom: 15 });
    }
    var label = document.getElementById("map-day-label");
    if (label) label.textContent = dayTitle();
    var sub = document.getElementById("map-day-sub");
    if (sub) sub.textContent = dayLine.length + (dayLine.length === 1 ? " stop" : " stops");
    var sheetLabel = document.getElementById("sheet-label");
    if (sheetLabel) {
      sheetLabel.textContent = "Show map";
      var sheetToggle = document.getElementById("sheet-toggle");
      if (sheetToggle) sheetToggle.setAttribute("aria-label", "Map for " + dayTitle());
    }
  }

  function makeMap(id) {
    var el = document.getElementById(id);
    if (!el) return null;
    var map = new maplibregl.Map({
      container: el,
      style: "https://tiles.openfreemap.org/styles/positron",
      center: [points[0].lng, points[0].lat],
      zoom: 12,
      attributionControl: true
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
    map.on("load", function () {
      brandify(map);
      map.addSource("trip", { type: "geojson", data: line(points) });
      map.addSource("route", { type: "geojson", data: line(selected()) });
      map.addLayer({ id: "trip", type: "line", source: "trip", paint: { "line-color": "#1C1A17", "line-opacity": 0.18, "line-width": 2, "line-dasharray": [2, 2] } });
      map.addLayer({ id: "route-halo", type: "line", source: "route", layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": "#fff", "line-width": 8 } });
      map.addLayer({ id: "route", type: "line", source: "route", layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": "#D2512B", "line-width": 4 } });
      map.resize();
      paint(map);
      map.once("idle", function () { map.resize(); paint(map); });
    });
    maps.push(map);
    return map;
  }

  var wide = window.matchMedia("(min-width: 768px)").matches;
  if (wide) makeMap("trip-map");
  else makeMap("trip-sheet-map");

  document.querySelectorAll("[data-map-scope]").forEach(function (button) {
    button.addEventListener("click", function () {
      whole = button.getAttribute("data-map-scope") === "trip";
      document.querySelectorAll("[data-map-scope]").forEach(function (other) {
        other.classList.toggle("is-on", other === button);
      });
      maps.forEach(paint);
    });
  });

  var days = document.querySelectorAll("section.day");
  if (days.length && "IntersectionObserver" in window) {
    var watcher = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        var match = /day(\d+)/.exec(entry.target.id || "");
        if (!match) return;
        active = parseInt(match[1], 10);
        document.querySelectorAll(".day-tab").forEach(function (tab) {
          tab.classList.toggle("is-on", tab.getAttribute("href") === "#day" + active);
        });
        if (!whole) maps.forEach(paint);
      });
    }, { rootMargin: "-40% 0px -50% 0px" });
    days.forEach(function (day) { watcher.observe(day); });
  }

  window.__taResizeTripMaps = function () {
    maps.forEach(function (map) { map.resize(); });
  };
  var sheet = document.getElementById("map-sheet");
  if (sheet && sheet.classList.contains("is-open")) window.__taResizeTripMaps();
};
</script>
"""


def map_fragments(points, open_url, embed_url, route):
    """Desktop map, mobile sheet, stylesheet/script tags. Hidden when there is nothing to draw."""
    open_html = ""
    if open_url:
        label = "Open route in Google Maps" if (route or len(points) >= 2) else "Open in Google Maps"
        open_html = (
            f'<p class="map-links"><a href="{esc(open_url)}">{label}</a></p>'
        )
    if points:
        payload = json.dumps({"points": points}, ensure_ascii=True).replace("<", "\\u003c")
        head = ""
        controls = (
            '<div class="map-bar"><p class="map-day"><strong id="map-day-label">This day</strong>'
            ' <span id="map-day-sub"></span></p>'
            '<div class="map-toggle">'
            '<button type="button" data-map-scope="day" class="is-on">This day</button>'
            '<button type="button" data-map-scope="trip">Whole trip</button>'
            "</div></div>"
        )
        aside = (
            '<aside class="trip-map" aria-label="Trip map"><div class="map-frame">'
            f"{controls}<div id=\"trip-map\" class=\"map-canvas\"></div></div>{open_html}</aside>"
        )
        first_day = next((point.get("day") for point in points if point.get("day")), 1)
        sheet = (
            '<div class="map-sheet" id="map-sheet"><div class="sheet-card">'
            f'<button type="button" class="sheet-peek" id="sheet-toggle" aria-expanded="false" aria-label="Map for Day {esc(first_day)}">'
            '<span class="sheet-grip" aria-hidden="true"></span>'
            '<span id="sheet-label">Show map</span></button>'
            f'<div class="sheet-body"><div class="sheet-map"><div id="trip-sheet-map" class="map-canvas"></div></div>{open_html}'
            "</div></div></div>"
        )
        script = (
            f'<script type="application/json" id="trip-map-data">{payload}</script>'
            + _MAP_SCRIPT
            + _MAP_LOADER
        )
        return {"head": head, "aside": aside, "sheet": sheet, "script": script, "open": "", "layout": "has-map"}
    if embed_url:
        frame = (
            '<div class="map-container"><iframe src="' + esc(embed_url) + '" '
            'allowfullscreen loading="lazy" referrerpolicy="strict-origin-when-cross-origin" '
            'title="Itinerary route map"></iframe></div>'
        )
        aside = f'<aside class="trip-map" aria-label="Trip map"><div class="map-frame">{frame}{open_html}</div></aside>'
        sheet = (
            '<div class="map-sheet" id="map-sheet"><div class="sheet-card">'
            '<button type="button" class="sheet-peek" id="sheet-toggle" aria-expanded="false" aria-label="Show map">'
            '<span class="sheet-grip" aria-hidden="true"></span>'
            '<span id="sheet-label">Show map</span></button>'
            f'<div class="sheet-body"><div class="sheet-map">{frame}</div>{open_html}</div></div></div>'
            "<script>document.getElementById('sheet-toggle').addEventListener('click',function(){"
            "var sheet=document.getElementById('map-sheet');"
            "var open=sheet.classList.toggle('is-open');"
            "this.setAttribute('aria-expanded', open ? 'true' : 'false');});</script>"
        )
        return {"head": "", "aside": aside, "sheet": sheet, "script": "", "open": "", "layout": "has-map"}
    return {"head": "", "aside": "", "sheet": "", "script": "", "open": open_html, "layout": "no-map"}
