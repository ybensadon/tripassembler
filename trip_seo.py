"""Meta descriptions, destination hubs, and place-matched images.

Pure helpers. The FastAPI app supplies URLs and HTML.
"""
import re
import unicodedata
from urllib.parse import unquote

import hub_copy


# token, display name, country, cluster id used for "nearby hubs"
CITIES = (
    ("cape-town", "Cape Town", "South Africa", "africa"),
    ("los-angeles", "Los Angeles", "United States", "us-west"),
    ("new-york", "New York", "United States", "us-east"),
    ("santorini", "Santorini", "Greece", "greece"),
    ("amsterdam", "Amsterdam", "Netherlands", "northwest-europe"),
    ("barcelona", "Barcelona", "Spain", "iberia"),
    ("budapest", "Budapest", "Hungary", "central-europe"),
    ("dubrovnik", "Dubrovnik", "Croatia", "adriatic"),
    ("marrakech", "Marrakech", "Morocco", "morocco"),
    ("singapore", "Singapore", "Singapore", "singapore"),
    ("reykjavik", "Reykjavik", "Iceland", "nordic"),
    ("bangkok", "Bangkok", "Thailand", "thailand"),
    ("brighton", "Brighton", "United Kingdom", "northwest-europe"),
    ("deauville", "Deauville", "France", "northwest-europe"),
    ("essaouira", "Essaouira", "Morocco", "morocco"),
    ("fontainebleau", "Fontainebleau", "France", "france"),
    ("kyoto", "Kyoto", "Japan", "japan"),
    ("maldives", "Maldives", "Maldives", "indian-ocean"),
    ("mykonos", "Mykonos", "Greece", "greece"),
    ("phuket", "Phuket", "Thailand", "thailand"),
    ("prague", "Prague", "Czechia", "central-europe"),
    ("sydney", "Sydney", "Australia", "oceania"),
    ("vienna", "Vienna", "Austria", "central-europe"),
    ("athens", "Athens", "Greece", "greece"),
    ("banff", "Banff", "Canada", "canada"),
    ("cancun", "Cancun", "Mexico", "mexico"),
    ("dubai", "Dubai", "United Arab Emirates", "gulf"),
    ("hakone", "Hakone", "Japan", "japan"),
    ("lisbon", "Lisbon", "Portugal", "iberia"),
    ("london", "London", "United Kingdom", "northwest-europe"),
    ("miami", "Miami", "United States", "us-east"),
    ("osaka", "Osaka", "Japan", "japan"),
    ("paris", "Paris", "France", "northwest-europe"),
    ("rome", "Rome", "Italy", "italy"),
    ("split", "Split", "Croatia", "adriatic"),
    ("tokyo", "Tokyo", "Japan", "japan"),
    ("tulum", "Tulum", "Mexico", "mexico"),
    ("bali", "Bali", "Indonesia", "southeast-asia"),
    ("maui", "Maui", "United States", "hawaii"),
    ("oahu", "Oahu", "United States", "hawaii"),
)

# Longer tokens win when a slug could match more than one.
_CITY_BY_TOKEN = {}
for _token, _display, _country, _cluster in CITIES:
    _CITY_BY_TOKEN[_token] = (_display, _country, _cluster)
_TOKENS_BY_LEN = tuple(sorted(_CITY_BY_TOKEN, key=len, reverse=True))

# Slug prefix that is not the published city name.
_SLUG_PREFIX_ALIAS = {
    "iceland": "reykjavik",
    "manhattan": "new-york",
}

_LOCATION_ALIAS = {
    "new york": "new-york",
    "manhattan": "new-york",
    "cape town": "cape-town",
    "los angeles": "los-angeles",
    "male": "maldives",
    "malé": "maldives",
    "reykjavik": "reykjavik",
    "reykjavík": "reykjavik",
    "akersloot": "amsterdam",
}


def _norm(value):
    text = unicodedata.normalize("NFKD", unquote(str(value or "")))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("_", " ").replace("-", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text.casefold())
    return " ".join(text.split())


def _contains_phrase(blob, phrase):
    phrase = _norm(phrase)
    if len(phrase) < 4:
        return False
    return f" {phrase} " in f" {_norm(blob)} "


def destination_token(slug, location=""):
    """Published city for a trip. Day trips 'from Paris' stay on the Paris hub."""
    slug = str(slug or "").strip().lower()
    for token in _TOKENS_BY_LEN:
        if slug.endswith("-from-" + token):
            return token
    for token in _TOKENS_BY_LEN:
        if slug == token or slug.startswith(token + "-"):
            return token
    for prefix, token in _SLUG_PREFIX_ALIAS.items():
        if slug == prefix or slug.startswith(prefix + "-"):
            return token
    city = ""
    parts = [bit.strip() for bit in str(location or "").split(",") if bit.strip()]
    if parts:
        city = parts[0]
    aliased = _LOCATION_ALIAS.get(city.casefold())
    if aliased:
        return aliased
    guessed = city.casefold().replace(" ", "-")
    if guessed in _CITY_BY_TOKEN:
        return guessed
    return guessed or ""


def city_profile(token):
    display, country, cluster = _CITY_BY_TOKEN.get(token, ("", "", ""))
    if not display:
        display = token.replace("-", " ").title()
    return {"token": token, "display": display, "country": country, "cluster": cluster}


def group_destinations(trips):
    """Group curated trip dicts. Each trip needs slug and location."""
    groups = {}
    for trip in trips:
        if not isinstance(trip, dict):
            continue
        token = destination_token(trip.get("slug") or "", trip.get("location") or "")
        if not token:
            continue
        profile = city_profile(token)
        bucket = groups.get(token)
        if bucket is None:
            bucket = dict(profile)
            bucket["trips"] = []
            groups[token] = bucket
        bucket["trips"].append(trip)
    for bucket in groups.values():
        bucket["trips"].sort(key=lambda item: str(item.get("title") or item.get("slug") or ""))
        # Two trips make a hub. One trip does too when the city has a written guide.
        bucket["hub"] = len(bucket["trips"]) >= 2 or bool(hub_copy.intro(bucket["token"]))
    return groups


