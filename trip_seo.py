"""Meta descriptions, destination hubs, and place-matched images.

Pure helpers. The FastAPI app supplies URLs and HTML.
"""
import itertools
import re
import unicodedata
from urllib.parse import unquote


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
        bucket["hub"] = len(bucket["trips"]) >= 2
    return groups


def hub_tokens(groups):
    return tuple(token for token, bucket in sorted(groups.items()) if bucket.get("hub"))


def nearby_tokens(token, groups):
    """Other hub cities in the same cluster, nearest names first."""
    profile = groups.get(token) or city_profile(token)
    cluster = profile.get("cluster") or ""
    found = []
    for other, bucket in sorted(groups.items(), key=lambda item: item[1].get("display") or item[0]):
        if other == token or not bucket.get("hub"):
            continue
        if cluster and bucket.get("cluster") == cluster:
            found.append(other)
    return found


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
    if "ubud" in labels and slug.startswith("bali-family"):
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


def compose_meta_description(assembly):
    """One complete sentence pair, 140–155 characters, specific to this trip."""
    title = " ".join(str((assembly or {}).get("title") or "This trip").split()).rstrip(".")
    location = " ".join(str((assembly or {}).get("location") or "").split())
    bits = [bit.strip() for bit in location.split(",") if bit.strip()]
    city = bits[0] if bits else "this place"
    country = bits[-1] if len(bits) > 1 else ""
    nights = (assembly or {}).get("nights")
    try:
        night = f"{int(nights)}-night"
    except (TypeError, ValueError):
        night = "multi-night"
    areas = []
    for area in (assembly or {}).get("neighborhoods") or []:
        if not isinstance(area, dict):
            continue
        cleaned = _clean_area(area.get("name"))
        if cleaned and cleaned.casefold() not in {item.casefold() for item in areas}:
            if cleaned.casefold() != city.casefold():
                areas.append(cleaned)
    season = _season_phrase((assembly or {}).get("best_time"))
    places = [city]
    if country and country.casefold() != city.casefold():
        places.append(f"{city}, {country}")
    area_sets = [[]]
    if areas:
        area_sets.append(areas[:1])
    if len(areas) > 1:
        area_sets.append(areas[:2])
    middles = []
    for place in places:
        for chosen in area_sets:
            if len(chosen) == 2:
                where = f"based in {chosen[0]} and {chosen[1]}"
            elif len(chosen) == 1:
                where = f"based in {chosen[0]}"
            else:
                where = ""
            if where:
                middles.append(f"This is a {night} {place} itinerary, {where}.")
            else:
                middles.append(f"This is a {night} itinerary in {place}.")
    seasons = [""]
    if season:
        seasons.append(f"Best time: {season}.")
    extras = [
        "",
        "Stays, neighborhoods, and each day are named.",
        "The page names where to stay and how to spend the days.",
        "It names hotels, neighborhoods, and a day-by-day plan.",
        "Hotels and the day-by-day plan match this search.",
    ]
    best = ""
    best_score = None
    for middle, season_bit, extra in itertools.product(middles, seasons, extras):
        parts = [f"{title}.", middle]
        if season_bit:
            parts.append(season_bit)
        if extra:
            parts.append(extra if extra.endswith(".") else extra + ".")
        text = " ".join(parts)
        if not _valid_meta(text):
            continue
        score = (
            1 if "based in" in text else 0,
            1 if season_bit else 0,
            0 if ", United" in text or ", France" in text else 1,
            -abs(len(text) - 148),
        )
        if best_score is None or score > best_score:
            best_score = score
            best = text
    if best:
        return best
    # Last resort still has to be a finished sentence inside the window.
    fallback = f"{title}. This is a {night} itinerary in {city}, with the stays and days for this search."
    if _valid_meta(fallback):
        return fallback
    padded = fallback
    addon = " Read the neighborhoods before you book."
    if len(padded) < 140:
        padded = (padded.rstrip(".") + "." + addon).strip()
    if _valid_meta(padded):
        return padded
    return fallback[:155].rsplit(" ", 1)[0].rstrip(".,;:") + "."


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
    """150–300 words from the city's existing trip pages."""
    nights = []
    for trip in trips:
        try:
            nights.append(int(trip.get("nights")))
        except (TypeError, ValueError):
            continue
    if nights and min(nights) == max(nights):
        length = f"{min(nights)} nights"
    elif nights:
        length = f"{min(nights)} to {max(nights)} nights"
    else:
        length = "a few nights"
    place = display if not country or country.casefold() == display.casefold() else f"{display}, {country}"
    paragraphs = []
    paragraphs.append(
        f"{place} has {len(trips)} itineraries on TripAssembler. "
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


def hub_meta_description(display, country, trips):
    nights = []
    for trip in trips:
        try:
            nights.append(int(trip.get("nights")))
        except (TypeError, ValueError):
            continue
    if nights and min(nights) == max(nights):
        length = f"{min(nights)} nights"
    elif nights:
        length = f"{min(nights)}–{max(nights)} nights"
    else:
        length = "a few nights"
    titles = [str(trip.get("title") or "").rstrip(".") for trip in trips if trip.get("title")]
    place = display if not country or country.casefold() == display.casefold() else f"{display}, {country}"
    candidates = []
    if len(titles) >= 2:
        candidates.append(
            f"{place} itineraries and where to stay: {len(trips)} trips of {length}, "
            f"including {titles[0]} and {titles[1]}."
        )
        candidates.append(
            f"Where to stay in {display}: {len(trips)} itineraries of {length}, "
            f"from {titles[0]} to {titles[1]}."
        )
    candidates.append(
        f"{display} itineraries and where to stay. {len(trips)} TripAssembler plans of {length}, "
        f"with neighborhoods, hotels, and when to go."
    )
    candidates.append(
        f"Plan {display} with {len(trips)} itineraries of {length}. "
        f"Each page names where to stay, the best time to visit, and the days."
    )
    for text in candidates:
        text = " ".join(text.split())
        if _valid_meta(text):
            return text
    # Shrink the two-title version by dropping the country clause.
    short = (
        f"{display} itineraries and where to stay: {len(trips)} trips of {length}, "
        f"with neighborhoods, hotels, and when to go."
    )
    short = " ".join(short.split())
    if _valid_meta(short):
        return short
    return compose_meta_description({"title": f"{display} itineraries and where to stay", "location": place, "nights": nights[0] if nights else 4})


def hub_page_title(display):
    heading = f"{display} Itineraries & Where to Stay"
    suffix = " | TripAssembler"
    if len(heading) + len(suffix) <= 60:
        return heading + suffix
    return heading


def about_meta():
    return (
        "TripAssembler turns your constraints into a day-by-day trip with real neighborhoods and hotels. "
        "Curated pages are written by hand. You can build your own."
    )


def privacy_meta():
    return (
        "TripAssembler uses no accounts. The trip form is sent to OpenAI to build your plan. "
        "GA4 may record page views and two events. We do not sell data."
    )


def destinations_meta(count, hub_count):
    text = (
        f"Browse {count} TripAssembler itineraries across {hub_count} city guides. "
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