def breadcrumb_problems(node, origin="https://www.tripassembler.com"):
    """Problems that make a BreadcrumbList read as unnamed or incomplete.

    Every ListItem needs @type, a 1-based position, and a name. Every item
    except the last needs an absolute URL on this origin. The last item may
    omit item; if it has one, that URL must be absolute too.
    """
    problems = []
    if not isinstance(node, dict) or node.get("@type") != "BreadcrumbList":
        return ["not a BreadcrumbList"]
    items = node.get("itemListElement")
    if not isinstance(items, list) or len(items) < 2:
        return ["itemListElement needs at least two ListItems"]
    origin = str(origin or "").rstrip("/")
    prefix = origin + "/"
    for index, item in enumerate(items, start=1):
        where = f"ListItem {index}"
        if not isinstance(item, dict) or item.get("@type") != "ListItem":
            problems.append(f"{where} is missing @type ListItem")
            continue
        if item.get("position") != index:
            problems.append(f"{where} position is {item.get('position')!r}")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            problems.append(f"{where} is missing a name")
        url = item.get("item", None)
        if index < len(items):
            if not isinstance(url, str) or not url.startswith(prefix):
                problems.append(f"{where} item is not an absolute {origin} URL")
        elif url is not None and (not isinstance(url, str) or not url.startswith(prefix)):
            problems.append(f"{where} item is not an absolute {origin} URL")
    return problems


def hub_tokens(groups):
    return tuple(token for token, bucket in sorted(groups.items()) if bucket.get("hub"))


# Hubs Google had not discovered, or had crawled without indexing.
POPULAR_HUBS = (
    "amsterdam",
    "athens",
    "barcelona",
    "lisbon",
    "london",
    "marrakech",
    "maui",
    "new-york",
    "osaka",
    "phuket",
    "rome",
    "split",
    "tokyo",
)


# After the same cluster, pull hubs from these clusters, closest first.
_CLUSTER_NEXT = {
    "northwest-europe": ("france", "iberia", "central-europe", "nordic", "italy"),
    "france": ("northwest-europe", "iberia", "italy", "central-europe"),
    "iberia": ("france", "northwest-europe", "morocco", "italy", "adriatic"),
    "central-europe": ("northwest-europe", "adriatic", "italy", "france"),
    "nordic": ("northwest-europe", "central-europe", "france"),
    "italy": ("adriatic", "greece", "iberia", "central-europe", "france"),
    "adriatic": ("italy", "greece", "central-europe", "iberia"),
    "greece": ("adriatic", "italy", "iberia", "central-europe"),
    "japan": ("thailand", "southeast-asia", "singapore"),
    "thailand": ("southeast-asia", "japan", "singapore"),
    "southeast-asia": ("thailand", "singapore", "japan"),
    "singapore": ("southeast-asia", "thailand", "japan"),
    "us-east": ("us-west", "mexico", "canada", "hawaii"),
    "us-west": ("us-east", "hawaii", "mexico", "canada"),
    "canada": ("us-west", "us-east", "mexico"),
    "mexico": ("us-east", "us-west", "hawaii"),
    "hawaii": ("us-west", "us-east", "mexico"),
    "africa": ("morocco", "gulf", "iberia"),
    "morocco": ("iberia", "africa", "gulf"),
    "gulf": ("morocco", "africa", "indian-ocean"),
    "indian-ocean": ("southeast-asia", "gulf", "thailand"),
    "oceania": ("southeast-asia", "japan", "singapore"),
}


def nearby_tokens(token, groups, minimum=3, maximum=5):
    """Three to five related hubs: same cluster, then the next clusters over."""
    profile = groups.get(token) or city_profile(token)
    cluster = profile.get("cluster") or ""
    by_cluster = {}
    for other, bucket in groups.items():
        if other == token or not bucket.get("hub"):
            continue
        by_cluster.setdefault(bucket.get("cluster") or "", []).append(other)

    def display_of(item):
        return (groups.get(item) or {}).get("display") or item

    for key in by_cluster:
        by_cluster[key].sort(key=lambda item: display_of(item).casefold())

    picked = []
    seen = set()

    def take(candidates, stop_at):
        for item in candidates:
            if len(picked) >= stop_at:
                return
            if item in seen:
                continue
            picked.append(item)
            seen.add(item)

    take(by_cluster.get(cluster, []), maximum)
    if len(picked) >= minimum:
        return picked[:maximum]
    for friend in _CLUSTER_NEXT.get(cluster, ()):
        take(by_cluster.get(friend, []), maximum)
        if len(picked) >= minimum:
            return picked[:maximum]
    rest = [
        other for other, bucket in groups.items()
        if other not in seen and other != token and bucket.get("hub")
    ]
    rest.sort(key=lambda item: display_of(item).casefold())
    take(rest, minimum)
    return picked[:maximum]


_ASIDE = re.compile(
    r"another trip|different trip|not the base|not this trip|save .+ for a visit",
    re.I,
)


def _add_phrase(bucket, text):
    phrase = _norm(text)
    if len(phrase) >= 4:
        bucket.add(phrase)
    for part in re.split(r"[,/]| and ", str(text or "")):
        piece = _norm(part)
        if len(piece) >= 4:
            bucket.add(piece)


def allow_places(assembly):
    """Place names this page may illustrate. Asides (a different trip) are left out."""
    allowed = set()
    if not isinstance(assembly, dict):
        return allowed
    location = str(assembly.get("location") or "")
    parts = [bit.strip() for bit in location.split(",") if bit.strip()]
    if parts:
        _add_phrase(allowed, parts[0])
        _add_phrase(allowed, parts[-1])
        token = destination_token(assembly.get("slug") or "", location)
        profile = city_profile(token) if token else {}
        _add_phrase(allowed, profile.get("display"))
        _add_phrase(allowed, profile.get("country"))
    for area in assembly.get("neighborhoods") or []:
        if isinstance(area, dict):
            _add_phrase(allowed, area.get("name"))
    for attraction in assembly.get("attractions") or []:
        if not isinstance(attraction, dict):
            continue
        blob = f"{attraction.get('name') or ''} {attraction.get('why') or ''}"
        if _ASIDE.search(blob):
            continue
        _add_phrase(allowed, attraction.get("name"))
    for stop in assembly.get("map_places") or []:
        if isinstance(stop, dict):
            _add_phrase(allowed, stop.get("name"))
            _add_phrase(allowed, stop.get("city"))
        elif isinstance(stop, str):
            _add_phrase(allowed, stop)
    for hotel in assembly.get("hotels") or []:
        if isinstance(hotel, dict):
            _add_phrase(allowed, hotel.get("name"))
            _add_phrase(allowed, hotel.get("area"))
    for route in assembly.get("scenic_routes") or []:
        if isinstance(route, dict):
            _add_phrase(allowed, route.get("name"))
    return allowed


def _wiki_title(url):
    if not url or "/wiki/" not in str(url):
        return ""
    return unquote(str(url).split("/wiki/", 1)[-1]).replace("_", " ")


def _image_labels(image):
    """Article titles only. 'Sanur, Bali' is Sanur, not a photo of Bali in general."""
    labels = []
    for raw in ((image or {}).get("title"), _wiki_title((image or {}).get("page"))):
        raw = str(raw or "").strip()
        if not raw:
            continue
        raw = raw.split("(")[0].strip()
        if "," in raw:
            raw = raw.split(",")[0].strip()
        if raw:
            labels.append(raw)
    return labels


def image_matches(image, allowed):
    """True when the Wikipedia title names this page's city or one of its attractions."""
    if not isinstance(image, dict) or not image.get("src"):
        return False
    labels = [_norm(label) for label in _image_labels(image)]
    labels = [label for label in labels if len(label) >= 4]
    if not labels:
        return False
    for label in labels:
        for phrase in allowed or ():
            if len(phrase) < 4:
                continue
            if _contains_phrase(label, phrase) or _contains_phrase(phrase, label):
                return True
    return False


def _known_mismatch(image, assembly):
    """Named mistakes: another city's landmark used as this page's photo."""
    labels = " ".join(_norm(label) for label in _image_labels(image))
    location = _norm(assembly.get("location") if isinstance(assembly, dict) else "")
    slug = str((assembly or {}).get("slug") or "")
    if "playa del carmen" in labels and "tulum" in location:
        return True
    if "ubud" in labels and slug.startswith(("bali-family", "bali-nusa-dua")):
        return True
    if ("acropolis" in labels or _contains_phrase(labels, "athens")) and "athens" not in location:
        # A Santorini or other non-Athens page must not wear the Acropolis.
        if "athens" not in _norm(slug):
            return True
    return False


def image_is_relevant(image, assembly):
    if _known_mismatch(image, assembly):
        return False
    return image_matches(image, allow_places(assembly))


def strip_irrelevant_images(assembly):
    """Drop photos whose source and title are not this page. Returns how many."""
    if not isinstance(assembly, dict):
        return 0
    removed = 0

    def consider(owner, key="image"):
        nonlocal removed
        if not isinstance(owner, dict):
            return
        image = owner.get(key)
        if isinstance(image, dict) and image.get("src") and not image_is_relevant(image, assembly):
            owner.pop(key, None)
            removed += 1
            wiki = str(owner.get("wiki_title") or "")
            if wiki and not image_is_relevant({"title": wiki, "src": "https://example.invalid/photo.jpg"}, assembly):
                owner["wiki_title"] = ""

    for day in assembly.get("itinerary") or []:
        consider(day)
    for attraction in assembly.get("attractions") or []:
        consider(attraction)
    for stop in assembly.get("map_places") or []:
        consider(stop)
    for hotel in assembly.get("hotels") or []:
        consider(hotel)
    consider(assembly, "card_image")
    return removed


def _clean_area(name):
    text = str(name or "")
    text = text.split("(")[0]
    text = re.split(r"\bif you\b", text, flags=re.I)[0]
    text = text.split("—")[0]
    if "," in text and len(text) > 32:
        text = text.split(",")[0]
    if "/" in text:
        text = text.split("/")[0]
    text = re.sub(r"\s+edge$", "", text, flags=re.I)
    return " ".join(text.split()).strip(" .,-")


def _season_phrase(best_time):
    text = " ".join(str(best_time or "").split())
    if not text:
        return ""
    first = re.split(r"(?<=[.!?])\s+", text)[0].rstrip(".")
    first = first.split(";")[0].strip()
    if len(first) > 72:
        parts = [part.strip() for part in first.split(",") if part.strip()]
        first = parts[0]
        if len(parts) > 1 and len(first) < 22:
            first = parts[0] + ", " + parts[1]
    return first.rstrip(" ,;:-")


def _valid_meta(text, low=140, high=155):
    text = " ".join(str(text or "").split())
    if not text or not (low <= len(text) <= high):
        return False
    if text[-1] not in ".!?":
        return False
    if "…" in text or "..." in text:
        return False
    return True


def _hotel_names(assembly, limit=2):
    names = []
    for hotel in (assembly or {}).get("hotels") or []:
        if not isinstance(hotel, dict) or not hotel.get("name"):
            continue
        name = str(hotel["name"]).split(",")[0].strip()
        if len(name) > 42:
            name = name[:42].rsplit(" ", 1)[0]
        if name and name not in names:
            names.append(name)
        if len(names) >= limit:
            break
    return names


def _areas(assembly, city):
    names = []
    for area in (assembly or {}).get("neighborhoods") or []:
        if not isinstance(area, dict):
            continue
        cleaned = _clean_area(area.get("name"))
        if not cleaned or " if you " in f" {cleaned.casefold()} ":
            continue
        if cleaned.casefold() == (city or "").casefold():
            continue
        if cleaned not in names:
            names.append(cleaned)
    return names[:2]


def _night_phrase(assembly):
    try:
        nights = int((assembly or {}).get("nights"))
    except (TypeError, ValueError):
        return ""
    if nights == 1:
        return "1 night"
    return f"{nights} nights"


def compose_meta_description(assembly):
    """A natural 140–155 character description for a new trip. Not a fixed frame."""
    assembly = assembly or {}
    title = " ".join(str(assembly.get("title") or "This trip").split()).rstrip(".")
    location = " ".join(str(assembly.get("location") or "").split())
    bits = [bit.strip() for bit in location.split(",") if bit.strip()]
    city = bits[0] if bits else "this city"
    areas = _areas(assembly, city)
    hotels = _hotel_names(assembly)
    season = _season_phrase(assembly.get("best_time"))
    if len(season) > 48:
        season = season.split(",")[0].strip()
    nights = _night_phrase(assembly)
    where = ""
    if len(areas) >= 2:
        where = f"{areas[0]} and {areas[1]}"
    elif areas:
        where = areas[0]
    elif city:
        where = city
    stay = hotels[0] if hotels else ""
    second = hotels[1] if len(hotels) > 1 else ""
    summary = _first_sentence(assembly.get("summary"), 120)
    if summary and summary.casefold().startswith(title.casefold()):
        summary = ""

    candidates = []
    if summary and where and season:
        candidates.append(f"{summary} Stay around {where}. {season} is the easy window.")
    if stay and where and nights:
        candidates.append(
            f"Sleep near {where}, at {stay}. {nights.capitalize()} in {city}"
            + (f", aimed at {season}." if season else ".")
        )
    if stay and second and season:
        candidates.append(
            f"{stay} or {second}. {nights.capitalize() or 'A few nights'} in {city}, best in {season}."
        )
    if where and nights and season:
        candidates.append(
            f"{nights.capitalize()} around {where}. {city} is easier in {season}, with the hotels and the days spelled out before you book."
        )
    if summary and nights:
        candidates.append(f"{summary} Plan on {nights}" + (f", around {season}." if season else "."))
    if where and city:
        candidates.append(
            f"Pick {where} and walk from there. {nights.capitalize() or 'A short stay'} in {city}"
            + (f", timed for {season}." if season else ", with the days written out.")
        )

    banned = ("this is a ", "based in ", "each day are named", "stays, neighborhoods")
    ranked = []
    for text in candidates:
        text = " ".join(str(text).split())
        if any(phrase in text.casefold() for phrase in banned):
            continue
        if text.casefold().startswith(title.casefold()):
            continue
        if _valid_meta(text):
            ranked.append(text)
    if ranked:
        # Stable variety: different titles land on different valid sentences.
        index = sum(ord(ch) for ch in title) % len(ranked)
        return ranked[index]
    # Still a finished sentence, built from whatever facts exist.
    core = summary or f"A practical stay in {city}"
    tail = ""
    if where and where.casefold() != city.casefold():
        tail = f" Start in {where}."
    elif season:
        tail = f" Go in {season}."
    elif nights:
        tail = f" Allow {nights}."
    text = (core.rstrip(".") + "." + tail).strip()
    if len(text) < 140:
        text = (text.rstrip(".") + ". Read the hotels and the day-by-day plan before you book.").strip()
    if len(text) > 155:
        text = text[:155].rsplit(" ", 1)[0].rstrip(".,;:") + "."
    return " ".join(text.split())


def trip_meta_description(assembly):
    stored = " ".join(str((assembly or {}).get("meta_description") or "").split())
    if _valid_meta(stored):
        return stored
    return compose_meta_description(assembly)


def _first_sentence(text, limit=240):
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    sentence = re.split(r"(?<=[.!?])\s+", text)[0].strip()
    if len(sentence) <= limit:
        return sentence
    return ""


def hub_intro(display, country, trips):
    """150–250 words. City copy when we have it."""
    token = ""
    for trip in trips or []:
        token = destination_token(trip.get("slug") or "", trip.get("location") or "")
        if token in hub_copy.INTROS:
            break
    if token not in hub_copy.INTROS:
        guessed = destination_token("", f"{display}, {country}" if country else display)
        if guessed in hub_copy.INTROS:
            token = guessed
    written = hub_copy.intro(token)
    if written:
        return written
    nights = []
    for trip in trips:
        try:
            nights.append(int(trip.get("nights")))
        except (TypeError, ValueError):
            continue
    if nights and min(nights) == max(nights):
        length = plural(min(nights), "night")
    elif nights:
        length = f"{min(nights)} to {max(nights)} nights"
    else:
        length = "a few nights"
    place = display if not country or country.casefold() == display.casefold() else f"{display}, {country}"
    paragraphs = []
    paragraphs.append(
        f"{place} has {plural(len(trips), 'itinerary')} on TripAssembler. "
        f"Each one is a different constraint, not a copy of the same city guide with the title changed. "
        f"The plans run {length}. They name neighborhoods and hotels, and they say when a popular request "
        f"does not fit this place."
    )
    seasons = []
    for trip in trips:
        sentence = _first_sentence(trip.get("best_time"), 220)
        if sentence and sentence not in seasons:
            seasons.append(sentence)
    if seasons:
        paragraphs.append(
            "When to go is written on each page, because the right month depends on the trip. "
            + " ".join(seasons[:3])
        )
    area_bits = []
    for trip in trips:
        names = []
        for area in trip.get("neighborhoods") or []:
            if isinstance(area, dict) and area.get("name"):
                cleaned = _clean_area(area.get("name"))
                if cleaned:
                    names.append(cleaned)
        if names:
            joined = " and ".join(names[:2])
            area_bits.append(f"{trip.get('title')} is based in {joined}")
    if area_bits:
        paragraphs.append("Where you stay follows the page you opened. " + ". ".join(area_bits) + ".")
    summaries = []
    for trip in trips:
        sentence = _first_sentence(trip.get("summary"), 260)
        if sentence and sentence not in summaries:
            summaries.append(sentence)
    if summaries:
        paragraphs.append(" ".join(summaries[:4]))
    paragraphs.append(
        f"Treat {length} as the length of the written plan. "
        f"A second base usually belongs on a different page. "
        f"Open the itinerary whose title matches your constraint, then read the hotels and the days before you book."
    )

    def words_of(parts):
        return len(" ".join(parts).split())

    if words_of(paragraphs) > 300 and summaries:
        paragraphs = [part for part in paragraphs if part != " ".join(summaries[:4])]
    if words_of(paragraphs) > 300 and len(seasons) > 1:
        paragraphs[1] = (
            "When to go is written on each page, because the right month depends on the trip. " + seasons[0]
        )
    if words_of(paragraphs) > 300:
        paragraphs = paragraphs[:2] + paragraphs[-1:]
    if words_of(paragraphs) < 150:
        extra = []
        for trip in trips:
            for area in (trip.get("neighborhoods") or [])[:2]:
                if not isinstance(area, dict):
                    continue
                why = _first_sentence(area.get("why"), 180)
                name = _clean_area(area.get("name"))
                if name and why:
                    extra.append(f"{name}: {why}")
        if extra:
            paragraphs.insert(-1, "The bases these pages actually recommend are specific. " + " ".join(extra[:5]))
    if words_of(paragraphs) < 150:
        notes = []
        for trip in trips:
            note = _first_sentence(trip.get("budget_notes"), 200)
            if note:
                notes.append(note)
        if notes:
            paragraphs.insert(-1, "On money, the pages stay concrete. " + " ".join(notes[:3]))
    if words_of(paragraphs) > 300:
        # Drop the summary block again if the extras pushed it over.
        text_words = " ".join(paragraphs).split()
        paragraphs = paragraphs[:3] + paragraphs[-1:]
        while len(" ".join(paragraphs).split()) > 300 and len(paragraphs) > 3:
            paragraphs.pop(-2)
        _ = text_words
    return "\n\n".join(paragraphs)


# City blurbs. Each one names real stays from that city's pages.
_HUB_METAS = {
    "amsterdam": "Jordaan walks, a real hotel pool, or a dune day. Three Amsterdam trips that do not invent mountains. Mostly four nights, late spring through September.",
    "athens": "Koukaki under the Acropolis, or Glyfada on the Saronic Gulf. Two Athens trips: cook in town, or swim and treat the rock as a half day from the coast.",
    "bali": "Seminyak villas, a Sanur reef swim, or breakfast from a Nusa Dua kitchen. Four Bali trips for the beach. Ubud is a different plan, and the dog stays home.",
    "banff": "Walk Banff Avenue, take the Bow view at the Fairmont, or hide at the Post Hotel by Lake Louise. Three trips, June crowds or a quieter September.",
    "bangkok": "Kimpton Maa-Lai, Capella, and the Siam Kempinski publish a pet rule. One Bangkok guide for the cooler months, with the temples left to people.",
    "barcelona": "Gothic Quarter lanes from Hotel Neri, or an Eixample kitchen near the Sagrada Família. Two ways to do Barcelona on foot, and neither of them is August.",
    "budapest": "Aria takes the dog. Gresham Palace has a shared pool, and the baths are a day of their own. Two Budapest trips along the basilica and the Danube.",
    "cancun": "Cancun vacation and holiday ideas: three 4-night trips (under $200, beachfront under $300, oceanfront luxury), where to stay, and when winter rates jump.",
    "cape-town": "The Atlantic is cold. Twelve Apostles faces it. Ellerman House is the quiet Bantry Bay stay. Two Cape Town trips for the long light of November to March.",
    "dubai": "A Business Bay two-bedroom in summer, a Marina kitchen, or Burj Al Arab on the Gulf. Three Dubai trips that name the water and the season of the rate.",
    "dubrovnik": "A Celenga penthouse in the walls, or Hotel Lero in Lapad when $200 is the cap. Two Dubrovnik trips that skip July and point you to May and October.",
    "lisbon": "ibis Saldanha on a budget, Martinhal Chiado for a full kitchen, Memmo Alfama for the roof. Three Lisbon stays, with August and Web Summit called out.",
    "london": "A winter Premier Inn, a Holborn kitchen, a Marylebone square, or the Thames from the Savoy. Four London trips. The beach, if you need one, is Brighton.",
    "los-angeles": "Two bedrooms at L.A. LIVE, or kitchen suites a walk from Santa Monica sand. Two Los Angeles trips for the months when summer weekends are not the rate.",
    "maldives": "Kuda Huraa for children, Bandos at midrange, Soneva Fushi when the pool is private. Four island trips, honest about boats, dogs, and what $400 cannot buy.",
    "marrakech": "Riad Kniza for two bedrooms, La Mamounia for the palace, Amanjena for a private pool. Three medina trips. If you need the sea, that page is Essaouira.",
    "maui": "Kihei condos, a quiet bay at Napili Kai, or a Wailea villa with its own pool. Four Maui trips, plus the quarantine paperwork if a dog is coming with you.",
    "miami": "Everglades from the Grove, Faena on the ocean, South Beach under $300, or the dog at 1 Hotel. Four Miami trips. The city still has no mountains.",
    "mykonos": "Ano Mera when two bedrooms must fit $400, Philippi under $200 in May, Santa Marina when you want the actual sea. Five Mykonos trips, Chora included.",
    "new-york": "A kitchen at Hotel Beacon, the dog at Loews Regency, quiet nights at the Greenwich, the Carlyle uptown. Five New York plans, one of them up the Hudson.",
    "osaka": "Conrad on the bay, a Namba kitchen at MIMARU, and a plain answer on which grand hotel has a pool. Three Osaka trips. The water is the bay, not the Pacific.",
    "paris": "Walk the Marais, take two bedrooms at Adagio Bercy, or a shared pool at the Crillon. Fontainebleau is the forest. Four Paris trips, none with a fake ocean.",
    "phuket": "The Kee in Patong when $200 matters, or On On Hotel in the old town, open since 1927, when you want streets. Two Phuket trips, rainy season included.",
    "prague": "Malá Strana on foot, two bedrooms by the bridge, a shared spa at the Four Seasons. Five Prague trips. The water you get is the Vltava, castle across it.",
    "reykjavik": "Harbor hotels in Reykjavik, one Golden Circle day, and a south-coast day in summer. Fly into Keflavik. Winter is for the northern lights, not a long drive.",
    "rome": "Campo de' Fiori on foot, and a real swim only at Cavalieri in summer. Two Rome trips in a walkable center, with no private pool inside the old walls.",
    "santorini": "Kavalari on the cliff, a $200 Fira room, two bedrooms in Pyrgos, a written yes for pets at NOŪS. Four Santorini trips. A volcano, not a meadow.",
    "split": "A kitchen on the palace wall, Bačvice under $300, or Marjan at sunset. Three Split trips aimed at June and September, not the Riva at midnight in August.",
    "tokyo": "Apartment kitchens in Nishi-Shinjuku for the week, and Hakone when you actually want to see Fuji. Two trips out of Tokyo. A tower window is usually cloud.",
    "tulum": "Esencia for quiet, Be Tulum when the pool is yours, and a no from Azulik if the dog comes. Three Tulum trips for the winter sea, not the Christmas week.",
    "vienna": "Sacher inside the Ring, Adagio for two real bedrooms, HiLight Suites on the Stadtpark. Three Vienna trips on foot, away from the Christmas-market rates.",
}


def hub_meta_description(display, country, trips):
    token = ""
    for trip in trips or []:
        token = destination_token(trip.get("slug") or "", trip.get("location") or "")
        if token in _HUB_METAS:
            break
    if not token:
        token = destination_token("", display)
    written = _HUB_METAS.get(token)
    if written and _valid_meta(written):
        return written
    # A city without a written blurb still gets a specific sentence, not a template.
    hotels = []
    for trip in trips or []:
        hotels.extend(_hotel_names(trip, limit=1))
    hotels = hotels[:2]
    place = display or "This city"
    if len(hotels) >= 2:
        text = f"{hotels[0]} and {hotels[1]} are the stays to start with in {place}. Read the nights, the season, and which request does not fit before you book."
    elif hotels:
        text = f"Start with {hotels[0]} in {place}. The trips differ by neighborhood, season, and what the city actually offers."
    else:
        text = f"Several ways to stay in {place}, each with its own neighborhood and season. Read the one that matches the trip you mean."
    text = " ".join(text.split())
    if _valid_meta(text):
        return text
    return compose_meta_description({
        "title": f"Where to stay in {place}",
        "location": ", ".join(bit for bit in (place, country) if bit),
        "hotels": [{"name": name} for name in hotels],
        "summary": f"Choose the {place} trip that matches how you want to stay.",
    })


_HUB_TITLES = {
    "cancun": "Cancun Vacation Ideas: 3 Trips and Where to Stay",
}


def hub_page_title(display):
    token = destination_token("", display)
    custom = _HUB_TITLES.get(token)
    if custom:
        return custom
    heading = f"{display} Itineraries & Where to Stay"
    suffix = " | TripAssembler"
    if len(heading) + len(suffix) <= 60:
        return heading + suffix
    return heading


def about_meta():
    return (
        "TripAssembler turns your constraints into a day-by-day trip with real neighborhoods and hotels. "
        "You can build your own."
    )


def privacy_meta():
    return (
        "TripAssembler uses no accounts. The trip form is sent to OpenAI to build your plan. "
        "Saved and shared trips are counted with a salted hash of an anonymous ID, never a raw IP. "
        "GA4 may record page views and trip events. We do not sell data."
    )


def destinations_meta(count, hub_count):
    text = (
        f"Browse {plural(count, 'TripAssembler itinerary', 'TripAssembler itineraries')} "
        f"across {plural(hub_count, 'city guide')}. "
        f"Each guide covers where to stay, how many nights, and the trips published for that place."
    )
    text = " ".join(text.split())
    if _valid_meta(text):
        return text
    longer = (
        "Browse every TripAssembler destination in one list. City guides collect the itineraries, "
        "neighborhoods, and trip lengths published for that place."
    )
    longer = " ".join(longer.split())
    if _valid_meta(longer):
        return longer
    return longer


# Short arrival notes for city hubs. No schedules and no fares.
_CITY_ACCESS = {
    "amsterdam": "Most people fly into Schiphol (AMS). The train to Amsterdam Centraal is the usual arrival and typically takes well under half an hour. A taxi is the simpler option with a lot of luggage. From London, Paris, or Brussels, the train is often easier door to door than a short flight.",
    "athens": "Athens International (ATH) is the airport. The metro into the center is direct and usually under an hour. A taxi is reasonable with bags. Beach stays in Glyfada or Vouliagmeni are a taxi from the airport rather than a walk from Syntagma. From North America, East Coast nonstops exist and the West Coast is usually one stop. London is a short nonstop.",
    "bali": "The airport is Ngurah Rai (DPS) in Denpasar. Plan on one stop from North America or the UK, often via Singapore, the Gulf, or East Asia. Sanur and Nusa Dua are a short ride. Seminyak, Canggu, and Ubud take longer, especially in traffic. Use a prepaid car. There is no train.",
    "bangkok": "Most long-haul flights use Suvarnabhumi (BKK), east of the city. The Airport Rail Link, a taxi, or a booked car reaches the center. Don Mueang (DMK), to the north, is the other airport and a longer ride. These neighborhoods do not need a rental car. The BTS, the MRT, and the river boats do the moving.",
    "banff": "Banff has no airport. Fly into Calgary (YYC), then drive about 90 minutes to two hours on the Trans-Canada Highway. You need a national-park pass. Winter driving needs proper tires. From the US there are flights into Calgary, often connecting. From Europe, one stop is the normal pattern.",
    "barcelona": "Fly into El Prat (BCN). The Aerobús or the metro reaches the center. Taxis are worth it late, with bags. East Coast nonstops exist on some airlines. From the West Coast, one stop is the usual trip. London is a short nonstop.",
    "brighton": "Brighton is a train trip, not a long-haul airport. From London Victoria or London Bridge the ride is about an hour. Gatwick (LGW) is the nearest major airport, about half an hour by train. Heathrow means London first, then the same train.",
    "budapest": "Budapest Airport (BUD) is the gateway. A taxi or the 100E bus reaches central Pest, often in well under an hour. From North America, one stop in Europe is the reliable plan. Direct flights from the US East Coast are occasional, not something to count on. London is a short nonstop.",
    "cancun": "Cancún International (CUN) has nonstops from a large number of US cities. From Europe, some cities have a nonstop and many trips connect in the US or in Madrid. The Hotel Zone is a taxi of roughly half an hour. A rental car is rarely useful if you are staying on the strip.",
    "cape-town": "Cape Town International (CPT) is the airport. From London, nonstops are the normal pattern and take about 11 to 12 hours. From North America, plan on one stop. The Atlantic seaboard, including Camps Bay and Bantry Bay, is a taxi or rideshare, not a simple train from the airport.",
    "deauville": "Fly into Paris, Charles de Gaulle (CDG) or Orly (ORY), then take the train from Saint-Lazare to Trouville-Deauville, about two hours. The hotels on this coast are a short walk from that station. Driving the A13 is possible and tolled. Deauville is not a long-haul airport.",
    "dubai": "Dubai International (DXB) is the airport to use. Al Maktoum (DWC) is the secondary field and a longer ride into town. Emirates and other long-haul airlines fly nonstop from many large US and European cities. Beach hotels are a taxi. The metro helps if the hotel is actually near a station.",
    "dubrovnik": "Dubrovnik Airport (DBV) is small. Summer has more nonstops from Europe, including London. Outside summer, and from North America, expect a connection. The ride into Pile or Lapad is a taxi or shuttle on a slow road, often half an hour or more.",
    "essaouira": "Essaouira Mogador (ESU) has limited flights. The reliable plan is to fly into Marrakech (RAK), or sometimes Casablanca, and then a private transfer or bus of about three hours. Inside the medina you walk.",
    "fontainebleau": "Fly into Paris, then take the train from Gare de Lyon to Fontainebleau-Avon, under an hour, and a bus or taxi into town. The A6 is the drive, and it is tolled. You do not need a car for the château.",
    "hakone": "Fly into Tokyo, Haneda (HND) or Narita (NRT). Haneda is the shorter ride into the city. Hakone itself is the Odakyu train from Shinjuku, about an hour and a half to Hakone-Yumoto, then the mountain line if the hotel is up in Gora.",
    "kyoto": "Kyoto has no major international airport. The practical landing is Kansai (KIX), then the Haruka train to Kyoto Station, a bit over an hour. Itami (ITM) is the domestic Osaka airport and also works by train. Haneda or Narita means a Tokyo connection and then the Shinkansen, a longer day.",
    "lisbon": "Lisbon Airport (LIS) is close to the city. The metro runs into the center, and a taxi is a short ride to Baixa or Chiado. TAP and other airlines fly nonstop from several East Coast cities. From the West Coast, one stop is the usual pattern. London is a short nonstop.",
    "london": "Heathrow (LHR) is the main long-haul airport. The Elizabeth line or the Heathrow Express reaches central London. Gatwick, Stansted, and Luton are the airports low-cost carriers often use, with a longer train ride. London City is for short European flights. Eurostar arrives at St Pancras.",
    "los-angeles": "Los Angeles International (LAX) is the long-haul airport. Burbank (BUR) is the closer domestic field if you are staying in the Valley. Nonstops from the East Coast take about 5 to 6 hours. From Europe, London has nonstops and many other cities connect. Traffic decides the ride to Santa Monica or downtown.",
    "maldives": "You land at Velana (MLE) in Malé. From London, a nonstop operates on some airlines for much of the year. From North America, plan on one stop, often in the Gulf or in Europe. The resort then sends a boat or a seaplane. Outer atolls are usually a daylight seaplane, booked with the room.",
    "marrakech": "Marrakech Menara (RAK) is the airport. Nonstops from London and Paris are common. From North America, one stop in Europe is the normal trip. Have the riad meet you at a medina gate. The airport ride is short. A car is a burden in the medina.",
    "maui": "Maui's airport is Kahului (OGG). Nonstops from the US West Coast are common. From the East Coast, plan on one stop. From Europe, expect at least two flights. A rental car is the way off the airport. Wailea is a shorter drive than Napili.",
    "miami": "Miami International (MIA) is the main airport. Fort Lauderdale (FLL) is the alternate and often the cheaper ticket, with a longer ride to Miami Beach. Nonstops cover much of the US. Several European cities fly nonstop into MIA. South Beach is a taxi or rideshare.",
    "mykonos": "Mykonos Airport (JMK) is small. From North America the usual path is via Athens (ATH) or another European hub. Summer adds nonstops from some European cities. The ferry from Piraeus is the no-flight option if you are already in Athens, and it takes several hours. Ornos is close to the airport. Ano Mera is not.",
    "new-york": "John F. Kennedy (JFK) and Newark (EWR) take the long-haul flights. LaGuardia (LGA) is mostly shorter domestic trips. From London and much of Europe, nonstops into JFK or EWR are the normal pattern. From the West Coast, nonstops take about 5 to 6 hours. AirTrain plus a train is the cheaper arrival. A car service is the easier one with bags.",
    "oahu": "Honolulu (HNL) is the airport. Nonstops from the US West Coast are the usual pattern, about 5 to 6 hours. From the East Coast, plan on one stop. From Europe, expect at least one stop and often two. Waikiki is a taxi or shuttle of roughly half an hour. You can do a Waikiki stay without a car.",
    "osaka": "Kansai (KIX) is the international airport. Itami (ITM) is domestic. The Nankai railway reaches Namba. The Haruka train is the easier ride toward Shin-Osaka and Umeda, sometimes with one connection. From North America and Europe, one stop is common, and some cities have a nonstop into KIX or into Tokyo first.",
    "paris": "Most long-haul flights use Charles de Gaulle (CDG). Orly (ORY) handles a lot of European flying and some long-haul. From CDG, RER B is the usual train into the center, typically under an hour, and a taxi is easier with luggage. From London, the Eurostar is often the simpler arrival.",
    "phuket": "Phuket Airport (HKT) is in the north of the island. Do not count on a nonstop from North America. The ordinary route connects in Bangkok, Singapore, or the Middle East, sometimes with a short domestic hop. Patong and Kata are about an hour by taxi, longer in traffic. Old Town is a bit closer.",
    "prague": "Prague Airport (PRG) is the gateway. A taxi or Bolt into Malá Strana or the Old Town is often 30 to 45 minutes. From North America, one stop in a European hub is the plan to rely on. A nonstop from the East Coast shows up in some seasons and should not be assumed. London is a short nonstop.",
    "reykjavik": "Keflavík International (KEF) is the airport, about 50 kilometers from Reykjavik and roughly 45 minutes by road. Flybus and other coaches meet the flights. A taxi is the door-to-door option. The domestic airport in the city is not this arrival. The harbor and a booked tour do not need a car. The Ring Road and the South Coast do, unless you are on a tour.",
    "rome": "Fiumicino (FCO) is the main airport. Ciampino (CIA) is the secondary field some European low-cost airlines use. The Leonardo Express reaches Termini in about half an hour. Taxis into the center use a fare the airport publishes. East Coast nonstops exist. From the West Coast, one stop is usual.",
    "santorini": "Santorini Airport (JTR) is on the island. From North America, fly via Athens (ATH) or another European hub. Summer adds nonstops from some European cities. The ferry from Piraeus takes several hours and is the option if you are already in Athens. Fira is a short ride from the airport. Oia is longer, and sunset buses jam.",
    "singapore": "Changi (SIN) is the airport. Singapore Airlines and others fly nonstop from a few US cities and from London. If your dates do not show a nonstop, one stop is normal. The MRT or a taxi reaches the center in well under an hour. Sentosa is an extra train or cable car after that.",
    "split": "Split Airport (SPU) has more European nonstops in summer, including from London, and fewer out of season. From North America, plan on one stop. A bus or taxi reaches the Riva in roughly half an hour. The ferry port is in the city, a walk from a palace-wall hotel.",
    "sydney": "Sydney Airport (SYD) is the gateway. The airport train to Circular Quay is the sane arrival for The Rocks. From California, nonstops are the usual pattern and take about 15 hours. From the East Coast and from London, one stop is the normal trip.",
    "tokyo": "Haneda (HND) is the closer airport for the city. Narita (NRT) is the other long-haul field and a longer train ride, often an hour to 90 minutes. Nonstops run from many US cities and from several European capitals. Buy an IC card at the airport if you will ride the trains.",
    "tulum": "Fly into Cancún (CUN), then go south. The drive is about 90 minutes to two hours, and the toll road is the faster one. A bus reaches Tulum town. Beach-road hotels still need a taxi or a prebooked car from town. There is no airport in Tulum to rely on.",
    "vienna": "Vienna Airport (VIE) connects to the city by the City Airport Train to Wien Mitte, about a quarter of an hour, or a slower and cheaper S-Bahn. Austrian flies nonstop from a handful of US cities. From the West Coast, one stop is the normal pattern. London is a short nonstop.",
}


def city_access(token):
    """One short paragraph on how people actually arrive. Empty if we have not written it."""
    return _CITY_ACCESS.get(token or "", "")


def plural(count, singular, many=None):
    """'1 itinerary', '2 itineraries'. Counts that are not numbers read as many."""
    try:
        number = int(count)
    except (TypeError, ValueError):
        number = None
    if many is None:
        if singular.endswith("y") and singular[-2:-1] not in "aeiou":
            many = singular[:-1] + "ies"
        else:
            many = singular + "s"
    word = singular if number == 1 else many
    shown = f"{number:,}" if number is not None else str(count)
    return f"{shown} {word}"
