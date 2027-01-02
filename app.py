from fastapi import FastAPI, Form, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.middleware.gzip import GZipMiddleware
from openai import AsyncOpenAI
from urllib.parse import quote, unquote, unquote_plus, urlencode, urlparse
import asyncio
import hashlib
import hmac
import html
import httpx
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import social_proof
import trip_geo
import net_budget
import trip_photos
import trip_quality
import city_guides
import trip_seo
import trip_view
import trip_ready
import page_dates
import programmatic
import indexnow
import trip_review
import trip_form
import flights
import geo_block
import page_perf

app = FastAPI()

# GA4 measurement IDs look like G-PSW1MY7HB4. Anything else is treated as unset.
_GA_ID_RE = re.compile(r"^G-[A-Z0-9]+$")
_TRIP_READY_SNIPPET = """<script>
(function () {
  function send() {
    if (typeof gtag === "function") gtag("event", "trip_ready");
  }
  if (document.readyState === "complete") send();
  else window.addEventListener("load", send);
})();
</script>
"""


def ga_measurement_id():
    """GA4 id from the environment, or "" when analytics should stay off."""
    value = (os.getenv("GA_MEASUREMENT_ID") or "").strip()
    if _GA_ID_RE.fullmatch(value):
        return value
    return ""


def ga_head_html():
    """Standard gtag.js block, or "" when GA_MEASUREMENT_ID is unset."""
    measurement_id = ga_measurement_id()
    if not measurement_id:
        return ""
    safe = html.escape(measurement_id, quote=True)
    return page_perf.deferred_gtag_html(measurement_id)


_ROBOTS_META_RE = re.compile(r"<meta\s+[^>]*name=[\"']robots[\"'][^>]*>", re.I)


def _html_noindex(text):
    """Add a robots noindex meta. Pages that already say noindex are left alone."""
    if any("noindex" in tag.lower() for tag in _ROBOTS_META_RE.findall(text or "")):
        return text
    if "</head>" not in (text or ""):
        return text
    return text.replace("</head>", '<meta name="robots" content="noindex">\n</head>', 1)


def _html_media_type(response):
    media = response.media_type or ""
    if not media:
        media = (response.headers.get("content-type") or "").split(";", 1)[0].strip()
    return media


async def _response_body(response):
    """Raw bytes. BaseHTTPMiddleware hands back a stream, not response.body."""
    raw = getattr(response, "body", None)
    if raw:
        return raw
    iterator = getattr(response, "body_iterator", None)
    if iterator is None:
        return b""
    chunks = []
    async for chunk in iterator:
        chunks.append(chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8"))
    return b"".join(chunks)


def _rebuild_html(response, body):
    headers = {}
    for key, value in response.headers.items():
        if key.lower() in {"content-length", "content-type"}:
            continue
        headers[key] = value
    return Response(
        content=body,
        status_code=response.status_code,
        headers=headers,
        media_type=_html_media_type(response) or "text/html",
        background=getattr(response, "background", None),
    )


async def _html_with_analytics(request, response):
    """Insert gtag into every HTML page, and trip_ready on a finished trip page."""
    if response.headers.get("content-encoding"):
        return response
    if "html" not in _html_media_type(response).lower():
        return response
    raw = await _response_body(response)
    streamed = not getattr(response, "body", None)
    if not raw:
        return _rebuild_html(response, b"") if streamed else response
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return _rebuild_html(response, raw)
    updated = text
    snippet = ga_head_html()
    if snippet and "</head>" in updated and "googletagmanager.com/gtag/js" not in updated:
        updated = updated.replace("</head>", snippet + "</head>", 1)
    path = request.url.path or ""
    if (
        response.status_code == 200
        and path.startswith("/pages/")
        and "trip_ready" not in updated
        and "</body>" in updated
    ):
        updated = updated.replace("</body>", _TRIP_READY_SNIPPET + "\n</body>", 1)
    if _has_page_param(request):
        updated = _html_noindex(updated)
    if response.status_code == 200 or "</head>" in updated:
        updated = page_perf.optimize_html(updated)
    if updated == text and not streamed:
        return response
    return _rebuild_html(response, updated.encode("utf-8"))


@app.middleware("http")
async def inject_google_analytics(request, call_next):
    """Add GA4 before gzip runs, so the snippet is inserted into plain HTML."""
    response = await call_next(request)
    return await _html_with_analytics(request, response)


app.add_middleware(GZipMiddleware, minimum_size=500)

log = logging.getLogger("tripassembler")

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(ROOT_DIR, "static")
LEGACY_DIR = os.path.join(ROOT_DIR, "legacy_pages")
CONTENT_DIR = os.path.join(ROOT_DIR, "content", "trips")
STYLES_PATH = os.path.join(STATIC_DIR, "styles.css")
HOME_TEMPLATE = os.path.join(STATIC_DIR, "home.html")

DEFAULT_PAGES_DIR = "/opt/render/project/src/pages"
LEGACY_INDEX_FILE = "/opt/render/project/src/index.json"
LEGACY_SOCIAL_PROOF_DB = "/opt/render/project/src/social_proof.sqlite"
LEGACY_WIKI_CACHE = "/opt/render/project/src/wiki_image_cache.json"
LEGACY_COORD_CACHE = "/opt/render/project/src/coord_cache.json"


def pages_dir_from_env(environ=None):
    env = environ if environ is not None else os.environ
    return (env.get("PAGES_DIR") or "").strip() or DEFAULT_PAGES_DIR


def index_path_from_env(environ=None, pages_dir=None):
    """INDEX_FILE when set, otherwise index.json on the persistent pages disk."""
    env = environ if environ is not None else os.environ
    explicit = (env.get("INDEX_FILE") or "").strip()
    if explicit:
        return explicit
    return os.path.join(pages_dir or pages_dir_from_env(env), "index.json")


PAGES_DIR = pages_dir_from_env()
INDEX_FILE = index_path_from_env()
# Hosts that publish as one origin. Plain http on any of them is a duplicate of this URL.
_PRODUCTION_HOSTS = frozenset({
    "tripassembler.com",
    "www.tripassembler.com",
    "tripassembler.onrender.com",
})
_CANONICAL_ORIGIN = "https://www.tripassembler.com"
_HSTS_VALUE = "max-age=31536000; includeSubDomains"


def _public_base():
    """Canonical origin. Apex, www, and the old Render host all publish as www."""
    raw = os.getenv("BASE_URL", _CANONICAL_ORIGIN).rstrip("/")
    host = (urlparse(raw).hostname or "").lower()
    if host in _PRODUCTION_HOSTS:
        return _CANONICAL_ORIGIN
    return raw


BASE_URL = _public_base()
CANONICAL_HOST = (urlparse(BASE_URL).hostname or "").lower()
os.makedirs(PAGES_DIR, exist_ok=True)

# Async client: the request loop stays free while a trip is generated.
# One retry only: a retried generation starts over from the first token.
LLM_MAX_RETRIES = 1
client = AsyncOpenAI(
    api_key=os.getenv("OPENAI_API_KEY") or "missing", timeout=45.0, max_retries=LLM_MAX_RETRIES
)
MAPS_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")

# Maps Embed API allows up to 20 intermediate waypoints plus origin and destination.
MAX_WAYPOINTS = 20
MODEL = "gpt-4o-mini"
MAX_OUTPUT_TOKENS = 6000
# Hotel og:image lookups hit the open web. Tests turn this off.
FETCH_HOTEL_IMAGES = True

# In-process jobs are enough for a single Render instance. A restart forgets them.
JOBS = {}
JOB_TTL_SECONDS = 60 * 60
JOB_TIMEOUT_SECONDS = 120
# The trip is streamed. A stall between chunks fails fast; a long, steady
# answer is no longer cut off at a fixed timeout and silently regenerated.
LLM_IDLE_TIMEOUT_SECONDS = 30.0
LLM_DEADLINE_SECONDS = 100.0
_background_tasks = set()

WIKI_UA = "TripAssembler/1.0 (https://www.tripassembler.com/; trip page images) httpx"
WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_SUMMARY = "https://en.wikipedia.org/api/rest_v1/page/summary/"
_IMAGE_POSITIVE_TTL = 30 * 24 * 3600
_IMAGE_NEGATIVE_TTL = 6 * 3600
_image_cache = {}
_cache_loaded = False

# Served disk pages get one pass that strips generic city heroes, refreshes
# related trips, and applies the current tagline. The marker makes it idempotent.
TAGLINE = "Assemble the perfect Trip"
# v3 removes generic city heroes. v2 and the original marker are rebuilt on the next view.
ENHANCED_MARKER = "<!-- ta-enhanced v3 -->"
ASSIGN_VERSION = 3
ENHANCE_TIMEOUT = 6.0
RELATED_LIMIT = 6
_page_mem = {}
_page_locks = {}
_catalog = {"key": None, "items": []}
_popular_slugs = None

# Homepage example trips, in order. Titles and photos come from content/trips.
HOME_TRIP_SLUGS = (
    "bangkok-pet-friendly",
    "london-quiet-romantic-getaway",
    "hakone-day-trips-from-tokyo",
    "kyoto-luxury-garden-hotels",
    "new-york-quiet-romantic-getaway",
    "santorini-caldera-view-hotels",
    "maui-with-private-pool",
    "reykjavik-harbor-luxury-hotels",
    "marrakech-luxury-riad-hotels",
    "paris-on-foot-marais-pantheon",
    "amsterdam-canal-belt-walkable",
    "fontainebleau-from-paris",
)
# Homepage hero rotation: city hubs with a verified curated Unsplash photo.
# Hotlinked from images.unsplash.com; no Unsplash API call on page view.
HOME_HERO_CITIES = ("santorini", "marrakech", "reykjavik", "lisbon", "maui", "tokyo")

# Plan form anti-spam: an empty honeypot field plus a signed render time.
# A human needs a moment to fill the form; a bot posting straight away does not.
HONEYPOT_FIELD = "website"
FORM_MIN_SECONDS = float(os.getenv("FORM_MIN_SECONDS", "2.5"))
FORM_MAX_AGE_SECONDS = 24 * 3600
_OLD_TAGLINE_RE = re.compile(r"Assemble the perfect stay", re.I)

_TOKEN_RE = re.compile(r"%%[A-Z_]+%%")
_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,180}")
_WHEN_RE = re.compile(
    r"\d|week|night|day|weekend|month|flexible|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec",
    re.I,
)
_STRENGTH_TIPS = {
    "where": "Add a destination so we know where to plan.",
    "origin": "Add where you're flying or driving from.",
    "when": "Add how many nights for a better day-by-day plan.",
    "who": "Say who\u2019s coming so the stays fit your group.",
    "budget": "Add a nightly budget so picks match what you want to spend.",
    "must": "Add one must-have \u2014 no car, a private pool, quiet, the beach.",
}
_STRENGTH_LABELS = [
    "Add a destination",
    "Just started",
    "Fill in a few more details",
    "Good shape",
    "Strong",
    "Almost ready",
    "Ready to assemble",
]
_STRENGTH_DONE = "This is enough detail for a strong day-by-day plan."
_STRENGTH_MAX = 6
ORIGIN_ERROR = "Add where you're flying or driving from."
SPAM_ERROR = "Something went wrong. Check your details and press Assemble again."
FAST_ERROR = "That was quick. Check your details and press Assemble again."
STALE_ERROR = "This form was open a while. Check your details and press Assemble again."
_FROM_TO_RE = re.compile(r"(?i)^\s*from\s+(.+?)\s+to\s+(.+?)\s*$")
_MODE_LABELS = {"fly": "Fly", "drive": "Drive", "either": "Either"}
_PRIORITY_LABELS = {
    "fewest_stops": "Fewest stops",
    "shortest": "Shortest trip",
    "lowest_price": "Lowest price",
}
_PRIORITY_HEADER = {
    "fewest_stops": "fewest stops",
    "shortest": "shortest trip",
    "lowest_price": "lowest price",
}
EXAMPLE_FIELDS = {
    "origin": "New York",
    "where": "Reykjavik, Iceland",
    "travel_mode": "either",
    "flight_priority": "fewest_stops",
    "budget": "$150\u2013300/night",
    "who": "Couple",
    "must": "Walkable, No car, Great food scene",
    "when": "5 nights in June",
    "interests": "Relaxed pace, Food, Nature",
}

PROMPT = """You are an expert travel planner. Return ONLY JSON for the trip request below.

Schema:
{
  "title": "search query of about 40 characters, such as Best Walkable Hotels in Amsterdam",
  "location": "City or region, Country",
  "trip_style": {"choice": "one_base | several_stops | road_trip_home", "reason": "one short sentence"},
  "summary": "2-3 sentence overview a traveler would bookmark",
  "who": "who this trip is for",
  "best_time": "best months or season, and why",
  "length_label": "4 nights",
  "nights": 4,
  "budget_lodging": "$ per night for lodging",
  "budget_daily": "$ per day total",
  "constraints": ["constraint", "constraint", "constraint"],
  "neighborhoods": [
    {"name": "neighborhood", "why": "why stay here for this trip"}
  ],
  "hotels": [
    {"name": "real property", "why": "why it fits this theme and budget", "price_range": "$ per night", "area": "neighborhood", "url": "https://"}
  ],
  "itinerary": [
    {"day": 1, "title": "theme", "description": "2 sentences", "morning": "specific place", "afternoon": "specific place", "evening": "food or neighborhood", "tips": "practical tip", "wiki_title": "exact English Wikipedia title of the day's main sight, or empty"}
  ],
  "attractions": [
    {"name": "specific sight", "why": "one line", "tip": "one practical tip", "wiki_title": "exact English Wikipedia article title, or empty"}
  ],
  "scenic_routes": [
    {"name": "walk, drive, or train", "detail": "what you see", "distance": "distance or time"}
  ],
  "food": [
    {"name": "dish or meal", "where": "specific area or market", "note": "what to order or expect"}
  ],
  "tips": ["practical tip"],
  "map_places": [
    {"name": "Place", "city": "City", "country": "Country", "wiki_title": "exact English Wikipedia article title, or empty"}
  ],
  "faqs": [{"question": "", "answer": ""}],
  "getting_there": {
    "origin": "the traveler origin exactly as given",
    "mode_recommendation": {"mode": "fly, drive, or train", "reason": "why this mode fits the origin and the trip"},
    "best_airports": [
      {"code": "three-letter IATA code of an airport that serves THIS trip", "name": "that airport's name", "why": "why this airport fits the neighborhood"}
    ],
    "flight_options": [
      {
        "routing": "origin code to arrival code, with the connection hub when there is one",
        "airlines": "typical airlines that plausibly serve this routing",
        "travel_time": "about 11 to 14 hours",
        "stops": "nonstop or 1-stop",
        "recommended": true,
        "tradeoff": "one line, approximate, no exact price",
        "tip": "best connection hub, or a nonstop that is only seasonal"
      }
    ],
    "drive_option": {
      "route": "road or rail corridor",
      "distance": "about N miles or km",
      "hours": "about N hours",
      "scenic_stops": "one or two real stops",
      "notes": "tolls or border notes"
    },
    "ground_transfer": {
      "mode": "train, taxi, or shuttle",
      "time": "about N minutes",
      "cost": "typical range in words, not an exact fare",
      "detail": "from the arrival airport to the neighborhood where they stay"
    },
    "booking_tips": ["practical tip"]
  },
  "transport": "how to get around",
  "budget_notes": "realistic budget guidance"
}

Rules:
- Match the requested destination, origin when one is given, travel mode, trip style, length, budget, group, and must-haves. If a constraint is a poor fit (no ocean in an inland city, pets rarely allowed), say so and plan the closest honest version.
- trip_style.choice is one_base, several_stops, or road_trip_home. Choose the trip style. Use one_base when the destination is one city, island or resort area and the pace is relaxed or balanced, or the trip is short. Use several_stops when the destination is a region or country, the traveler lists several places, or the length and pace suit moving on. Use road_trip_home only when the traveler says they are driving from home and names a start. If the traveler chose a style, use it. Give a one-sentence reason.
- For one_base, the stays are in one area and days are outings from it. For several_stops, each base gets its own nights and stays, and the days move along the route.
- Budget level, when the request includes one: interpret the level relative to typical prices at this destination. Keep it cheap means the lowest-cost stays, meals and transport that still fit the must-haves. Mid-range means typical mid-priced options. Comfortable means better-located or higher-rated stays and some paid experiences. Splurge means top stays and special experiences. Use the destination's own price level, not the traveler's home prices. Do not invent prices.
- Spend more on, when the request names categories: keep the overall level, but put more of the budget into the named categories and keep the others at or below the level.
- Set budget, when the request includes an amount and currency: plan within that total for lodging, food, activities and local transport. Say when a pick would push past it. It overrides the level only where they conflict.
- If the request has no budget level and no set budget, plan a mid-range trip without saying that was the traveler's choice.
- Do not treat a missing Flight priority line as a choice. The trip form does not send one. Order flight_options by a flight priority only when the request includes that line.
- getting_there is required. getting_there.origin is the traveler's origin exactly as given.
- mode_recommendation.mode is fly, drive, or train. Respect Fly, Drive, or Either. If they chose Drive, lead with the drive and keep flights as a backup.
- best_airports: destination airports that actually serve this trip, with IATA codes and why each one fits the neighborhood they will stay in.
- flight_options: 2 or 3 routes, ordered by the traveler's flight priority. Set recommended to true on the first, best match only.
  Fewest stops: prefer a nonstop, then one connection.
  Shortest trip: prefer the lowest typical total travel time, including a connection that beats a long layover.
  Lowest price: you may suggest a secondary airport, a budget carrier, a cheaper day or season, or an open-jaw route. Use approximate language. Never invent a price.
- Each flight option needs routing (IATA codes for the real origin and arrival airports, with the hub in between, or a nonstop), typical airlines that plausibly serve it, approximate total travel time, stops written as nonstop or 1-stop, a one-line tradeoff, and a tip such as the best connection hub or a seasonal nonstop.
  The right kind of tradeoff: "saves about 3 hours but usually costs more", or "usually cheaper on a low-cost carrier into a secondary airport, and it adds a connection".
- Do not invent flight numbers, exact schedules, or exact prices. Say typical, about, or usually. Use real airports and real airlines.
- drive_option: route, distance, hours, scenic stops, and toll or border notes when the drive or train is roughly under 8 to 10 hours, or when the traveler chose Drive. Otherwise set drive_option to null.
- ground_transfer: airport (or station) to the neighborhood where they stay. Mode, typical time, and typical cost in words.
- booking_tips: 2 or 3.
- If no origin were given, write a general version instead: major gateways from the US East Coast, the US West Coast, and London or Europe, with no recommended flag. When an origin is in the request, write the origin-specific version.
- 3 real, currently operating hotels or apartments that fit the theme and budget. Name famous or long-established properties. If unsure a property fits, pick another.
- Hotel url: the official website only when you know that exact URL. Otherwise use a Google Maps search for the exact name and city: https://www.google.com/maps/search/?api=1&query=Property+Name+City . Never invent a direct URL. Do not use another property's photo or link.
- 1 or 2 neighborhoods with why they fit.
- Itinerary length matches the request. Each day has morning, afternoon, and evening with specific real places.
- 5 to 8 attractions with a one-line why and a tip. wiki_title is the exact English Wikipedia article title of THAT place, or "" if you are not sure. Never use the city article.
- 2 or 3 scenic routes or day trips with distance or time.
- 3 or 4 food highlights, 3 or 4 practical tips, 3 to 5 FAQs.
- map_places: 4 to 6 points in visit order. These are the route map.
  Fly, train, or Either: the first point is the arrival airport where the traveler lands (name and IATA code from best_airports), then the on-the-ground stops. Do not include the traveler's origin city, home airport, departure airport, or any overseas connection.
  Drive: on-the-ground stops only. Do not put the From city in map_places. The page adds that From location as the first map point, then follows these stops.
- The title is a real search query, about 34 to 44 characters, with no brand name and no poetic wording.
- State each fact once, in the section where it fits best, and do not repeat it elsewhere. A ticket name or price (an airport train pass), a warning (no luggage storage), a transit tip, or a best-time note goes in one place only: getting_there for arrival, transport for local transit, budget_notes for money, the matching day for a stop, tips for what no other section covers. Other sections may point to it in a few words without restating the detail. Do not write the same sentence into summary, tips, transport, and a day.
- Do not include a destination-wide hero image.
- JSON only.

Trip request:
"""


def _styles_version():
    if not os.path.isfile(STYLES_PATH):
        return "0"
    digest = hashlib.sha256()
    with open(STYLES_PATH, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()[:10]


STYLES_VERSION = _styles_version()
STYLES_HREF = f"/styles.css?v={STYLES_VERSION}"
TRIP_CSS_PATH = os.path.join(STATIC_DIR, "trip.css")


def _trip_css_version():
    if not os.path.isfile(TRIP_CSS_PATH):
        return "0"
    digest = hashlib.sha256()
    with open(TRIP_CSS_PATH, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()[:10]


TRIP_CSS_VERSION = _trip_css_version()
TRIP_CSS_HREF = f"/trip.css?v={TRIP_CSS_VERSION}"
SITE_CSS_PATH = os.path.join(STATIC_DIR, "site.css")


def _site_css_version():
    if not os.path.isfile(SITE_CSS_PATH):
        return "0"
    digest = hashlib.sha256()
    with open(SITE_CSS_PATH, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()[:10]


SITE_CSS_VERSION = _site_css_version()
SITE_CSS_HREF = f"/site.css?v={SITE_CSS_VERSION}"
FONTS_HTML = page_perf.fonts_html()


def site_head_html(fonts=True):
    """Fonts and the shared header/footer stylesheet, for any page's <head>."""
    link = page_perf.stylesheet_tag(SITE_CSS_HREF)
    return (FONTS_HTML if fonts else "") + link


def _default_wiki_cache():
    env = os.getenv("WIKI_CACHE")
    if env:
        return env
    if PAGES_DIR:
        return os.path.join(PAGES_DIR, "wiki_image_cache.json")
    return os.path.join(tempfile.gettempdir(), "tripassembler_wiki_cache.json")


WIKI_CACHE_PATH = _default_wiki_cache()


def load_index():
    if os.path.exists(INDEX_FILE):
        with open(INDEX_FILE) as f:
            return json.load(f)
    return []


def save_index(data):
    directory = os.path.dirname(INDEX_FILE)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(INDEX_FILE, "w") as f:
        json.dump(data, f, indent=2)


def copy_if_missing(src, dest):
    """Copy a legacy state file onto the disk. Never overwrites an existing dest."""
    if not src or not dest:
        return False
    src_abs = os.path.abspath(src)
    dest_abs = os.path.abspath(dest)
    if src_abs == dest_abs or not os.path.isfile(src_abs) or os.path.exists(dest_abs):
        return False
    directory = os.path.dirname(dest_abs)
    if directory:
        os.makedirs(directory, exist_ok=True)
    shutil.copy2(src_abs, dest_abs)
    log.info("migrated %s onto the persistent disk", os.path.basename(dest_abs))
    return True


# --- Quality gate: who may be indexed, listed or served -----------------------------
QUALITY_META_NAME = ".trip-quality.json"
LIMITER = trip_quality.Limiter()
_meta_lock = threading.Lock()
_meta_cache = {"key": None, "data": {}}
_gone_cache = {"key": None, "slugs": frozenset()}
_private_cache = {"key": None, "slugs": frozenset()}


def gone_file_path():
    return os.getenv("GONE_FILE") or os.path.join(ROOT_DIR, "content", "gone.json")


def private_file_path():
    return os.getenv("PRIVATE_FILE") or os.path.join(ROOT_DIR, "content", "private.json")


def quality_meta_path():
    # Next to the pages, so it survives a deploy the same way the pages do.
    return os.path.join(PAGES_DIR, QUALITY_META_NAME)


def load_quality_meta():
    path = quality_meta_path()
    try:
        stat = os.stat(path)
    except OSError:
        return {}
    key = (path, stat.st_mtime_ns, stat.st_size)
    if _meta_cache["key"] == key:
        return _meta_cache["data"]
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    _meta_cache["key"] = key
    _meta_cache["data"] = data
    return data


def save_quality_meta(slug, record):
    with _meta_lock:
        data = dict(load_quality_meta())
        data[slug] = record
        os.makedirs(PAGES_DIR, exist_ok=True)
        write_text_atomic(quality_meta_path(), json.dumps(data, indent=1, sort_keys=True))
        _meta_cache["key"] = None


def review_file_path():
    # Next to .trip-quality.json on the persistent disk.
    return trip_review.review_path(PAGES_DIR)


def _stat_key(path):
    try:
        stat = os.stat(path)
        return (path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (path, 0, 0)


def gone_slugs():
    """Slugs that answer 410: content/gone.json plus the delete tombstones in
    pages/.trip-review.json. Curated and legacy slugs are ignored."""
    path = gone_file_path()
    key = (_stat_key(path), _stat_key(review_file_path()), PAGES_DIR)
    if _gone_cache["key"] != key:
        protected = set(curated_slugs()) | set(legacy_slugs())
        tombstones = trip_review.deleted_slugs(PAGES_DIR) - protected
        _gone_cache["slugs"] = trip_quality.load_gone(path, protected) | tombstones
        _gone_cache["key"] = key
    return _gone_cache["slugs"]


def is_gone(slug):
    """True for a removed page. A reviewed 301 for the same slug wins."""
    slug = str(slug or "").lower()
    return slug in gone_slugs() and slug not in redirects()


def listed_private_slugs():
    """Slugs kept noindex and out of the sitemap via content/private.json."""
    path = private_file_path()
    try:
        stat = os.stat(path)
        key = (path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        key = (path, 0, 0)
    if _private_cache["key"] != key:
        protected = set(curated_slugs()) | set(legacy_slugs())
        _private_cache["slugs"] = trip_quality.load_private(path, protected)
        _private_cache["key"] = key
    return _private_cache["slugs"]


def is_listed_private(slug):
    """True for a repo-listed private page. gone and a reviewed 301 win."""
    slug = str(slug or "").lower()
    if not slug or is_gone(slug) or slug in redirects():
        return False
    return slug in listed_private_slugs()


def generated_entries(include_private=False):
    """Visitor-generated trips, newest first. The index is merged with the record
    next to the pages, so a lost index.json does not drop quality decisions.
    Entries from before the gate carry no flag and count as public."""
    meta = load_quality_meta()
    try:
        index = load_index()
    except (OSError, ValueError):
        index = []
    found = []
    seen = set()
    for item in index if isinstance(index, list) else []:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "")
        if not slug or slug in seen:
            continue
        seen.add(slug)
        entry = dict(item)
        record = meta.get(slug)
        if isinstance(record, dict):
            entry.update({k: v for k, v in record.items() if v not in (None, "")})
        found.append(entry)
    extra = []
    for slug, record in meta.items():
        if slug in seen or not isinstance(record, dict) or not record.get("visibility"):
            continue
        entry = dict(record)
        entry["slug"] = slug
        extra.append(entry)
    extra.sort(key=lambda item: -(item.get("created_ts") or 0))
    found = found + extra
    out = []
    for entry in found:
        slug = str(entry.get("slug") or "")
        if is_gone(slug) or slug in redirects():
            continue
        if is_listed_private(slug):
            entry["visibility"] = trip_quality.PRIVATE
        else:
            entry["visibility"] = trip_quality.entry_visibility(entry)
        if include_private or entry["visibility"] == trip_quality.PUBLIC:
            out.append(entry)
    return out


def disk_page_visibility(slug):
    """public or private for a page on the persistent disk. A page with no record at
    all (never in the index, never classified) is private: it was never listed."""
    if os.path.isfile(curated_path(slug)):
        return trip_quality.PUBLIC
    if is_listed_private(slug):
        return trip_quality.PRIVATE
    record = load_quality_meta().get(slug)
    if isinstance(record, dict) and record.get("visibility"):
        return trip_quality.entry_visibility(record)
    try:
        index = load_index()
    except (OSError, ValueError):
        index = []
    for item in index if isinstance(index, list) else []:
        if isinstance(item, dict) and item.get("slug") == slug:
            return trip_quality.entry_visibility(item)
    return trip_quality.PRIVATE


def esc(value):
    """HTML-escape user/LLM text and neutralize braces so str.format stays safe."""
    return html.escape(str(value or "")).replace("{", "&#123;").replace("}", "&#125;")


def safe_url(url):
    """Allow only absolute http(s) URLs; return an attribute-safe escaped string."""
    if not url:
        return ""
    url = str(url).strip()
    if url.startswith("https://") or url.startswith("http://"):
        return html.escape(url, quote=True)
    return ""


def slugify(text, max_len=70):
    text = (text or "").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:max_len].strip("-") or "trip"


def clean_field(value, limit):
    return " ".join(str(value or "").split())[:limit].strip()


def opt_text(value, limit=160):
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if text.lower() in {"none", "null", "n/a", "na", "-"}:
        return ""
    return text[:limit].strip()


def normalize_mode(value):
    key = " ".join(str(value or "").split()).lower()
    if key in {"fly", "flying", "flight", "flights"}:
        return "fly"
    if key in {"drive", "driving", "car"}:
        return "drive"
    if key in {"either", "both", "any"}:
        return "either"
    return ""


def normalize_priority(value):
    key = " ".join(str(value or "").split()).lower().replace("-", " ").replace("_", " ")
    if key in {"fewest stops", "fewest", "stops"}:
        return "fewest_stops"
    if key in {"shortest", "shortest trip", "time", "fastest"}:
        return "shortest"
    if key in {"lowest price", "lowest", "price", "cheapest"}:
        return "lowest_price"
    return ""


def split_from_to(where, origin):
    """If the destination box says 'from X to Y', fill both fields."""
    where = clean_field(where, 180)
    origin = clean_field(origin, 120)
    match = _FROM_TO_RE.match(where)
    if not match:
        return where, origin
    parsed_from = clean_field(match.group(1), 120)
    parsed_to = clean_field(match.group(2), 180)
    if parsed_to:
        where = parsed_to
    if not origin and parsed_from:
        origin = parsed_from
    return where, origin


def fields_from(
    where="",
    budget="",
    who="",
    must="",
    when="",
    interests="",
    origin="",
    travel_mode="",
    flight_priority="",
    trip_style="",
    pace="",
    budget_level="",
    spend_more="",
    budget_total="",
    budget_currency="",
):
    where, origin = split_from_to(where, origin)
    amount = trip_form.normalize_amount(budget_total)
    return {
        "origin": origin,
        "where": where,
        "travel_mode": normalize_mode(travel_mode),
        "flight_priority": normalize_priority(flight_priority),
        "budget": clean_field(budget, 240),
        "who": clean_field(who, 240),
        "must": clean_field(must, 400),
        "when": clean_field(when, 240),
        "interests": clean_field(interests, 240),
        "trip_style": trip_form.normalize_trip_style(trip_style),
        "pace": trip_form.normalize_pace(pace),
        "budget_level": trip_form.normalize_budget_level(budget_level),
        "spend_more": ",".join(trip_form.normalize_spend(spend_more)),
        "budget_total": "" if amount is None else amount,
        "budget_currency": trip_form.normalize_currency(budget_currency),
        "budget_total_raw": clean_field(budget_total, 40),
        "budget_currency_raw": clean_field(budget_currency, 12),
    }


def present_fields(fields):
    """Fill travel mode. A road trip drives from its start. Flight priority is not invented."""
    out = trip_form.apply_style_mode(fields or {})
    priority = normalize_priority(out.get("flight_priority"))
    out["flight_priority"] = priority
    if not trip_form.is_road_trip(out):
        # The new form does not send an origin unless the trip is a road trip.
        # An old link that still carries one (fly or either) is kept so it does not error.
        pass
    return out


def compose_request(
    where="",
    budget="",
    who="",
    must="",
    when="",
    interests="",
    request="",
    origin="",
    travel_mode="",
    flight_priority="",
    trip_style="",
    pace="",
    budget_level="",
    spend_more="",
    budget_total="",
    budget_currency="",
):
    """Turn the home form into one structured planner request.

    Flight priority is accepted from old clients and then dropped. The trip
    form does not send it.
    """
    del flight_priority
    mode_key = normalize_mode(travel_mode)
    mode = _MODE_LABELS.get(mode_key, "")
    pace_text = trip_form.normalize_pace(pace)
    interest_text = " ".join(str(interests or "").split())
    if pace_text and pace_text.lower() not in interest_text.lower():
        interest_text = ", ".join(bit for bit in (pace_text, interest_text) if bit)
    labeled = [
        ("Where", where),
        ("Flying or driving from", origin),
        ("Travel mode", mode),
        ("Budget", budget),
        ("Who's coming and space needed", who),
        ("Must-haves and vibe", must),
        ("Timing and other notes", when),
        ("Pace and interests", interest_text),
    ]
    labeled.extend(trip_form.prompt_lines({
        "trip_style": trip_style,
        "travel_mode": travel_mode,
        "budget_level": budget_level,
        "spend_more": spend_more,
        "budget_total": budget_total,
        "budget_currency": budget_currency,
    }))
    lines = ["Plan a trip with these constraints:"]
    wrote = False
    for label, value in labeled:
        text = " ".join(str(value or "").split())
        if text:
            wrote = True
            lines.append(f"{label}: {text}")
    extra = " ".join(str(request or "").split())
    if extra:
        wrote = True
        lines.append(extra)
    if not wrote:
        return "Plan a trip with these constraints:\nWhere: a trip"
    return "\n".join(lines)


def trip_strength(where="", budget="", who="", must="", when="", interests="", origin=""):
    """Score the details that change plan quality. Order is the next tip to show."""
    have = {
        "where": len((where or "").strip()) > 1,
        "origin": len((origin or "").strip()) > 1,
        "when": bool(_WHEN_RE.search(when or "")),
        "who": bool((who or "").strip()),
        "budget": bool((budget or "").strip()),
        "must": bool((must or "").strip() or (interests or "").strip()),
    }
    order = ["where", "origin", "when", "who", "budget", "must"]
    score = sum(1 for key in order if have[key])
    tip = _STRENGTH_DONE
    for key in order:
        if not have[key]:
            tip = _STRENGTH_TIPS[key]
            break
    return {"score": score, "tip": tip, "label": _STRENGTH_LABELS[score]}


def strength_text(strength):
    """'4 of 6 · Strong', as on the meter."""
    return f"{strength['score']} of {_STRENGTH_MAX} \u00b7 {strength['label']}"


def _form_key():
    """HMAC key for the form timestamp. Stable across restarts when a secret is set."""
    seed = os.getenv("FORM_TOKEN_SECRET") or os.getenv("OPENAI_API_KEY") or ""
    if not seed:
        seed = _FORM_FALLBACK_SEED
    return hashlib.sha256(("tripassembler-form|" + seed).encode("utf-8")).digest()


_FORM_FALLBACK_SEED = secrets.token_hex(32)


def issue_form_token(issued_at=None):
    """'<unix seconds>.<signature>' for the hidden form_ts field."""
    stamp = int(time.time() if issued_at is None else issued_at)
    sig = hmac.new(_form_key(), str(stamp).encode("ascii"), hashlib.sha256).hexdigest()[:24]
    return f"{stamp}.{sig}"


def check_form_token(token, now=None):
    """'' when the form was rendered by us long enough ago, else a reason."""
    raw = str(token or "").strip()
    match = re.fullmatch(r"(\d{9,12})\.([0-9a-f]{24})", raw)
    if not match:
        return "missing"
    stamp = int(match.group(1))
    expected = hmac.new(_form_key(), match.group(1).encode("ascii"), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(expected, match.group(2)):
        return "invalid"
    now = time.time() if now is None else now
    age = now - stamp
    if age < -60 or age > FORM_MAX_AGE_SECONDS:
        return "expired"
    if age < FORM_MIN_SECONDS:
        return "too_fast"
    return ""


def retry_query(fields):
    pairs = []
    for key in (
        "origin",
        "where",
        "travel_mode",
        "flight_priority",
        "budget",
        "who",
        "must",
        "when",
        "interests",
        "trip_style",
        "pace",
        "budget_level",
        "spend_more",
        "budget_total",
        "budget_currency",
    ):
        value = str((fields or {}).get(key) or "").strip()
        if value:
            pairs.append((key, value[:300]))
    return "/?" + urlencode(pairs) if pairs else "/"


def fill_template(doc, mapping):
    return _TOKEN_RE.sub(lambda match: mapping.get(match.group(0), match.group(0)), doc)


def _inside(path, directory):
    real = os.path.realpath(path)
    root = os.path.realpath(directory)
    return real == root or real.startswith(root + os.sep)


def legacy_slugs():
    if not os.path.isdir(LEGACY_DIR):
        return []
    slugs = []
    for name in os.listdir(LEGACY_DIR):
        if not name.endswith(".html"):
            continue
        slug = name[:-5]
        if _SLUG_RE.fullmatch(slug):
            slugs.append(slug)
    slugs.sort()
    return slugs


def curated_path(slug):
    return os.path.join(CONTENT_DIR, slug + ".json")


def curated_slugs():
    if not os.path.isdir(CONTENT_DIR):
        return []
    slugs = []
    for name in os.listdir(CONTENT_DIR):
        if not name.endswith(".json"):
            continue
        slug = name[:-5]
        if _SLUG_RE.fullmatch(slug):
            slugs.append(slug)
    slugs.sort()
    return slugs


def load_curated(slug):
    if not _SLUG_RE.fullmatch(slug or ""):
        return None
    path = curated_path(slug)
    if not os.path.isfile(path) or not _inside(path, CONTENT_DIR):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    data["slug"] = slug
    return data


_dest_cache = {"stamp": None, "groups": None}


def destination_groups():
    """Curated trips grouped by city. Cached until those files change."""
    stamp = []
    for slug in curated_slugs():
        path = curated_path(slug)
        try:
            stat = os.stat(path)
        except OSError:
            continue
        stamp.append((slug, stat.st_mtime_ns, stat.st_size))
    key = (CONTENT_DIR, tuple(stamp))
    if _dest_cache["stamp"] == key and _dest_cache["groups"] is not None:
        return _dest_cache["groups"]
    trips = []
    for slug in curated_slugs():
        data = load_curated(slug)
        if data:
            trips.append(data)
    groups = trip_seo.group_destinations(trips)
    _dest_cache["stamp"] = key
    _dest_cache["groups"] = groups
    return groups


def _with_slug(assembly, slug):
    if isinstance(assembly, dict) and assembly.get("slug"):
        return assembly
    probe = dict(assembly or {})
    probe["slug"] = slug or ""
    return probe


def relevant_image(image, assembly, slug=""):
    if not isinstance(image, dict) or not image.get("src"):
        return None
    probe = _with_slug(assembly, slug)
    if not trip_seo.image_is_relevant(image, probe):
        return None
    return image


def resolve_page_file(raw):
    """Generated page on the persistent disk, then a legacy page, else nothing."""
    name = raw[:-5] if raw.endswith(".html") else raw
    if not _SLUG_RE.fullmatch(name):
        return None
    generated = os.path.join(PAGES_DIR, name + ".html")
    legacy = os.path.join(LEGACY_DIR, name + ".html")
    if os.path.isfile(generated) and _inside(generated, PAGES_DIR):
        return generated
    if os.path.isfile(legacy) and _inside(legacy, LEGACY_DIR):
        return legacy
    return None


def _place_text(value):
    return " ".join(str(value or "").split()).strip(" ,")


def _contains_part(label, part):
    """True when part equals the label or one of its comma-separated segments.

    A landmark that merely mentions the city, such as Amsterdam Centraal
    station, still keeps Amsterdam. Only an exact repeated segment is dropped.
    """
    label = _place_text(label)
    part = _place_text(part)
    if not part or not label:
        return False
    key = part.casefold()
    if key == label.casefold():
        return True
    return any(segment.strip().casefold() == key for segment in label.split(","))


def _place_bits(*values):
    """Comma-separated place parts, dropping any part already named."""
    bits = []
    for value in values:
        for piece in str(value or "").split(","):
            text = _place_text(piece)
            if text and not _contains_part(", ".join(bits), text):
                bits.append(text)
    return bits


def _with_location(label, location, place):
    """Add the trip location only where the stop does not already name a city.

    A stop whose own city is Supetar should read 'Supetar, Croatia', not
    'Supetar, Supetar, Croatia, Split, Croatia'. A bare landmark still picks
    up the trip city so the Maps query can find it.
    """
    location = _place_text(location)
    if not location or location.casefold() in {"see request", "travel"}:
        return label
    if location.casefold() in label.casefold() or _contains_part(label, location):
        return label
    loc_bits = _place_bits(location)
    own_city = ""
    own_country = ""
    if isinstance(place, dict):
        own_city = _place_text(place.get("city") or place.get("area") or place.get("region"))
        own_country = _place_text(place.get("country"))
    if own_city and _contains_part(label, own_city):
        country = own_country or (loc_bits[-1] if len(loc_bits) > 1 else "")
        if country and not _contains_part(label, country):
            return ", ".join(_place_bits(label, country))
        return label
    missing = [bit for bit in loc_bits if not _contains_part(label, bit)]
    if not missing:
        return label
    label_bits = _place_bits(label)
    if label_bits and loc_bits and label_bits[-1].casefold() == loc_bits[-1].casefold():
        return ", ".join(_place_bits(*(label_bits[:-1] + missing + [label_bits[-1]])))
    return ", ".join(_place_bits(label, *missing))


def place_to_str(place):
    """Coerce a map_places item (string or dict) to a single label.

    City and country are omitted when the place name already contains them,
    so 'Supetar' in Supetar, Croatia does not become 'Supetar, Supetar, Croatia'.
    """
    if isinstance(place, str):
        return ", ".join(_place_bits(place))
    if isinstance(place, dict):
        name = place.get("name") or place.get("place") or place.get("title")
        city = place.get("city") or place.get("area") or place.get("region")
        country = place.get("country")
        return ", ".join(_place_bits(name, city, country))
    return ", ".join(_place_bits(place))


def _raw_items(raw_places):
    if not raw_places:
        return []
    if isinstance(raw_places, str):
        if "\n" in raw_places or " | " in raw_places or ";" in raw_places:
            return re.split(r"[\n;]| \| ", raw_places)
        return [raw_places]
    if isinstance(raw_places, (list, tuple)):
        return list(raw_places)
    return []


def _limit_records(records, max_points):
    """Keep the first and last stop. Thin the middle to the Maps waypoint cap."""
    if max_points < 1 or len(records) <= max_points:
        return records
    if max_points == 1:
        return [records[0]]
    middle = records[1:-1]
    keep = max_points - 2
    if keep <= 0 or not middle:
        return [records[0], records[-1]]
    step = len(middle) / keep
    sampled = [middle[int(i * step)] for i in range(keep)]
    out = [records[0]]
    seen = {records[0]["label"].casefold(), records[-1]["label"].casefold()}
    for item in sampled:
        key = item["label"].casefold()
        if key not in seen:
            out.append(item)
            seen.add(key)
    out.append(records[-1])
    return out


# Places that appear only as examples in PROMPT's old JSON sample. If one comes
# back for a trip that is not there, the model copied the example.
_PROMPT_EXAMPLE_PLACES = (("humberto delgado", ("lisbon", "lisboa", "portugal")),)


def _prompt_example_leak(label, location):
    text = str(label or "").casefold()
    where = str(location or "").casefold()
    return any(
        name in text and not any(word in where for word in homes)
        for name, homes in _PROMPT_EXAMPLE_PLACES
    )


def _clean_records(raw_places, location=""):
    """Stops as labels plus an optional Wikipedia title.

    Repeated place parts are dropped, and the trip location is appended only
    when the stop does not already name its own city.
    """
    location = " ".join(str(location or "").split()).strip()
    if location.lower() in {"see request", "travel"}:
        location = ""
    records = []
    seen = set()
    for item in _raw_items(raw_places):
        label = place_to_str(item)
        wiki = ""
        if isinstance(item, dict):
            wiki = opt_text(item.get("wiki_title") or item.get("image_hint"), 120)
        if not label:
            continue
        if _prompt_example_leak(label, location):
            continue
        if location and location.lower() not in label.lower():
            label = _with_location(label, location, item)
        key = re.sub(r"\s+", " ", label).casefold()
        if key in seen:
            continue
        seen.add(key)
        entry = {"label": label, "wiki_title": wiki}
        if isinstance(item, dict):
            pair = trip_geo.lat_lng(item)
            if pair:
                entry["lat"], entry["lng"] = pair
        records.append(entry)

    return _limit_records(records, MAX_WAYPOINTS + 2)


def normalize_places(raw_places, location=""):
    """
    Turn LLM map_places into a clean, de-duplicated list of 'Name, City, Country' strings.
    A string (not a list) is a common JSON mistake; never treat it as a character sequence.
    """
    return [record["label"] for record in _clean_records(raw_places, location)]


def _direction_urls(origin, destination, waypoints):
    open_url = (
        f"https://www.google.com/maps/dir/?api=1"
        f"&origin={encode_place(origin)}&destination={encode_place(destination)}"
    )
    if waypoints:
        open_url += f"&waypoints={waypoints}"
    if MAPS_KEY:
        embed = (
            f"https://www.google.com/maps/embed/v1/directions?key={MAPS_KEY}"
            f"&origin={encode_place(origin)}&destination={encode_place(destination)}"
        )
        if waypoints:
            embed += f"&waypoints={waypoints}"
        return embed, open_url
    return "", open_url


def encode_place(place):
    # Docs use unescaped commas and '+' for spaces (e.g. City+Hall,New+York,NY).
    # Still encode '|', '&', '#' and other reserved characters.
    place = re.sub(r"\s*,\s*", ",", place)
    place = re.sub(r"\s+", " ", place).strip()
    return quote(place.replace(" ", "+"), safe=",+")


def _norm_place(value):
    return " ".join(str(value or "").casefold().split())


def _place_head(value):
    return _norm_place(value).split(",")[0].strip()


def places_match(left, right):
    """True when two labels are the same place, ignoring a trailing region."""
    left_norm = _norm_place(left)
    right_norm = _norm_place(right)
    if not left_norm or not right_norm:
        return False
    if left_norm == right_norm:
        return True
    left_head, right_head = _place_head(left_norm), _place_head(right_norm)
    return left_head == right_norm or right_head == left_norm or left_head == right_head


def _mentions_place(label, place):
    if places_match(label, place):
        return True
    needle = _norm_place(place)
    if len(needle) < 3:
        return False
    text = _norm_place(label)
    return re.search(rf"(^|[^a-z0-9]){re.escape(needle)}([^a-z0-9]|$)", text) is not None


def _has_code(text, code):
    code = _norm_place(code)
    if len(code) < 3:
        return False
    return re.search(rf"(^|[^a-z0-9]){re.escape(code)}([^a-z0-9]|$)", text) is not None


def trip_route_mode(assembly):
    """'fly', 'drive', or '' when the page should not assume a drive from From.

    An explicit Fly or Drive choice wins. Either, train, or a missing mode
    follows mode_recommendation when that is fly or drive.
    """
    if not isinstance(assembly, dict):
        return ""
    block = assembly.get("getting_there") if isinstance(assembly.get("getting_there"), dict) else {}
    explicit = normalize_mode(block.get("travel_mode") or assembly.get("travel_mode"))
    if explicit in {"fly", "drive"}:
        return explicit
    recommended = ""
    recommendation = block.get("mode_recommendation")
    if isinstance(recommendation, dict):
        recommended = normalize_mode(recommendation.get("mode"))
    if recommended in {"fly", "drive"}:
        return recommended
    return ""


def arrival_airport(assembly):
    """Primary destination airport, or None when the trip does not name one."""
    if not isinstance(assembly, dict):
        return None
    block = assembly.get("getting_there") if isinstance(assembly.get("getting_there"), dict) else {}
    location = str(assembly.get("location") or "")
    for item in block.get("best_airports") or []:
        if not isinstance(item, dict):
            continue
        code = " ".join(str(item.get("code") or "").split())
        name = " ".join(str(item.get("name") or "").split())
        if not (code or name):
            continue
        if _prompt_example_leak(name, location):
            continue
        if code and name and not _has_code(name, code):
            label = f"{name} ({code})"
        else:
            label = name or code
        return {"code": code, "name": name, "label": label}
    return None


def _is_airport_point(label, airport):
    if not airport:
        return False
    text = _norm_place(label)
    if not text:
        return False
    name = _norm_place(airport.get("name"))
    head = _place_head(text)
    if name and (name == text or name == head or (len(name) >= 8 and name in text)):
        return True
    return _has_code(text, airport.get("code"))


def _without_departure(records, origin):
    """Drop the traveler's From city, and a leading departure-airport stop."""
    kept = [record for record in records if not places_match(record.get("label"), origin)]
    while kept and _mentions_place(kept[0].get("label"), origin):
        kept.pop(0)
    return kept


def map_starts_from_origin(assembly):
    return trip_route_mode(assembly) == "drive" and bool(traveler_origin(assembly))


def _is_drive_origin(assembly, *texts):
    """True when a road trip's From city is named in one of the texts.

    The country filter still runs on every pin. This only marks the start
    city so it can be put back afterwards, including when that city is in
    another country.
    """
    if not map_starts_from_origin(assembly):
        return False
    origin = traveler_origin(assembly)
    return any(_mentions_place(text, origin) for text in texts)


def route_records(assembly, records):
    """Map markers in draw order.

    Drive starts at the traveler's From location, then the stops.
    Fly starts at the arrival airport, then the stops, and never at From.
    Unknown or legacy pages with no mode also skip From. They start at the
    arrival airport when one is known, otherwise at the first itinerary stop.
    """
    ordered = []
    for record in records or []:
        if isinstance(record, dict):
            item = dict(record)
            item["label"] = " ".join(str(item.get("label") or "").split())
        else:
            item = {"label": " ".join(str(record or "").split()), "wiki_title": ""}
        if item["label"]:
            ordered.append(item)

    mode = trip_route_mode(assembly)
    origin = traveler_origin(assembly)
    airport = arrival_airport(assembly)
    if mode != "drive" and origin:
        ordered = _without_departure(ordered, origin)

    start = ""
    if mode == "drive" and origin:
        start = origin
        if not ordered:
            location = ""
            if isinstance(assembly, dict):
                location = " ".join(str(assembly.get("location") or "").split())
            if location and not places_match(location, origin):
                ordered = [{"label": location, "wiki_title": ""}]
    elif airport and mode != "drive":
        start = airport["label"]

    if start:
        already = False
        if ordered and airport and start == airport["label"] and _is_airport_point(ordered[0].get("label"), airport):
            already = True
        elif ordered and places_match(ordered[0].get("label"), start):
            already = True
        if not already:
            ordered.insert(0, {"label": start, "wiki_title": ""})
    return _limit_records(ordered, MAX_WAYPOINTS + 2)


def build_map_urls(places, location="", origin=""):
    """Return (embed_url, open_in_maps_url). embed_url is empty when no API key.

    Places are the route in order. An origin is prepended as the start and
    the other places stay on the line as waypoints. Trip pages leave origin
    empty and choose the start in route_records.
    """
    context = (location or "").strip() or "travel"
    ordered = []
    for place in places or []:
        label = " ".join(str(place or "").split())
        if label:
            ordered.append(label)
    origin = " ".join(str(origin or "").split())
    if origin and (not ordered or not places_match(ordered[0], origin)):
        ordered = [origin] + [place for place in ordered if not places_match(place, origin)]
    if len(ordered) > MAX_WAYPOINTS + 2:
        ordered = [
            record["label"]
            for record in _limit_records([{"label": place} for place in ordered], MAX_WAYPOINTS + 2)
        ]
    if not ordered:
        ordered = [context]

    if len(ordered) >= 2:
        waypoints = "|".join(encode_place(place) for place in ordered[1:-1])
        return _direction_urls(ordered[0], ordered[-1], waypoints)

    query = encode_place(ordered[0])
    open_url = f"https://www.google.com/maps/search/?api=1&query={query}"
    if MAPS_KEY:
        embed = f"https://www.google.com/maps/embed/v1/place?key={MAPS_KEY}&q={query}"
        return embed, open_url
    return "", open_url


def _wiki_host(url):
    host = (urlparse(url).hostname or "").lower()
    return host == "wikipedia.org" or host.endswith(".wikipedia.org") or host.endswith(".wikimedia.org")


def _wiki_image(src, width, height, page, title):
    src = str(src or "").strip()
    if not src.startswith("https://") or not _wiki_host(src):
        return None
    try:
        w = int(width)
        h = int(height)
    except (TypeError, ValueError):
        return None
    if w < 80 or h < 80:
        return None
    w = min(w, 2000)
    h = min(h, 2000)
    page_url = str(page or "").strip()
    if not (page_url.startswith("https://") and _wiki_host(page_url)):
        page_url = ""
    return {
        "src": src,
        "width": w,
        "height": h,
        "page": page_url,
        "title": str(title or "").strip(),
    }


def _parse_query(data):
    if not isinstance(data, dict):
        return None
    pages = (data.get("query") or {}).get("pages") or {}
    if not isinstance(pages, dict):
        return None
    # generator=search includes an index. Page ids are not relevance order, and the
    # top hit often has no thumbnail (a list or a disambiguation).
    ordered = sorted(
        (page for page in pages.values() if isinstance(page, dict)),
        key=lambda page: page.get("index") if isinstance(page.get("index"), int) else 0,
    )
    for page in ordered:
        if not isinstance(page, dict) or "missing" in page:
            continue
        props = page.get("pageprops") or {}
        if isinstance(props, dict) and "disambiguation" in props:
            continue
        thumb = page.get("thumbnail") or {}
        image = _wiki_image(
            thumb.get("source"),
            thumb.get("width"),
            thumb.get("height"),
            page.get("fullurl"),
            page.get("title"),
        )
        if image:
            return image
    return None


def wiki_client(timeout=3.0):
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=2.0),
        headers={
            "User-Agent": WIKI_UA,
            "Api-User-Agent": WIKI_UA,
            "Accept": "application/json",
        },
        follow_redirects=True,
    )


async def _get_json(http, url, params=None):
    for _attempt in range(4):
        try:
            response = await http.get(url, params=params)
        except httpx.HTTPError:
            return None
        if response.status_code in {429, 503}:
            try:
                wait = min(float(response.headers.get("retry-after") or 2), 12)
            except ValueError:
                wait = 2.0
            await asyncio.sleep(max(wait, 1.0))
            continue
        if response.status_code != 200:
            return None
        try:
            return response.json()
        except ValueError:
            return None
    return None


def _norm_title(value):
    text = str(value or "").replace("_", " ")
    return re.sub(r"\s+", " ", text).strip().casefold()


def titles_match(requested, resolved):
    """True when two Wikipedia titles are the same article name."""
    left = _norm_title(requested)
    right = _norm_title(resolved)
    return bool(left) and left == right


async def fetch_by_title(http, title):
    """Lead image of the exact article. A redirect to a different title is a miss."""
    data = await _get_json(http, WIKI_API, {
        "action": "query",
        "titles": title,
        "prop": "pageimages|info|pageprops",
        "inprop": "url",
        "pithumbsize": "640",
        "redirects": "1",
        "format": "json",
    })
    if not isinstance(data, dict):
        return None
    query = data.get("query") or {}
    for item in query.get("redirects") or []:
        if not isinstance(item, dict):
            continue
        # "NYC" -> "New York City" is a different article. Do not borrow its photo.
        if not titles_match(title, item.get("to")):
            return None
    image = _parse_query(data)
    if not image or not titles_match(title, image.get("title")):
        return None
    return image


async def fetch_summary(http, title):
    """REST summary fallback. No API key; thumbnail is whatever Wikipedia serves."""
    url = WIKI_SUMMARY + quote(title.replace(" ", "_"), safe="")
    data = await _get_json(http, url)
    if not isinstance(data, dict) or data.get("type") == "disambiguation":
        return None
    thumb = data.get("thumbnail") or {}
    desktop = (data.get("content_urls") or {}).get("desktop") or {}
    return _wiki_image(
        thumb.get("source"),
        thumb.get("width"),
        thumb.get("height"),
        desktop.get("page"),
        data.get("title") or title,
    )


async def fetch_search(http, query):
    data = await _get_json(http, WIKI_API, {
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrlimit": "5",
        "prop": "pageimages|info",
        "inprop": "url",
        "pithumbsize": "640",
        "format": "json",
    })
    return _parse_query(data)


async def lookup_image(http, wiki_title="", query=""):
    """Lead image of one exact Wikipedia article. Search is never used.

    `query` is ignored on purpose: a search can return a photo of a different place.
    """
    title = opt_text(wiki_title, 120)
    if not title:
        return None
    try:
        return await fetch_by_title(http, title)
    except Exception:
        log.info("exact wikipedia lookup failed for %s", title, exc_info=True)
        return None


# Maps, flags, logos, and icons are not trip photos. Match the file name, not the city name.
_BAD_PHOTO = re.compile(
    r"(flag[_ -]?of|(^|[_ -])flag([_ .-]|$)|logo|(^|[_ -])icon([_ .-]|$)|"
    r"locator|(^|[_ -])map([_ .-]|$)|map[_ -]of|coat[_ -]?of[_ -]?arms|satellite|"
    r"(^|[_ -])seal([_ .-]|$)|emblem|wordmark|pictogram|(^|[_ -])symbol([_ .-]|$)|"
    r"(^|[_ -])badge([_ .-]|$)|diagram|location[_ -]?map|relief[_ -]?map|orthographic|opentopo|topographic)",
    re.I,
)
_ARTICLE_TITLES = {
    "cancun": "Cancún",
    "new york": "New York City",
    "split": "Split, Croatia",
}
_THEME_WORDS = {
    "pet-friendly": "park",
    "family": "park",
    "beach": "beach",
    "nature": "nature",
    "walkable": "street",
    "romantic": "evening",
    "luxury": "architecture",
    "pool": "architecture",
    "kitchen": "market",
    "budget": "neighborhood",
}
_LANDMARK_WORDS = (
    "canal", "canals", "beach", "harbor", "harbour", "mountain", "ocean",
    "museum", "palace", "temple", "market", "garden", "bridge", "castle",
    "skyline", "waterfront", "old town", "cathedral", "mosque", "park",
)
_assignments = None
_assign_lock = None


def assignment_path():
    """Persistent record of which photo each page was given. Lives on the page disk."""
    override = os.getenv("WIKI_ASSIGNMENTS")
    if override:
        return override
    return os.path.join(PAGES_DIR, ".image-assignments.json")


def load_assignments():
    global _assignments
    if _assignments is not None:
        return _assignments
    _assignments = {"version": ASSIGN_VERSION}
    try:
        with open(assignment_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return _assignments
    if isinstance(data, dict) and data.get("version") == ASSIGN_VERSION:
        _assignments = data
    return _assignments


def save_assignments():
    if _assignments is None:
        return
    try:
        write_text_atomic(assignment_path(), json.dumps(_assignments))
    except OSError:
        log.warning("could not persist image assignments", exc_info=True)


def reset_assignments():
    global _assignments
    _assignments = {"version": ASSIGN_VERSION}
    try:
        os.remove(assignment_path())
    except OSError:
        pass


def commons_filename(src):
    """Original file name inside a Wikimedia thumbnail or file URL."""
    path = unquote(urlparse(str(src or "")).path)
    chosen = ""
    for part in (piece for piece in path.split("/") if piece):
        if re.search(r"\.(?:jpe?g|png|gif|svg|webp|tiff?)$", part, re.I) and not re.match(r"^\d+px-", part, re.I):
            chosen = part
    if not chosen:
        tail = path.rsplit("/", 1)[-1]
        chosen = re.sub(r"^\d+px-", "", tail)
    return chosen


def photo_file_key(src):
    return commons_filename(src).casefold()


def is_real_photo(src, title=""):
    """Keep JPEG photographs. Drop maps, flags, logos, icons, and SVG."""
    name = commons_filename(src) or str(title or "")
    blob = name.replace("_", " ")
    if not re.search(r"\.jpe?g$", name, re.I):
        return False
    lowered = f"{src or ''} {title or ''}".casefold()
    if ".svg" in lowered or lowered.endswith(".svg"):
        return False
    if _BAD_PHOTO.search(blob):
        return False
    return True


def _ordered_pages(data):
    pages = ((data or {}).get("query") or {}).get("pages") or {}
    if not isinstance(pages, dict):
        return []
    return sorted(
        (page for page in pages.values() if isinstance(page, dict)),
        key=lambda page: page.get("index") if isinstance(page.get("index"), int) else 0,
    )


def mentions_place(text, city):
    """True when the city name appears as whole words, in order."""
    tokens = re.findall(r"[a-z0-9]+", str(text or "").casefold())
    city_tokens = re.findall(r"[a-z0-9]+", str(city or "").casefold())
    if not tokens or not city_tokens:
        return False
    width = len(city_tokens)
    return any(tokens[index:index + width] == city_tokens for index in range(len(tokens) - width + 1))


def _https_url(src):
    src = str(src or "").strip()
    if src.startswith("//"):
        return "https:" + src
    return src


async def fetch_displayed_photos(http, title, limit=16):
    """JPEG pictures actually shown on the English Wikipedia article."""
    article = str(title or "").strip().replace(" ", "_")
    if not article:
        return []
    data = await _get_json(
        http,
        "https://en.wikipedia.org/api/rest_v1/page/media-list/" + quote(article, safe=""),
    )
    names = []
    for item in (data or {}).get("items") or []:
        if not isinstance(item, dict) or item.get("type") != "image":
            continue
        name = str(item.get("title") or "")
        if not re.search(r"\.jpe?g$", name, re.I):
            continue
        if _BAD_PHOTO.search(name.replace("_", " ")):
            continue
        names.append(name if name.lower().startswith("file:") else "File:" + name)
    # Preserve on-page order, then keep a stable unique list.
    unique = []
    seen_names = set()
    for name in names:
        key = name.casefold()
        if key in seen_names:
            continue
        seen_names.add(key)
        unique.append(name)
    unique = unique[:limit]
    if not unique:
        return []
    found = []
    seen = set()
    for start in range(0, len(unique), 8):
        info = await _get_json(http, WIKI_API, {
            "action": "query",
            "titles": "|".join(unique[start:start + 8]),
            "prop": "imageinfo",
            "iiprop": "url|mime",
            "iiurlwidth": "640",
            "format": "json",
        })
        for page in _ordered_pages(info):
            # Commons files are "missing" on en.wikipedia but still include imageinfo.
            meta = (page.get("imageinfo") or [None])[0]
            if not isinstance(meta, dict) or str(meta.get("mime") or "").lower() != "image/jpeg":
                continue
            label = str(page.get("title") or "").replace("_", " ")
            if label.lower().startswith("file:"):
                label = label[5:]
            image = _wiki_image(
                _https_url(meta.get("thumburl") or meta.get("url")),
                meta.get("thumbwidth") or meta.get("width"),
                meta.get("thumbheight") or meta.get("height"),
                meta.get("descriptionurl"),
                label,
            )
            if not image or not is_real_photo(image["src"], label):
                continue
            key = photo_file_key(image["src"])
            if not key or key in seen:
                continue
            seen.add(key)
            image["file"] = key
            found.append(image)
    return found


async def fetch_article_photos(http, title, limit=24):
    """JPEG files embedded on the city article, with file-page attribution."""
    data = await _get_json(http, WIKI_API, {
        "action": "query",
        "titles": title,
        "prop": "images",
        "imlimit": "max",
        "redirects": "1",
        "format": "json",
    })
    files = []
    for page in _ordered_pages(data):
        for item in page.get("images") or []:
            name = str(item.get("title") or "")
            if not re.search(r"\.jpe?g$", name, re.I):
                continue
            if _BAD_PHOTO.search(name.replace("_", " ")):
                continue
            files.append(name)
    files = files[:limit]
    if not files:
        return []
    found = []
    seen = set()
    merged_pages = []
    for start in range(0, len(files), 8):
        info = await _get_json(http, WIKI_API, {
            "action": "query",
            "titles": "|".join(files[start:start + 8]),
            "prop": "imageinfo",
            "iiprop": "url|mime",
            "iiurlwidth": "640",
            "format": "json",
        })
        merged_pages.extend(_ordered_pages(info))
    for page in merged_pages:
        if "missing" in page:
            continue
        meta = (page.get("imageinfo") or [None])[0]
        if not isinstance(meta, dict):
            continue
        if str(meta.get("mime") or "").lower() != "image/jpeg":
            continue
        label = str(page.get("title") or "").replace("_", " ")
        if label.lower().startswith("file:"):
            label = label[5:]
        image = _wiki_image(
            meta.get("thumburl") or meta.get("url"),
            meta.get("thumbwidth") or meta.get("width"),
            meta.get("thumbheight") or meta.get("height"),
            meta.get("descriptionurl"),
            label,
        )
        if not image or not is_real_photo(image["src"], label):
            continue
        key = photo_file_key(image["src"])
        if not key or key in seen:
            continue
        seen.add(key)
        image["file"] = key
        found.append(image)
    return found


def pool_queries(info):
    """City search plus landmarks and themes named by this page."""
    city = (info.get("city") or "").strip()
    if not city:
        text = info.get("query") or info.get("title") or ""
        return [text] if text else []
    queries = [city]
    country = (info.get("country") or "").strip()
    if country and country.casefold() != city.casefold():
        queries.append(f"{city}, {country}")
    if city.casefold() == "new york":
        queries.append("New York City")
    blob = f"{info.get('title', '')} {(info.get('slug') or '').replace('-', ' ')}".casefold()
    extras = []
    for theme in info.get("themes") or []:
        word = _THEME_WORDS.get(theme)
        if word and word not in extras:
            extras.append(word)
    for word in _LANDMARK_WORDS:
        if word in blob and word not in extras:
            extras.append(word)
    for word in extras[:4]:
        queries.append(f"{word} {city}")
    unique = []
    seen = set()
    for query in queries:
        key = query.casefold()
        if key not in seen:
            seen.add(key)
            unique.append(query)
    return unique[:6]


def location_key(info):
    city = (info.get("city") or "").strip().casefold()
    country = (info.get("country") or "").strip().casefold()
    if not city:
        return ""
    return city + "|" + country


def slug_offset(slug, size):
    if size <= 0:
        return 0
    digest = hashlib.sha256(str(slug or "").encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % size


def choose_distinct(slug, pool, taken_files):
    """Hash the slug into the pool, then walk forward to a photo nobody else has."""
    usable = [image for image in pool or [] if image.get("file") and image.get("src")]
    if not usable:
        return None
    start = slug_offset(slug, len(usable))
    for step in range(len(usable)):
        image = usable[(start + step) % len(usable)]
        if image["file"] not in taken_files:
            return image
    return None


def merge_pool(existing, extra):
    merged = list(existing or [])
    seen = {image.get("file") for image in merged if image.get("file")}
    for image in extra or []:
        key = image.get("file")
        if key and key not in seen:
            seen.add(key)
            merged.append(image)
    return merged


_CITY_LANDMARKS = {
    "amsterdam": ("canal", "jordaan", "rijksmuseum", "dam square"),
    "athens": ("acropolis", "parthenon", "plaka", "greece"),
    "bali": ("ubud", "tanah lot"),
    "banff": ("lake louise",),
    "bangkok": ("grand palace", "wat arun"),
    "barcelona": ("sagrada familia", "gothic quarter", "barceloneta"),
    "budapest": ("parliament", "danube", "buda castle"),
    "cancun": ("hotel zone", "playa"),
    "cape town": ("table mountain", "v&a waterfront"),
    "dubai": ("burj khalifa", "dubai marina"),
    "dubrovnik": ("city walls", "old town"),
    "kyoto": ("fushimi", "gion"),
    "lisbon": ("belem", "alfama"),
    "london": ("london eye", "tower bridge", "westminster"),
    "los angeles": ("hollywood", "santa monica"),
    "marrakech": ("jemaa", "medina", "marrakesh"),
    "maui": ("haleakala", "lahaina"),
    "miami": ("miami beach", "south beach"),
    "new york": ("manhattan", "central park", "times square"),
    "oahu": ("waikiki", "diamond head"),
    "osaka": ("osaka castle", "dotonbori"),
    "paris": ("eiffel", "louvre", "seine", "montmartre"),
    "phuket": ("patong",),
    "prague": ("charles bridge", "prague castle", "old town square"),
    "rome": ("colosseum", "trevi"),
    "santorini": ("oia", "caldera"),
    "singapore": ("marina bay", "merlion"),
    "split": ("diocletian",),
    "sydney": ("opera house", "harbour bridge"),
    "tokyo": ("shibuya", "shinjuku", "skytree"),
    "tulum": ("tulum ruins",),
    "vienna": ("schönbrunn", "schonbrunn", "stephansdom"),
}
_CONFUSERS = {
    "london": ("ontario", "jack london"),
    "paris": (
        "paris jackson", "paris hilton", "paris, texas", "paris texas",
        "las vegas", "bellagio", "ontario", "grand river", "villaines", "paris brest",
    ),
    "lisbon": (
        "ontario", "louisiana", "united methodist", "lisbon, on", "lisbon, la",
        "lisbon falls", "maine", "new hampshire", "lisbon, nh",
    ),
    "bali": ("myna", "ituri", "rdc", "congo"),
    "prague": ("nebraska",),
    "split": ("split pea", "split rock", "minnesota"),
    "vienna": ("illinois", "virginia", "johnson county", "west virginia"),
    "tulum": ("istanbul", "tulumcu"),
    "osaka": ("skimmer", "dragonfly"),
    "athens": ("georgia", "athens, ga"),
    "maui": ("oakland", "container ship"),
}
_ART_WORDS = re.compile(
    r"\b(painting|oil on canvas|engraving|engraved|etching|lithograph|"
    r"watercolor|watercolour|drawing|illustration|sketch|miniature|"
    r"portrait|self-portrait|artwork|coat of arms|diagram|photochrom|"
    r"chromolithograph|historic|historical|circa|banquet of the|civic guard|"
    r"vintage|woodcut|fresco|daguerreotype|invasion|uprising|"
    r"selfie|headshot|group photograph|group photo|family members|posing|puja)\b",
    re.I,
)
# A species, not a place. "Bird's-eye" cityscapes do not match these phrases.
_WILDLIFE = re.compile(
    r"\b(frog|frogs|egret|egrets|heron|herons|skimmer|dragonfly|dragonflies|"
    r"myna|genus|beetle|butterfly|butterflies|spider|spiders|snake|snakes|"
    r"lizard|lizards|gecko|varied tit|rain frog|cats?|kittens?|"
    r"whales?|dolphins?|sharks?)\b",
    re.I,
)
_WILDLIFE_CATEGORY = re.compile(
    r"\b(birds|amphibians|insects|arachnids|reptiles|moths|butterflies) of\b",
    re.I,
)
_GENERIC_FILE = re.compile(
    r"^(header|untitled|img|image|dscn?|picture|photo|wp)(?:\b|[_ .-]|\d)",
    re.I,
)
_SCENE_STOP = {
    "the", "of", "and", "in", "at", "a", "an", "from", "on", "to", "with", "for",
    "de", "la", "le", "el", "di", "da", "del", "jpg", "jpeg",
}
_OLD_CENTURY = re.compile(
    r"\b(1[6-9]th-century|century photograph|century painting)\b",
    re.I,
)


def _meta_value(ext, key):
    raw = (ext or {}).get(key)
    if isinstance(raw, dict):
        raw = raw.get("value")
    if not raw:
        return ""
    return re.sub(r"<[^>]+>", " ", str(raw))


def _years_in(text):
    return [int(year) for year in re.findall(r"(?<![0-9])(1[6-9]\d{2}|20\d{2})(?![0-9])", text or "")]


def place_terms(city, country=""):
    terms = []
    if city:
        terms.append(city)
    alias = _ARTICLE_TITLES.get((city or "").casefold(), "")
    if alias:
        terms.append(alias)
    terms.extend(_CITY_LANDMARKS.get((city or "").casefold(), ()))
    if country and city and country.casefold() == city.casefold():
        terms.append(country)
    if (country or "").casefold() in {"iceland", "singapore", "maldives"}:
        terms.append(country)
    return terms


# City name alone is shared with other towns. These also need the country or a landmark.
_AMBIGUOUS_PLACES = {
    "athens": ("greece", "hellas", "acropolis", "parthenon", "plaka", "syntagma"),
    "lisbon": ("portugal", "lisboa", "belem", "alfama", "chiado", "são jorge", "sao jorge"),
    "paris": ("france", "eiffel", "louvre", "seine", "montmartre", "notre", "parisien"),
    "london": ("england", "united kingdom", "thames", "westminster", "london eye", "tower bridge"),
    "prague": ("czechia", "czech", "praha", "charles bridge", "prague castle", "pankrac", "pankrác"),
    "vienna": ("austria", "wien", "schönbrunn", "schonbrunn", "stephansdom", "belvedere"),
    "split": ("croatia", "hrvatska", "diocletian"),
}


def _is_file_page(page):
    text = unquote(str(page or ""))
    return "File:" in text


def _scene_tokens(file_name):
    text = unquote(str(file_name or "")).casefold().replace("_", " ")
    text = re.sub(r"\.(jpe?g)$", "", text)
    text = re.sub(r"\d+", " ", text)
    return [tok for tok in re.findall(r"[a-z]{3,}", text) if tok not in _SCENE_STOP]


def _too_similar(left_name, right_name):
    """Same scene shot twice (Athens 9578/9582, Phuket DD 01/04)."""
    left, right = set(_scene_tokens(left_name)), set(_scene_tokens(right_name))
    if not left or not right:
        return False
    if len(left) <= 2 or len(right) <= 2:
        return left == right
    return len(left & right) / len(left | right) >= 0.72


def passes_quality(image, places, confusers=()):
    """Modern landscape photograph of this place. Rejects art, old photos, and mismatches."""
    title = f"{image.get('title') or ''} {image.get('file') or ''}".replace("_", " ")
    blob = f"{title} {image.get('meta_blob') or ''}"
    folded = blob.casefold()
    file_name = str(image.get("file") or "")
    if not re.search(r"\.jpe?g$", file_name, re.I):
        return False
    page = str(image.get("page") or "")
    if page and not _is_file_page(page):
        return False
    if _BAD_PHOTO.search(title) or _ART_WORDS.search(blob) or _OLD_CENTURY.search(blob):
        return False
    if _WILDLIFE.search(title):
        return False
    if _WILDLIFE_CATEGORY.search(blob) and not re.search(
        r"\b(skyline|canal|beach|palace|castle|bridge|street|square|harbour|harbor|"
        r"panorama|aerial|waterfront|temple|cathedral|mosque|tower)\b",
        title,
        re.I,
    ):
        return False
    without_old_town = re.sub(r"\bold town\b", " ", title, flags=re.I)
    if re.search(r"\b(old|historic|historical|circa)\b", without_old_town, re.I):
        return False
    if image.get("date_year") and int(image["date_year"]) < 1990:
        return False
    # A year in the file title is the picture's date. Years buried in a caption are not.
    title_years = _years_in(title)
    if title_years and min(title_years) < 1990:
        return False
    for word in confusers:
        if word and word.casefold() in folded:
            return False
    full_width = int(image.get("full_width") or 0)
    full_height = int(image.get("full_height") or 0)
    width = full_width or int(image.get("width") or 0)
    height = full_height or int(image.get("height") or 0)
    if full_width and full_width < 800:
        return False
    if width and height and (width / height) < 1.2:
        return False
    stem = re.sub(r"\.(jpe?g)$", "", file_name, flags=re.I).replace("_", " ")
    generic = bool(_GENERIC_FILE.match(stem))
    needed = list(places)
    extra = _AMBIGUOUS_PLACES.get((places[0] if places else "").casefold(), ())
    if extra:
        # Ignore the bare city name; require the country or a landmark.
        needed = [term for term in places[1:] if term] + list(extra)
    named = any(mentions_place(blob, term) for term in needed if term)
    named_in_file = any(mentions_place(stem, term) for term in needed if term)
    # Camera-dump names ("HEADER.jpg") are not a place photo unless the file name says so.
    if generic and not named_in_file:
        return False
    # The city article's lead image is of that article. Every other file must name the place.
    if image.get("trusted") and not generic:
        return True
    return named


def _image_from_info(page, lead=False):
    meta = (page.get("imageinfo") or [None])[0]
    if not isinstance(meta, dict):
        return None
    mime = str(meta.get("mime") or "").lower()
    label = str(page.get("title") or "").replace("_", " ")
    if label.lower().startswith("file:"):
        label = label[5:]
    if mime and mime != "image/jpeg" and not re.search(r"\.jpe?g$", label, re.I):
        return None
    ext = meta.get("extmetadata") or {}
    date_text = _meta_value(ext, "DateTimeOriginal") or _meta_value(ext, "DateTime")
    date_years = _years_in(date_text)
    blob = " ".join(
        _meta_value(ext, key)
        for key in ("DateTimeOriginal", "DateTime", "ObjectName", "ImageDescription", "Categories", "Artist")
    )
    image = _wiki_image(
        _https_url(meta.get("thumburl") or meta.get("url")),
        meta.get("thumbwidth") or meta.get("width"),
        meta.get("thumbheight") or meta.get("height"),
        meta.get("descriptionurl"),
        label,
    )
    if not image:
        return None
    image["file"] = photo_file_key(image["src"]) or label.casefold()
    image["full_width"] = int(meta.get("width") or 0)
    image["full_height"] = int(meta.get("height") or 0)
    image["meta_blob"] = blob
    categories = blob.casefold()
    score = 1 if lead else 0
    if "featured picture" in categories:
        score += 3
    if "quality image" in categories:
        score += 2
    image["score"] = score
    image["trusted"] = bool(lead)
    image["date_year"] = min(date_years) if date_years else 0
    return image


def _info_pages(data):
    pages = ((data or {}).get("query") or {}).get("pages") or {}
    if not isinstance(pages, dict):
        return []
    return [page for page in pages.values() if isinstance(page, dict)]


async def _imageinfo_files(http, names):
    found = []
    clean = []
    seen = set()
    for name in names:
        text = str(name or "").strip()
        if not text:
            continue
        if not text.lower().startswith("file:"):
            text = "File:" + text
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        clean.append(text)
    for start in range(0, len(clean), 6):
        data = await _get_json(http, WIKI_API, {
            "action": "query",
            "titles": "|".join(clean[start:start + 6]),
            "prop": "imageinfo",
            "iiprop": "url|size|mime|extmetadata",
            "iiurlwidth": "1280",
            "format": "json",
        })
        for page in _info_pages(data):
            image = _image_from_info(page)
            if image:
                found.append(image)
    return found


async def fetch_lead_filename(http, title):
    data = await _get_json(http, WIKI_API, {
        "action": "query",
        "titles": title,
        "prop": "pageimages",
        "pithumbsize": "1280",
        "redirects": "1",
        "format": "json",
    })
    for page in _info_pages(data):
        name = page.get("pageimage")
        if name:
            return name
    return ""


async def fetch_commons_photos(http, query):
    """Bitmap files on Commons for this search, with quality metadata attached."""
    data = await _get_json(http, "https://commons.wikimedia.org/w/api.php", {
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": "6",
        "gsrlimit": "16",
        "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata",
        "iiurlwidth": "1280",
        "format": "json",
    })
    return [image for image in (_image_from_info(page) for page in _info_pages(data)) if image]


async def fetch_search_filenames(http, query, limit=4):
    data = await _get_json(http, WIKI_API, {
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrlimit": str(limit),
        "prop": "pageimages",
        "pithumbsize": "640",
        "format": "json",
    })
    names = []
    for page in _ordered_pages(data):
        name = page.get("pageimage")
        if name:
            names.append(name)
    return names


def _drop_near_duplicates(images):
    kept = []
    for image in images:
        if any(_too_similar(image.get("file"), other.get("file")) for other in kept):
            continue
        kept.append(image)
    return kept


def _keep_quality(images, places, city, min_count=6):
    confusers = _CONFUSERS.get((city or "").casefold(), ())
    kept = {}
    rejected = set()
    for image in images:
        key = image.get("file") or ""
        if not key or key in rejected:
            continue
        if not passes_quality(image, places, confusers):
            # A metadata rejection sticks. A thin search hit can still be replaced later.
            if image.get("meta_blob") or image.get("full_width"):
                rejected.add(key)
                kept.pop(key, None)
            continue
        kept.setdefault(key, image)
    chosen = list(kept.values())
    quality = [image for image in chosen if image.get("score", 0) >= 2]
    # Prefer featured/quality photos when there are enough for every page of this city.
    if len(quality) >= max(6, int(min_count or 1)):
        chosen = quality
    chosen.sort(key=lambda image: (-int(image.get("score") or 0), image.get("file") or ""))
    return _drop_near_duplicates(chosen)


async def build_location_pool(info, extra_queries=None, timeout=6.0, min_count=6):
    city = (info.get("city") or "").strip()
    country = (info.get("country") or "").strip()
    article = _ARTICLE_TITLES.get(city.casefold(), city) if city else ""
    places = place_terms(city, country)
    queries = [f"{article or city} skyline", f"{article or city} landmark", f"{article or city} old town"]
    for theme in (info.get("themes") or [])[:2]:
        word = _THEME_WORDS.get(theme)
        if word:
            queries.append(f"{article or city} {word}")
    for query in extra_queries or []:
        text = " ".join(str(query or "").split())
        if text:
            queries.append(text)
    unique_queries = []
    seen_queries = set()
    for query in queries:
        key = query.casefold()
        if query and key not in seen_queries:
            seen_queries.add(key)
            unique_queries.append(query)
    gathered = []
    try:
        async with wiki_client(timeout=max(float(timeout or 8), 8)) as http:
            if article:
                gathered.extend(await fetch_commons_photos(http, f"{article} filetype:bitmap"))
            filenames = []
            lead = ""
            if article:
                lead = await fetch_lead_filename(http, article) or ""
                if lead:
                    filenames.append(lead)
            target = max(8, int(min_count or 1))
            if len(_keep_quality(gathered, places, city, min_count=min_count)) < target:
                # Landmark articles and Commons quality/featured sets, still one file page each.
                if article:
                    gathered.extend(await fetch_commons_photos(
                        http, f"{article} skyline OR landmark filetype:bitmap",
                    ))
                    gathered.extend(await fetch_commons_photos(
                        http, f"{article} filetype:bitmap incategory:\"Quality images\"",
                    ))
                for query in unique_queries[:4]:
                    filenames.extend(await fetch_search_filenames(http, query))
            if filenames:
                enriched = await _imageinfo_files(http, filenames)
                lead_key = unquote(lead).casefold()
                if lead_key.startswith("file:"):
                    lead_key = lead_key[5:]
                for image in enriched:
                    file_key = str(image.get("file") or "")
                    title_key = str(image.get("title") or "").replace("_", " ").casefold()
                    if lead_key and (file_key == lead_key or title_key == lead_key.replace("_", " ")):
                        image["trusted"] = True
                        image["score"] = max(int(image.get("score") or 0), 1)
                        break
                gathered.extend(enriched)
    except Exception:
        log.warning("location image pool failed", exc_info=True)
    return _keep_quality(gathered, places, city, min_count=min_count)


def _assignment_lock():
    global _assign_lock
    if _assign_lock is None:
        _assign_lock = asyncio.Lock()
    return _assign_lock


async def assign_hero_image(info, avoid_files=None, timeout=6.0, extra_queries=None):
    """Retired. Generic city heroes are not shown.

    The pool builder stays importable, but nothing on the request path selects a city photo.
    """
    return None
    slug = info.get("slug") or ""
    loc = location_key(info)
    if not slug or not loc:
        return None
    avoid = {key for key in (avoid_files or set()) if key}
    store = load_assignments()
    bucket = store.get(loc)
    if not isinstance(bucket, dict):
        bucket = {"pool": [], "assigned": {}}
    pool = [image for image in (bucket.get("pool") or []) if isinstance(image, dict)]
    assigned = bucket.get("assigned") if isinstance(bucket.get("assigned"), dict) else {}
    current = assigned.get(slug)
    if isinstance(current, dict) and current.get("src"):
        current_key = current.get("file") or photo_file_key(current.get("src"))
        if current_key and current_key not in avoid:
            remember_image(current, slug)
            return current
    if not pool or extra_queries:
        built = await build_location_pool(info, extra_queries=extra_queries, timeout=timeout)
        pool = merge_pool(pool, built)
    if not pool:
        return None
    async with _assignment_lock():
        store = load_assignments()
        bucket = store.get(loc)
        if not isinstance(bucket, dict):
            bucket = {"pool": [], "assigned": {}}
        assigned = bucket.get("assigned") if isinstance(bucket.get("assigned"), dict) else {}
        current = assigned.get(slug)
        if isinstance(current, dict) and current.get("src"):
            current_key = current.get("file") or photo_file_key(current.get("src"))
            if current_key and current_key not in avoid:
                remember_image(current, slug)
                return current
        pool = merge_pool(bucket.get("pool") or [], pool)
        taken = set(avoid)
        for other, image in assigned.items():
            if other == slug or not isinstance(image, dict):
                continue
            key = image.get("file") or photo_file_key(image.get("src"))
            if key:
                taken.add(key)
        image = choose_distinct(slug, pool, taken)
        if not image:
            return None
        assigned[slug] = image
        bucket["pool"] = pool
        bucket["assigned"] = assigned
        store[loc] = bucket
        save_assignments()
    remember_image(image, slug)
    return image


def assigned_image(slug):
    """City-pool photos are retired, including ones cached under a page slug."""
    return None
    if not slug:
        return None
    image, hit = cache_get("slug:" + slug.casefold())
    if hit and isinstance(image, dict) and image.get("src"):
        return image
    store = load_assignments()
    for bucket in store.values():
        if not isinstance(bucket, dict):
            continue
        found = (bucket.get("assigned") or {}).get(slug)
        if isinstance(found, dict) and found.get("src"):
            return found
    return None


def image_cache_key(wiki_title, query):
    title = opt_text(wiki_title, 120).casefold()
    if title:
        return "title:" + title
    text = opt_text(query, 160).casefold()
    return "search:" + text if text else ""


def _load_image_cache():
    global _cache_loaded
    if _cache_loaded:
        return
    _cache_loaded = True
    try:
        with open(WIKI_CACHE_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    now = time.time()
    for key, item in data.items():
        if not isinstance(item, dict) or not item.get("image"):
            continue
        if now - float(item.get("at") or 0) > _IMAGE_POSITIVE_TTL:
            continue
        _image_cache[key] = item


def _save_image_cache():
    try:
        directory = os.path.dirname(WIKI_CACHE_PATH)
        if directory:
            os.makedirs(directory, exist_ok=True)
        positive = {key: value for key, value in _image_cache.items() if value.get("image")}
        temporary = WIKI_CACHE_PATH + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(positive, handle)
        os.replace(temporary, WIKI_CACHE_PATH)
    except OSError:
        log.warning("could not persist wikipedia image cache", exc_info=True)


def remember_image(image, slug="", *labels):
    """Keep a positive hit under a page slug and plain-text place names."""
    if not isinstance(image, dict) or not image.get("src"):
        return
    _load_image_cache()
    now = time.time()
    changed = False
    if slug and _SLUG_RE.fullmatch(slug):
        _image_cache["slug:" + slug.casefold()] = {"at": now, "image": image}
        changed = True
    for label in labels:
        key = image_cache_key("", label)
        if not key:
            continue
        existing = _image_cache.get(key)
        if isinstance(existing, dict) and existing.get("image"):
            continue
        _image_cache[key] = {"at": now, "image": image}
        changed = True
    if changed:
        _save_image_cache()


def cache_get(key):
    _load_image_cache()
    item = _image_cache.get(key)
    if not item:
        return None, False
    age = time.time() - float(item.get("at") or 0)
    ttl = _IMAGE_POSITIVE_TTL if item.get("image") else _IMAGE_NEGATIVE_TTL
    if age > ttl:
        _image_cache.pop(key, None)
        return None, False
    return item.get("image"), True


async def resolve_images(specs, timeout=8.0):
    """Look up many images at once. Each call is capped; the whole batch is capped too."""
    _load_image_cache()
    results = {}
    groups = {}
    order = []
    for key, wiki, query in specs:
        cache_key = image_cache_key(wiki, query)
        if not cache_key:
            continue
        groups.setdefault(cache_key, {"keys": [], "wiki": wiki, "query": query})
        groups[cache_key]["keys"].append(key)
        if cache_key not in order:
            order.append(cache_key)

    pending = []
    for cache_key in order:
        image, hit = cache_get(cache_key)
        if hit:
            if image:
                for key in groups[cache_key]["keys"]:
                    results[key] = image
            continue
        pending.append(cache_key)
    pending = pending[:12]
    if not pending:
        return results

    async def one(http, cache_key):
        group = groups[cache_key]
        try:
            image = await lookup_image(http, wiki_title=group["wiki"], query=group["query"])
        except asyncio.CancelledError:
            raise
        except Exception:
            log.info("wikipedia lookup failed for %s", cache_key, exc_info=True)
            image = None
        _image_cache[cache_key] = {"at": time.time(), "image": image}
        return cache_key, image

    try:
        async with wiki_client() as http:
            sem = asyncio.Semaphore(4)

            async def limited(cache_key):
                async with sem:
                    return await one(http, cache_key)

            tasks = [asyncio.create_task(limited(cache_key)) for cache_key in pending]
            done, not_done = await asyncio.wait(tasks, timeout=timeout)
            for task in not_done:
                task.cancel()
            for task in not_done:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            for task in done:
                if task.cancelled():
                    continue
                exc = task.exception()
                if exc:
                    continue
                cache_key, image = task.result()
                if not image:
                    continue
                for key in groups[cache_key]["keys"]:
                    results[key] = image
    except Exception:
        log.warning("wikipedia image batch failed", exc_info=True)
    _save_image_cache()
    return results


def _without_used_photo(image, used):
    """Skip a photo this page already shows, unless it is the only one we found."""
    if not isinstance(image, dict) or not image.get("src"):
        return None
    key = image.get("file") or photo_file_key(image.get("src"))
    if key and key in used:
        return None
    if key:
        used.add(key)
    return image


def _exact_image(image, wiki_title):
    """Keep a photo only when it is the lead image of this exact article."""
    if not isinstance(image, dict) or not safe_url(image.get("src")):
        return None
    if not opt_text(wiki_title, 120):
        return None
    if image.get("title") and not titles_match(wiki_title, image.get("title")):
        return None
    return image


async def attach_images(assembly, records, slug=""):
    """Photos of named sights only. No destination-wide hero, and no other city's photo."""
    specs = []
    assembly.pop("hero_image", None)
    probe = _with_slug(assembly, slug)

    def wiki_ok(wiki):
        if not wiki:
            return False
        return trip_seo.image_is_relevant(
            {"title": wiki, "src": "https://example.invalid/photo.jpg"},
            probe,
        )

    for index, record in enumerate(records[:8]):
        wiki = opt_text(record.get("wiki_title"), 120) if isinstance(record, dict) else ""
        if wiki and not wiki_ok(wiki):
            record.pop("image", None)
        elif wiki and not _exact_image(record.get("image"), wiki):
            specs.append((f"stop:{index}", wiki, wiki))
        elif isinstance(record, dict) and not wiki:
            record.pop("image", None)
    itinerary = assembly.get("itinerary") if isinstance(assembly.get("itinerary"), list) else []
    for index, day in enumerate(itinerary):
        if not isinstance(day, dict):
            continue
        wiki = opt_text(day.get("wiki_title"), 120)
        if wiki and not wiki_ok(wiki):
            day.pop("image", None)
        elif wiki and not _exact_image(day.get("image"), wiki):
            specs.append((f"day:{index}", wiki, wiki))
        elif not wiki:
            day.pop("image", None)
    attractions = assembly.get("attractions") if isinstance(assembly.get("attractions"), list) else []
    for index, attraction in enumerate(attractions):
        if not isinstance(attraction, dict):
            continue
        wiki = opt_text(attraction.get("wiki_title"), 120)
        if wiki and not wiki_ok(wiki):
            attraction.pop("image", None)
        elif wiki and not _exact_image(attraction.get("image"), wiki):
            specs.append((f"attraction:{index}", wiki, wiki))
        elif not wiki:
            attraction.pop("image", None)
    try:
        found = await resolve_images(specs)
    except Exception:
        log.warning("image attachment failed", exc_info=True)
        found = {}

    def take(image, wiki):
        image = _exact_image(image, wiki)
        if image and not relevant_image(image, probe, slug):
            return None
        return image

    for index, record in enumerate(records[:8]):
        wiki = record.get("wiki_title") if isinstance(record, dict) else ""
        image = take(found.get(f"stop:{index}"), wiki) or _exact_image(
            record.get("image") if isinstance(record, dict) else None, wiki
        )
        if image and isinstance(record, dict):
            record["image"] = image
        elif isinstance(record, dict):
            record.pop("image", None)
    for index, day in enumerate(itinerary):
        if not isinstance(day, dict):
            continue
        image = take(found.get(f"day:{index}"), day.get("wiki_title")) or _exact_image(
            day.get("image"), day.get("wiki_title")
        )
        if image:
            day["image"] = image
        else:
            day.pop("image", None)
    for index, attraction in enumerate(attractions):
        if not isinstance(attraction, dict):
            continue
        image = take(found.get(f"attraction:{index}"), attraction.get("wiki_title")) or _exact_image(
            attraction.get("image"), attraction.get("wiki_title")
        )
        if image:
            attraction["image"] = image
        else:
            attraction.pop("image", None)


def photo_figure(image, alt, css_class):
    if css_class not in {"hero-photo", "day-photo"} or not trip_photos.usable_photo(image):
        return ""
    src = safe_url(image.get("src"))
    if not src:
        return ""
    try:
        width = int(image.get("width") or 640)
        height = int(image.get("height") or 480)
    except (TypeError, ValueError):
        width, height = 640, 480
    alt_text = str(image.get("title") or alt or "Trip photo")
    page = safe_url(image.get("page"))
    caption = ""
    if page:
        caption = (
            f'<figcaption><a href="{page}" target="_blank" rel="noopener noreferrer">'
            f'{esc(image.get("title") or alt_text)}</a> · Wikipedia</figcaption>'
        )
    return (
        f'<figure class="{css_class}">'
        f'<img src="{src}" width="{width}" height="{height}" alt="{esc(alt_text)}" '
        f'loading="lazy" decoding="async">'
        f"{caption}</figure>"
    )


def stop_li_html(label, image=None):
    """One route stop, with a Wikipedia thumbnail when we have one."""
    maps = "https://www.google.com/maps/search/?api=1&query=" + encode_place(label)
    thumb = ""
    attr = ""
    if trip_photos.usable_photo(image):
        src = safe_url(image.get("src"))
        if src:
            try:
                width = int(image.get("width") or 640)
                height = int(image.get("height") or 480)
            except (TypeError, ValueError):
                width, height = 640, 480
            thumb = (
                f'<img class="stop-thumb" src="{src}" width="{width}" height="{height}" '
                f'alt="{esc(image.get("title") or label)}" loading="lazy" decoding="async">'
            )
            page = safe_url(image.get("page"))
            if page:
                attr = (
                    f'<div class="wiki-attr-line"><a href="{page}" target="_blank" '
                    f'rel="noopener noreferrer">{esc(image.get("title") or label)}</a>'
                    f" · Wikipedia</div>"
                )
    # Text first, thumbnail last. CSS places the image in the right-hand column
    # so the number and the name stay aligned when a stop has no photo.
    return (
        f'<li class="stop"><div class="stop-body">'
        f'<a href="{html.escape(maps, quote=True)}" target="_blank" rel="noopener noreferrer">{esc(label)}</a>'
        f"{attr}</div>{thumb}</li>"
    )


def map_block_html(records, location, map_url, open_url, route=False):
    items = []
    for record in records:
        if isinstance(record, dict):
            label = record.get("label") or ""
            image = record.get("image")
        else:
            label = str(record or "")
            image = None
        if not label:
            continue
        items.append(stop_li_html(label, image))
    stops_html = f'<ol class="stops">{"".join(items)}</ol>' if items else ""
    iframe = ""
    if map_url:
        iframe = (
            f'<div class="map-container">'
            f'<iframe src="{html.escape(map_url, quote=True)}" allowfullscreen loading="lazy" '
            f'referrerpolicy="strict-origin-when-cross-origin" title="Itinerary route map"></iframe>'
            f"</div>"
        )
    links = []
    if open_url:
        label = "Open route in Google Maps" if route or len(records) >= 2 else "Open in Google Maps"
        links.append(
            f'<a href="{html.escape(open_url, quote=True)}" target="_blank" rel="noopener noreferrer">{label}</a>'
        )
    link_html = f'<p class="map-links">{" · ".join(links)}</p>' if links else ""
    heading = "<h2>Route map</h2>" if (iframe or stops_html) else ""
    return heading + iframe + link_html + stops_html


def _hotel_initial(name):
    text = re.sub(r"[^A-Za-z0-9]", "", str(name or ""))
    return (text[:1] or "H").upper()


def hotel_link_label(hotel):
    url = str((hotel or {}).get("url") or "")
    kind = str((hotel or {}).get("url_kind") or "")
    if "google.com/maps" in url:
        return "View on map"
    if "booking.com/searchresults" in url or "booking.com/search" in url:
        return "Search on Booking.com"
    if kind == "official":
        return "Official site"
    return "Book / View"


def hotel_media_html(hotel):
    """Official-site preview when we stored one. Otherwise a letter placeholder."""
    image = hotel.get("image") if isinstance(hotel.get("image"), dict) else {}
    src = safe_url(image.get("src") or hotel.get("image_url"))
    name = str(hotel.get("name") or "Stay")
    if src:
        alt = esc(image.get("title") or name)
        return (
            f'<img class="stay-thumb" src="{src}" width="84" height="84" alt="{alt}" '
            f'loading="lazy" decoding="async">'
        )
    return f'<div class="stay-placeholder" aria-hidden="true">{esc(_hotel_initial(name))}</div>'


def hotels_to_html(hotels):
    parts = []
    for h in hotels or []:
        if not isinstance(h, dict):
            continue
        url = safe_url(h.get("url"))
        link = ""
        if url:
            link = (
                f'<p class="stay-link"><a href="{url}" target="_blank" rel="noopener noreferrer">'
                f'{esc(hotel_link_label(h))}</a></p>'
            )
        area = str(h.get("area") or "").strip()
        price = str(h.get("price_range") or "").strip()
        meta = " · ".join(bit for bit in (area, price) if bit)
        meta_html = f'<p class="stay-meta">{esc(meta)}</p>' if meta else ""
        parts.append(
            '<article class="stay">'
            f'{hotel_media_html(h)}'
            '<div class="stay-body">'
            f'<h3>{esc(h.get("name", ""))}</h3>'
            f"{meta_html}"
            f'<p>{esc(h.get("why", ""))}</p>'
            f"{link}"
            "</div></article>"
        )
    return "".join(parts)


def _labeled_bits(pairs):
    bits = []
    for label, value in pairs:
        text = " ".join(str(value or "").split())
        if text:
            bits.append(f"<p><strong>{esc(label)}.</strong> {esc(text)}</p>")
    return "".join(bits)


def _stops_label(value):
    text = " ".join(str(value or "").split())
    low = text.lower()
    if low == "nonstop":
        return "Nonstop"
    if low in {"1-stop", "1 stop", "one stop", "one-stop"}:
        return "1-stop"
    if low == "train":
        return "Train"
    return text


def traveler_origin(assembly):
    if not isinstance(assembly, dict):
        return ""
    block = assembly.get("getting_there")
    if isinstance(block, dict):
        origin = clean_field(block.get("origin"), 120)
        if len(origin) > 1:
            return origin
    origin = clean_field(assembly.get("origin"), 120)
    return origin if len(origin) > 1 else ""


def plan_from_link(location):
    """Prefill the destination and focus From. The traveler still types an origin."""
    location = " ".join(str(location or "").split())
    if not location:
        return ""
    href = "/?" + urlencode({"where": location}) + "#plan"
    return (
        '<p class="plan-own"><a href="'
        + html.escape(href, quote=True)
        + '" aria-label="Planning from a specific city? Build your own trip">Plan trip</a></p>'
    )


def getting_there_to_html(assembly):
    """Origin-specific when a traveler origin is stored. Curated pages stay general."""
    block = assembly.get("getting_there") if isinstance(assembly, dict) else None
    transport = " ".join(str((assembly or {}).get("transport") or "").split()) if isinstance(assembly, dict) else ""
    if not isinstance(block, dict):
        if not transport:
            return ""
        return (
            '<div class="card" id="getting-around"><h2>Getting around</h2>'
            f"<p>{esc(transport)}</p></div>"
        )
    origin = traveler_origin(assembly)
    mode = normalize_mode(block.get("travel_mode") or assembly.get("travel_mode"))
    priority = normalize_priority(block.get("flight_priority") or assembly.get("flight_priority"))
    has_airports = any(
        isinstance(item, dict) and (item.get("code") or item.get("name"))
        for item in (block.get("best_airports") or [])
    )
    has_flights = any(isinstance(item, dict) and item.get("routing") for item in (block.get("flight_options") or []))
    drive = block.get("drive_option") if isinstance(block.get("drive_option"), dict) else None
    transfer = block.get("ground_transfer") if isinstance(block.get("ground_transfer"), dict) else None
    tips = [item for item in (block.get("booking_tips") or []) if str(item or "").strip()]
    recommendation = block.get("mode_recommendation")
    has_reason = isinstance(recommendation, dict) and (
        recommendation.get("reason") or recommendation.get("mode")
    )
    if not any((origin, has_airports, has_flights, drive, transfer, tips, has_reason, priority)):
        if not transport:
            return ""
        return (
            '<div class="card" id="getting-there"><h2>Getting around</h2>'
            f"<p>{esc(transport)}</p></div>"
        )

    attrs = ""
    if origin:
        attrs += f' data-origin="{esc(origin)}"'
    if priority:
        attrs += f' data-flight-priority="{esc(priority)}"'
    heading = "Getting there &amp; around" if transport else "Getting there"
    parts = [f'<div class="card getting-there" id="getting-there"{attrs}>', f"<h2>{heading}</h2>"]
    if origin:
        parts.append(f'<p class="getting-origin"><strong>From</strong> {esc(origin)}</p>')
    if priority and mode != "drive":
        parts.append(
            f'<p class="getting-priority">Optimized for: {esc(_PRIORITY_HEADER[priority])}</p>'
        )
    elif mode == "drive":
        parts.append('<p class="getting-priority">Planned as a drive</p>')
    if origin and map_starts_from_origin(assembly):
        parts.append(
            f'<p class="hint">The route map on this page starts at {esc(origin)}.</p>'
        )

    if isinstance(recommendation, dict):
        reason = " ".join(str(recommendation.get("reason") or "").split())
        rec_mode = " ".join(str(recommendation.get("mode") or "").split())
        if reason or rec_mode:
            parts.append("<h3>Recommendation</h3>")
            if rec_mode and reason:
                label = rec_mode[:1].upper() + rec_mode[1:]
                parts.append(f"<p><strong>{esc(label)}.</strong> {esc(reason)}</p>")
            else:
                parts.append(f"<p>{esc(reason or rec_mode)}</p>")

    airports = []
    for item in block.get("best_airports") or []:
        if not isinstance(item, dict):
            continue
        code = " ".join(str(item.get("code") or "").split())
        name = " ".join(str(item.get("name") or "").split())
        why = " ".join(str(item.get("why") or "").split())
        if not (code or name or why):
            continue
        label = " ".join(bit for bit in (code, name) if bit)
        line = f"<strong>{esc(label)}</strong>"
        if why:
            line += f". {esc(why)}"
        airports.append(f"<li>{line}</li>")
    if airports:
        parts.append("<h3>Airports</h3><ul>" + "".join(airports) + "</ul>")

    flights = []
    for item in block.get("flight_options") or []:
        if not isinstance(item, dict):
            continue
        routing = " ".join(str(item.get("routing") or "").split())
        if not routing:
            continue
        flag = ' <span class="rec-flag">Recommended</span>' if item.get("recommended") else ""
        meta_bits = [
            _stops_label(item.get("stops")),
            " ".join(str(item.get("travel_time") or "").split()),
            " ".join(str(item.get("airlines") or "").split()),
        ]
        meta = " · ".join(bit for bit in meta_bits if bit)
        meta_html = f'<p class="route-meta">{esc(meta)}</p>' if meta else ""
        tradeoff = " ".join(str(item.get("tradeoff") or "").split())
        trade_html = f"<p>{esc(tradeoff)}</p>" if tradeoff else ""
        tip = " ".join(str(item.get("tip") or "").split())
        tip_html = f'<p class="tip"><em>{esc(tip)}</em></p>' if tip else ""
        flights.append(
            '<article class="flight">'
            f"<p><strong>{esc(routing)}</strong>{flag}</p>"
            f"{meta_html}{trade_html}{tip_html}</article>"
        )
    if flights:
        train_too = any(
            _stops_label(item.get("stops")).lower() == "train"
            for item in (block.get("flight_options") or [])
            if isinstance(item, dict)
        )
        parts.append("<h3>" + ("Flights and trains" if train_too else "Flights") + "</h3>" + "".join(flights))

    if drive and (drive.get("route") or drive.get("hours") or drive.get("notes")):
        route = " ".join(str(drive.get("route") or "").split())
        distance = " ".join(str(drive.get("distance") or "").split())
        hours = " ".join(str(drive.get("hours") or "").split())
        scenic = " ".join(str(drive.get("scenic_stops") or "").split())
        notes = " ".join(str(drive.get("notes") or "").split())
        bits = " ".join(bit for bit in (distance, hours) if bit)
        parts.append("<h3>Driving</h3>")
        if route and bits:
            parts.append(f"<p><strong>{esc(route)}.</strong> {esc(bits)}</p>")
        elif route or bits:
            parts.append(f"<p>{esc(route or bits)}</p>")
        if scenic:
            parts.append(f"<p>{esc(scenic)}</p>")
        if notes:
            parts.append(f"<p>{esc(notes)}</p>")

    if transfer and any(str(transfer.get(key) or "").strip() for key in ("mode", "detail", "time", "cost")):
        mode_name = " ".join(str(transfer.get("mode") or "").split())
        detail = " ".join(str(transfer.get("detail") or "").split())
        time = " ".join(str(transfer.get("time") or "").split())
        cost = " ".join(str(transfer.get("cost") or "").split())
        extra = " · ".join(bit for bit in (time, cost) if bit)
        parts.append("<h3>To where you stay</h3>")
        if mode_name and detail:
            lead = f"<p><strong>{esc(mode_name)}.</strong> {esc(detail)}</p>"
        else:
            lead = f"<p>{esc(mode_name or detail)}</p>"
        parts.append(lead)
        if extra:
            parts.append(f"<p>{esc(extra)}</p>")

    tip_items = []
    for item in tips:
        text = item if isinstance(item, str) else ""
        if isinstance(item, dict):
            text = item.get("text") or item.get("tip") or ""
        text = " ".join(str(text or "").split())
        if text:
            tip_items.append(f"<li>{esc(text)}</li>")
    if tip_items:
        parts.append("<h3>Booking tips</h3><ul>" + "".join(tip_items) + "</ul>")

    if transport:
        parts.append(f'<h3 id="getting-around">Getting around</h3><p>{esc(transport)}</p>')
    parts.append(_flights_need_link(assembly))
    parts.append(plan_from_link(assembly.get("location")))
    parts.append("</div>")
    return "".join(parts)


def _flights_need_link(assembly):
    """Prefill /flights from the trip. Real dates only, and no prices."""
    if not isinstance(assembly, dict):
        return ""
    location = " ".join(str(assembly.get("location") or "").split())
    if not location:
        return ""
    traveler = assembly.get("traveler") if isinstance(assembly.get("traveler"), dict) else {}
    dates = trip_form.iso_dates(traveler.get("when") or assembly.get("when") or "")
    href = flights.flights_href(
        to=location,
        origin=traveler_origin(assembly),
        depart=dates[0] if dates else "",
        return_date=dates[1] if len(dates) > 1 else "",
        slug=str(assembly.get("slug") or ""),
    )
    return (
        '<p class="tf-flights-link">Need flights? <a href="'
        + html.escape(href, quote=True)
        + '">Search flights <span aria-hidden="true">→</span></a></p>'
    )


def selected_place_fields(fields, dest_place, dest_lat, dest_lng, origin_place, origin_lat, origin_lng):
    """Hidden autosuggest fields, kept only when they still match the typed text."""
    out = {}
    for prefix, place, lat, lng, typed_key in (
        ("dest", dest_place, dest_lat, dest_lng, "where"),
        ("origin", origin_place, origin_lat, origin_lng, "origin"),
    ):
        label = clean_field(place, 160)
        typed = clean_field((fields or {}).get(typed_key), 180)
        if not label or label.casefold() != typed.casefold():
            continue
        out[prefix + "_place"] = label
        pair = trip_geo.lat_lng({"lat": lat, "lng": lng})
        if pair:
            out[prefix + "_lat"], out[prefix + "_lng"] = pair
    return out


def _selected_place(fields, prefix):
    """The place the traveler picked from the autosuggest list, if the text
    still matches what was picked."""
    fields = fields or {}
    label = clean_field(fields.get(prefix + "_place"), 160)
    if not label:
        return None
    typed = clean_field(fields.get("where" if prefix == "dest" else "origin"), 180)
    if typed and typed.casefold() != label.casefold():
        return None
    place = {"label": label}
    pair = trip_geo.lat_lng({"lat": fields.get(prefix + "_lat"), "lng": fields.get(prefix + "_lng")})
    if pair:
        place["lat"], place["lng"] = pair
    return place


def apply_selected_places(assembly, fields):
    """Use the autosuggest picks. The destination pick fixes the trip location
    (city and country) and gives the map a destination anchor with coordinates."""
    if not isinstance(assembly, dict):
        return assembly
    dest = _selected_place(fields, "dest")
    if dest:
        assembly["location"] = dest["label"]
        if "lat" in dest:
            assembly["_destination"] = {"label": dest["label"], "lat": dest["lat"], "lng": dest["lng"]}
    origin = _selected_place(fields, "origin")
    if origin and "lat" in origin:
        assembly["_origin_place"] = {"label": origin["label"], "lat": origin["lat"], "lng": origin["lng"]}
    return assembly


def apply_traveler(assembly, fields):
    """Keep the submitted origin, mode, and flight priority on the generated trip."""
    if not isinstance(assembly, dict):
        return assembly
    fields = fields or {}
    fields = trip_form.apply_style_mode(fields)
    origin = clean_field(fields.get("origin"), 120)
    if not trip_form.is_road_trip(fields) and not origin:
        origin = ""
    mode = normalize_mode(fields.get("travel_mode")) or "either"
    priority = normalize_priority(fields.get("flight_priority"))
    chosen_style = trip_form.normalize_trip_style(fields.get("trip_style"))
    model_style = assembly.get("trip_style")
    if isinstance(model_style, dict):
        model_choice = trip_form.normalize_trip_style(model_style.get("choice") or model_style.get("style"))
        reason = clean_field(model_style.get("reason"), 200)
    else:
        model_choice = trip_form.normalize_trip_style(model_style)
        reason = ""
    style = chosen_style or model_choice
    if style:
        assembly["trip_style"] = style
        if reason and not chosen_style:
            assembly["trip_style_reason"] = reason
    block = assembly.get("getting_there")
    if not isinstance(block, dict):
        block = {}
    if origin:
        block["origin"] = origin
    block["travel_mode"] = mode
    block["flight_priority"] = priority
    flights = block.get("flight_options")
    if not isinstance(flights, list):
        flights = []
        block["flight_options"] = flights
    if flights and not any(isinstance(item, dict) and item.get("recommended") for item in flights):
        if isinstance(flights[0], dict):
            flights[0]["recommended"] = True
    if origin and not isinstance(block.get("mode_recommendation"), dict):
        if mode == "drive":
            block["mode_recommendation"] = {
                "mode": "drive",
                "reason": (
                    f"You asked to drive from {origin}. Use the drive when it is a reasonable day, "
                    "and treat flights as a backup."
                ),
            }
        else:
            block["mode_recommendation"] = {
                "mode": "fly",
                "reason": (
                    f"This plan starts in {origin}. Compare the routes below before you book. "
                    "Times and fares move with the season."
                ),
            }
    assembly["getting_there"] = block
    assembly["origin"] = origin
    assembly["travel_mode"] = mode
    assembly["flight_priority"] = priority
    apply_selected_places(assembly, fields)
    # Everything the visitor submitted, so "Change details" can reopen the form filled.
    traveler = {key: clean_field(fields.get(key), 160) for key in trip_ready.FORM_FIELDS}
    traveler.update(origin=origin, travel_mode=mode, flight_priority=priority)
    assembly["traveler"] = {key: value for key, value in traveler.items() if value}
    return assembly


def attractions_to_html(items):
    parts = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        image = item.get("image") if isinstance(item.get("image"), dict) else None
        media = ""
        attr = ""
        if trip_photos.usable_photo(image):
            src = safe_url(image.get("src"))
            alt = esc(image.get("title") or item.get("name"))
            media = (
                f'<img class="attraction-thumb" src="{src}" width="96" height="96" alt="{alt}" '
                f'loading="lazy" decoding="async" '
                f'onerror="this.parentNode.classList.add(\'no-photo\');this.remove()">'
            )
            page = safe_url(image.get("page"))
            if page:
                credit = image.get("title") or item.get("name")
                attr = (
                    f'<p class="wiki-attr-line"><a href="{page}" target="_blank" '
                    f'rel="noopener noreferrer">{esc(credit)}</a> · Wikipedia</p>'
                )
        tip = str(item.get("tip") or "").strip()
        tip_html = f'<p class="tip"><em>{esc(tip)}</em></p>' if tip else ""
        parts.append(
            '<article class="attraction">'
            f"{media}<div><h3>{esc(item.get('name'))}</h3>"
            f"<p>{esc(item.get('why'))}</p>{tip_html}{attr}</div></article>"
        )
    if not parts:
        return ""
    return '<div class="card"><h2>Top attractions</h2>' + "".join(parts) + "</div>"


def routes_to_html(items):
    parts = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        distance = str(item.get("distance") or "").strip()
        meta = f'<p class="route-meta">{esc(distance)}</p>' if distance else ""
        parts.append(
            '<article class="route"><h3>'
            f'{esc(item.get("name"))}</h3><p>{esc(item.get("detail"))}</p>{meta}</article>'
        )
    if not parts:
        return ""
    return '<div class="card"><h2>Scenic routes and day trips</h2>' + "".join(parts) + "</div>"


def food_to_html(items):
    parts = []
    for item in items or []:
        if isinstance(item, str) and item.strip():
            parts.append(f"<li>{esc(item)}</li>")
            continue
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        where = str(item.get("where") or "").strip()
        note = str(item.get("note") or "").strip()
        if not (name or note):
            continue
        line = f"<strong>{esc(name)}</strong>" if name else ""
        if where:
            line += f" — {esc(where)}"
        if note:
            line += f". {esc(note)}"
        parts.append(f"<li>{line}</li>")
    if not parts:
        return ""
    return '<div class="card"><h2>Food and drink</h2><ul>' + "".join(parts) + "</ul></div>"


def itinerary_to_html(itinerary):
    parts = []
    for d in itinerary or []:
        if not isinstance(d, dict):
            continue
        activities = d.get("activities") or []
        if isinstance(activities, str):
            activities = [activities]
        elif not isinstance(activities, list):
            activities = []
        urls = d.get("activity_urls") or []
        if not isinstance(urls, list):
            urls = []
        lis = []
        for i, activity in enumerate(activities):
            url = safe_url(urls[i] if i < len(urls) else "")
            text = esc(activity)
            if url:
                lis.append(
                    f'<li>{text} <a href="{url}" target="_blank" rel="noopener noreferrer">Info</a></li>'
                )
            else:
                lis.append(f"<li>{text}</li>")
        description = d.get("description") or ""
        desc_html = f"<p>{esc(description)}</p>" if description else ""
        periods = _labeled_bits((
            ("Morning", d.get("morning")),
            ("Afternoon", d.get("afternoon")),
            ("Evening", d.get("evening")),
        ))
        tips = d.get("tips") or ""
        tips_html = f"<p><em>{esc(tips)}</em></p>" if tips else ""
        photo = photo_figure(d.get("image"), str(d.get("title") or "Itinerary day"), "day-photo")
        # Periods and activities repeat the same plan. Show only one.
        plan_html = periods or f'<ul>{"".join(lis)}</ul>'
        parts.append(
            f'<div class="day">{photo}<h3>Day {esc(d.get("day", "?"))}: {esc(d.get("title", ""))}</h3>'
            f"{desc_html}"
            f"{plan_html}"
            f"{tips_html}</div>"
        )
    return "".join(parts)


def related_to_html(index, slug, location, limit=RELATED_LIMIT, title=""):
    """Related-trip cards. `index` is unused; the pool is legacy pages plus index.json."""
    return related_section_html(slug, title, location, limit=limit)


def build_json_ld(page_url, title, summary, location, itinerary, faqs, image_url="", slug="", published="", modified=""):
    elements = []
    for i, d in enumerate(itinerary or [], start=1):
        if not isinstance(d, dict):
            continue
        name = f"Day {d.get('day', i)}: {d.get('title', '')}".strip()
        elements.append({
            "@type": "ListItem",
            "position": i,
            "name": name,
            "description": d.get("description") or d.get("tips") or "",
        })
    trip = {
        "@type": "TouristTrip",
        "name": title,
        "description": summary,
        "touristType": "Leisure",
        "url": page_url,
        "itinerary": {
            "@type": "ItemList",
            "name": f"{title} itinerary",
            "itemListElement": elements,
        },
    }
    if image_url:
        trip["image"] = image_url
    article = {
        "@type": "Article",
        "headline": title,
        "description": summary,
        "url": page_url,
        "mainEntityOfPage": page_url,
        "author": {"@type": "Organization", "name": "TripAssembler", "url": BASE_URL + "/"},
        "publisher": {
            "@type": "Organization",
            "name": "TripAssembler",
            "url": BASE_URL + "/",
            "logo": {"@type": "ImageObject", "url": BASE_URL + "/logo-512.png"},
        },
    }
    if image_url:
        article["image"] = image_url
    if published:
        article["datePublished"] = published
    if modified:
        article["dateModified"] = modified
    graph = [
        trip,
        article,
    ]
    if location:
        graph[0]["touristDestination"] = {"@type": "Place", "name": location}
    clean_faqs = []
    for faq in faqs or []:
        if isinstance(faq, dict) and faq.get("question") and faq.get("answer"):
            clean_faqs.append({
                "@type": "Question",
                "name": str(faq["question"]),
                "acceptedAnswer": {"@type": "Answer", "text": str(faq["answer"])},
            })
    if clean_faqs:
        graph.append({"@type": "FAQPage", "mainEntity": clean_faqs})
    payload = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False)
    return payload.replace("</", "<\\/")


def faqs_to_html(faqs):
    parts = []
    for faq in faqs or []:
        if not isinstance(faq, dict) or not faq.get("question") or not faq.get("answer"):
            continue
        parts.append(f"<h3>{esc(faq['question'])}</h3><p>{esc(faq['answer'])}</p>")
    if not parts:
        return ""
    return "<h2>Planning FAQs</h2>" + "".join(parts)


def document_title(heading):
    """Search heading plus the brand suffix when the pair still fits 60 characters."""
    heading = " ".join(str(heading or "Trip").split())
    suffix = " | TripAssembler"
    if len(heading) + len(suffix) <= 60:
        return heading + suffix
    if len(heading) <= 60:
        return heading
    cut = heading[:60].rsplit(" ", 1)[0].rstrip(".,;:-")
    return cut or heading[:60]


def meta_description(summary, max_len=155):
    """A finished meta description. Never an ellipsis cut off mid-sentence."""
    text = " ".join(str(summary or "").split())
    if trip_seo._valid_meta(text, high=max_len) and len(text) >= 140:
        return text
    return trip_seo.compose_meta_description({"title": text or "Trip", "summary": text, "location": ""})


_DETAIL_KEYS = ("budget", "who", "when", "interests")


def _chip_buttons(field, options, selected, multi=False):
    chosen = {item for item in (selected or [])} if multi else ({selected} if selected else set())
    parts = []
    for option in options:
        label, value = option[0], option[1]
        aria = option[2] if len(option) > 2 else ""
        on = "true" if value in chosen else "false"
        multi_attr = ' data-multi="1"' if multi else ""
        aria_attr = f' aria-label="{html.escape(aria, quote=True)}"' if aria else ""
        parts.append(
            f'<button type="button" class="chip" data-field="{html.escape(field, quote=True)}"'
            f'{multi_attr} aria-pressed="{on}" data-label="{html.escape(label, quote=True)}" '
            f'data-value="{html.escape(value, quote=True)}"{aria_attr}>'
            f"{html.escape(label)}</button>"
        )
    return "".join(parts)


def _known_values(options):
    return {option[1].casefold() for option in options}


def _own_hidden(value, options):
    text = " ".join(str(value or "").split())
    if not text or text.casefold() in _known_values(options):
        return " hidden", "false"
    return "", "true"


def render_home(error="", values=None):
    values = present_fields(values or {})
    road = trip_form.is_road_trip(values)
    origin = values.get("origin", "") if road else ""
    mode = values.get("travel_mode") or "either"
    style = values.get("trip_style") or ""
    when = values.get("when", "")
    who = values.get("who", "")
    interests = values.get("interests", "")
    must = values.get("must", "")
    pace = values.get("pace", "")
    level = values.get("budget_level", "")
    spend = [part for part in str(values.get("spend_more") or "").split(",") if part]
    where_bad = bool(error) and "destination" in error.lower()
    start_bad = bool(error) and error == trip_form.DRIVE_START_ERROR
    amount_bad = bool(error) and error == trip_form.AMOUNT_ERROR
    currency_bad = bool(error) and error == trip_form.CURRENCY_ERROR
    when_hidden, when_expanded = _own_hidden(when, trip_form.WHEN_CHIPS)
    who_hidden, who_expanded = _own_hidden(who, trip_form.WHO_CHIPS)
    interest_values = {value.casefold() for _label, value in trip_form.INTEREST_CHIPS}
    interest_extra = [
        part.strip() for part in str(interests or "").split(",")
        if part.strip() and part.strip().casefold() not in interest_values
    ]
    interests_open = bool(interest_extra)
    dates = trip_form.iso_dates(when)
    flights_href = flights.flights_href(
        to=values.get("where", ""),
        depart=dates[0] if dates else "",
        return_date=dates[1] if len(dates) > 1 else "",
    )
    sentence = trip_form.summary_sentence({
        **values,
        "origin": origin,
        "trip_style": style,
    })
    summary_class = "is-empty" if sentence == trip_form.EMPTY_SUMMARY else "is-ready"
    summary_hidden = " hidden" if not sentence else ""
    set_open = bool(values.get("budget_total") or values.get("budget_currency") or amount_bad or currency_bad)
    currency = values.get("budget_currency") or ""
    currency_options = ['<option value="">Choose</option>']
    for code in trip_form.CURRENCIES:
        selected = " selected" if code == currency else ""
        currency_options.append(f'<option value="{code}"{selected}>{code}</option>')
    style_hints = {
        "": "",
        "one_base": "One hotel or rental, with day trips.",
        "several_stops": "Move between places during the trip. No home start needed.",
        "road_trip_home": "Drive from home, with stops along the way.",
    }
    with open(HOME_TEMPLATE, encoding="utf-8") as handle:
        doc = handle.read()
    error_html = f'<div class="hp-error" role="alert"><p>{esc(error)}</p></div>' if error else ""
    return fill_template(doc, {
        "%%ERROR%%": error_html,
        "%%HEADER%%": site_header_html(home=True, overlay=True),
        "%%BASE_URL%%": html.escape(BASE_URL, quote=True),
        "%%STYLES%%": html.escape(STYLES_HREF, quote=True),
        "%%SITE_HEAD%%": site_head_html(),
        "%%FOOTER%%": site_footer_html(),
        "%%ORIGIN%%": html.escape(origin, quote=True),
        "%%WHERE%%": html.escape(values.get("where", ""), quote=True),
        "%%WHERE_INVALID%%": "true" if where_bad else "false",
        "%%START_INVALID%%": "true" if start_bad else "false",
        "%%START_ERROR_HIDDEN%%": "" if start_bad else " hidden",
        "%%AMOUNT_INVALID%%": "true" if amount_bad else "false",
        "%%AMOUNT_ERROR_HIDDEN%%": "" if amount_bad else " hidden",
        "%%CURRENCY_INVALID%%": "true" if currency_bad else "false",
        "%%CURRENCY_ERROR_HIDDEN%%": "" if currency_bad else " hidden",
        "%%TRAVEL_MODE%%": html.escape("drive" if road else mode, quote=True),
        "%%TRIP_STYLE%%": html.escape(style, quote=True),
        "%%STYLE_HINT%%": esc(style_hints.get(style, style_hints[""])),
        "%%STYLE_HINT_HIDDEN%%": "" if style_hints.get(style, style_hints[""]) else " hidden",
        "%%PACE%%": html.escape(pace, quote=True),
        "%%BUDGET_LEVEL%%": html.escape(level, quote=True),
        "%%SPEND%%": html.escape(",".join(spend), quote=True),
        "%%BUDGET%%": html.escape(values.get("budget", ""), quote=True),
        "%%BUDGET_TOTAL%%": html.escape(values.get("budget_total", ""), quote=True),
        "%%WHO%%": html.escape(who, quote=True),
        "%%MUST%%": html.escape(must, quote=True),
        "%%WHEN%%": html.escape(when, quote=True),
        "%%INTERESTS%%": html.escape(interests, quote=True),
        "%%WHEN_CHIPS%%": _chip_buttons("when", trip_form.WHEN_CHIPS, when if when.casefold() in _known_values(trip_form.WHEN_CHIPS) else ""),
        "%%WHO_CHIPS%%": _chip_buttons("who", trip_form.WHO_CHIPS, who if who.casefold() in _known_values(trip_form.WHO_CHIPS) else ""),
        "%%PACE_CHIPS%%": _chip_buttons("pace", trip_form.PACE_CHIPS, pace),
        "%%STYLE_CHIPS%%": _chip_buttons("trip_style", (
            ("One base", "one_base"),
            ("Several stops", "several_stops"),
            ("Road trip", "road_trip_home", "Road trip from home"),
        ), style),
        "%%INTEREST_CHIPS%%": _chip_buttons("interests", trip_form.INTEREST_CHIPS, [
            part.strip() for part in interests.split(",") if part.strip()
        ], multi=True) + _chip_buttons("must", trip_form.MUST_CHIPS, [
            part.strip() for part in must.split(",") if part.strip()
        ], multi=True),
        "%%BUDGET_CHIPS%%": _chip_buttons("budget_level", trip_form.BUDGET_CHIPS, level),
        "%%SPEND_CHIPS%%": _chip_buttons("spend_more", trip_form.SPEND_CHIPS, spend, multi=True),
        "%%WHEN_OWN_HIDDEN%%": when_hidden,
        "%%WHEN_EXPANDED%%": when_expanded,
        "%%WHO_OWN_HIDDEN%%": who_hidden,
        "%%WHO_EXPANDED%%": who_expanded,
        "%%INTERESTS_OWN_HIDDEN%%": "" if interests_open else " hidden",
        "%%INTERESTS_EXPANDED%%": "true" if interests_open else "false",
        "%%DRIVE_HIDDEN%%": "" if road else " hidden",
        "%%DEST_SPAN%%": "c6" if road else "c12",
        "%%ORIGIN_DISABLED%%": "" if road else " disabled",
        "%%SET_LABEL%%": "Clear budget" if set_open else "Set budget",
        "%%SET_ARIA%%": "Remove set budget" if set_open else "Have a set budget?",
        "%%SET_EXPANDED%%": "true" if set_open else "false",
        "%%SET_HIDDEN%%": "" if set_open else " hidden",
        "%%CURRENCY_OPTIONS%%": "".join(currency_options),
        "%%SUMMARY%%": esc(sentence),
        "%%SUMMARY_CLASS%%": summary_class,
        "%%SUMMARY_HIDDEN%%": summary_hidden,
        "%%FLIGHTS_HREF%%": html.escape(flights_href, quote=True),
        "%%FORM_TS%%": html.escape(issue_form_token(), quote=True),
        "%%HONEYPOT%%": HONEYPOT_FIELD,
        "%%JSON_LD%%": home_json_ld(),
        "%%HERO_SLIDES%%": home_hero_html(),
        "%%HOME_TRIPS%%": home_trip_cards_html(),
        "%%HUB_STRIP%%": home_hub_strip_html(),
        "%%HUB_CREDIT%%": home_hub_credit_html(),
        "%%MOST_SAVED%%": most_saved_html(),
    })


def home_json_ld():
    description = (
        "Tell us your real constraints. We assemble a fresh custom comparison of the best options."
    )
    published, modified = page_dates.for_page_pair("home")
    website = {
                "@type": "WebSite",
                "name": "TripAssembler",
                "url": BASE_URL + "/",
                "description": description,
                "potentialAction": {
                    "@type": "SearchAction",
                    "target": BASE_URL + "/?where={search_term_string}",
                    "query-input": "required name=search_term_string",
                },
            }
    if published:
        website["datePublished"] = published
    if modified:
        website["dateModified"] = modified
    payload = {
        "@context": "https://schema.org",
        "@graph": [
            website,
            {
                "@type": "Organization",
                "name": "TripAssembler",
                "url": BASE_URL + "/",
                "description": "Day-by-day trip plans assembled from your constraints.",
                "logo": BASE_URL + "/logo-512.png",
            },
        ],
    }
    return json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")


BRAND_SVG = (
    '<span class="site-brand-mark" aria-hidden="true">'
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round">'
    '<path d="M4 16 12 7l8 9"/><circle cx="12" cy="18" r="1.4" fill="currentColor" stroke="none"/></svg></span>'
)
# Home form anchor. Every Plan a trip link uses this, including on the home page.
PLAN_HREF = "/#plan"
PLAN_LABEL = "Plan a trip"
HEADER_PLAN_LABEL = "Plan trip"
NAV_ITEMS = (
    ("destinations", "Destinations", "/destinations"),
    ("flights", "Flights", "/flights"),
    ("saved", "Saved", "/saved"),
    ("about", "About", "/about"),
)
_MENU_ICON = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">'
    '<path d="M4 7h16M4 12h16M4 17h16"/></svg>'
)
_HEADER_RE = re.compile(r"<header\b[^>]*>.*?</header>", re.I | re.S)
_BODY_OPEN_RE = re.compile(r"<body\b[^>]*>", re.I)


def site_header_html(home=False, active="", overlay=False):
    """One header for every page: Destinations, Saved, About, and Plan a trip.

    The brand name is a span, so each page's own title can be the h1 (on the
    home page, the hero heading). overlay sits on a hero photo.
    """
    name = '<span class="brand-name">TripAssembler</span>'
    links = []
    menu = []
    for key, label, href in NAV_ITEMS:
        current = ' aria-current="page"' if key == active else ""
        rel = ' rel="nofollow"' if href == "/saved" else ""
        links.append(f'<a href="{href}"{current}{rel}>{label}</a>')
        menu.append(f'<a href="{href}"{current}{rel}>{label}</a>')
    css = "site-header is-overlay" if overlay else "site-header"
    return (
        f'<header class="{css}">\n'
        '  <div class="site-header-inner">\n'
        '    <a class="brand site-brand" href="/">' + BRAND_SVG + name + "</a>\n"
        '    <nav class="site-nav" aria-label="Main">'
        + "".join(links)
        + f'<a class="btn header-new" href="{PLAN_HREF}" aria-label="Plan a trip">{HEADER_PLAN_LABEL}</a></nav>\n'
        '    <details class="site-menu"><summary aria-label="Menu">' + _MENU_ICON + "</summary>"
        '<nav class="site-menu-panel" aria-label="Menu">'
        + "".join(menu)
        + f'<a class="menu-plan" href="{PLAN_HREF}" aria-label="Plan a trip">{HEADER_PLAN_LABEL}</a></nav></details>\n'
        "  </div>\n"
        "</header>"
    )


def _ensure_site_css(document):
    if "/site.css" in (document or "") or "</head>" not in (document or ""):
        return document
    has_fonts = (
        "fonts.googleapis.com" in document
        or "/fonts/fraunces-latin." in document
        or "font-family:Fraunces" in document
    )
    return document.replace("</head>", site_head_html(fonts=not has_fonts) + "</head>", 1)


def ensure_site_header(document):
    """Give a stored trip page the shared header and its stylesheet."""
    header = site_header_html()
    match = _HEADER_RE.search(document or "")
    if match:
        current = match.group(0)
        if 'class="site-header' not in current or f'href="{PLAN_HREF}"' not in current:
            document = document[:match.start()] + header + document[match.end():]
        return _ensure_site_css(document)
    opened = _BODY_OPEN_RE.search(document or "")
    if opened:
        document = document[:opened.end()] + "\n" + header + document[opened.end():]
    return _ensure_site_css(document)


CRITICAL_CSS = (
    '<style>body{margin:0;background:#f8fafc;color:#0f172a;'
    'font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}</style>'
)
ICON_HTML = (
    '<div class="page-icon">'
    '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="#1e40af" stroke-width="2">'
    '<path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/>'
    '<circle cx="12" cy="10" r="3"/></svg></div>'
)

ASSEMBLY_STAGES = (
    "Reading your constraints…",
    "Picking the best area to stay…",
    "Finding stays that match…",
    "Mapping your stops…",
    "Writing your day-by-day plan…",
)

_NIGHTS_RE = re.compile(r"(\d+)\s*nights?", re.I)
_DAYS_RE = re.compile(r"(\d+)\s*days?", re.I)
_WEEKS_RE = re.compile(r"(\d+)\s*weeks?", re.I)
_ROUTE_DAY_CAP = 8


def place_label(value):
    """Short label for a route pin: 'Lisbon, Portugal' -> 'Lisbon'."""
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    return text.split(",")[0].strip()


def list_items(value):
    """Split a form field like 'Walkable, Kitchen' into unique items."""
    text = str(value or "").strip()
    if not text:
        return []
    parts = re.split(r"\s*[,;/]\s*|\s+and\s+", text, flags=re.I)
    items = []
    seen = set()
    for part in parts:
        part = " ".join(part.split()).strip(" .")
        if not part:
            continue
        key = part.casefold()
        if key in seen:
            continue
        seen.add(key)
        items.append(part)
    return items


def trip_length_days(when):
    """How many days the day-by-day plan should cover, from the When field.

    Caps at 30 so a typo does not build a huge route. 0 means we could not tell.
    """
    text = str(when or "")
    nights = _NIGHTS_RE.search(text)
    if nights:
        return max(1, min(int(nights.group(1)), 30))
    days = _DAYS_RE.search(text)
    if days:
        return max(1, min(int(days.group(1)), 30))
    weeks = _WEEKS_RE.search(text)
    if weeks:
        return max(1, min(int(weeks.group(1)) * 7, 30))
    if re.search(r"weekend", text, re.I):
        return 2
    return 0


def _day_numbers(days, cap=_ROUTE_DAY_CAP):
    days = int(days or 0)
    if days <= 0:
        return []
    if days <= cap:
        return list(range(1, days + 1))
    numbers = [1]
    inner = cap - 2
    for i in range(1, inner + 1):
        number = 1 + int(round(i * (days - 1) / (cap - 1)))
        if number not in numbers and number != days:
            numbers.append(number)
    numbers.append(days)
    return sorted(set(numbers))


def assemble_stops(fields, stops=None):
    """Route pins: From, then given stops or Day 1..N, then To."""
    fields = fields or {}
    pins = []
    origin = place_label(fields.get("origin"))
    dest = place_label(fields.get("where"))
    if origin:
        pins.append({"label": origin, "kind": "from"})
    given = []
    if isinstance(stops, list):
        given = stops
    elif isinstance((fields or {}).get("stops"), list):
        given = fields.get("stops")
    if given:
        for i, stop in enumerate(given, 1):
            if isinstance(stop, dict):
                label = place_label(stop.get("label") or stop.get("name") or stop.get("title") or "")
            else:
                label = place_label(stop)
            if not label:
                label = f"Day {i}"
            pins.append({"label": label, "kind": "stop"})
    else:
        for number in _day_numbers(trip_length_days(fields.get("when"))):
            pins.append({"label": f"Day {number}", "kind": "day"})
    if dest and dest.casefold() != origin.casefold():
        pins.append({"label": dest, "kind": "to"})
    elif dest and not pins:
        pins.append({"label": dest, "kind": "to"})
    return pins


def assemble_subupdates(fields, days=0):
    """Rotating lines for the long last step, tied to what the traveler asked for."""
    fields = fields or {}
    lines = []
    for item in list_items(fields.get("must"))[:4]:
        lines.append(f"Checking '{item}'")
    for item in list_items(fields.get("interests"))[:3]:
        lines.append(f"Weaving in {item}")
    days = int(days or 0) or trip_length_days(fields.get("when"))
    if days:
        sample = _day_numbers(days, cap=min(days, 6)) or list(range(1, days + 1))
        for number in sample:
            lines.append(f"Day {number} of {days}…")
    who = " ".join(str(fields.get("who") or "").split())
    if who:
        lines.append(f"Matching stays for {who}")
    budget = " ".join(str(fields.get("budget") or "").split())
    if budget:
        lines.append(f"Keeping to {budget}")
    return lines


def assemble_hero(where):
    """Curated destination photo for the ready moment, or None."""
    token = trip_seo.destination_token("", where or "")
    item = city_guides.city_photo(token) if token else None
    if not item:
        return None
    alt = item.get("alt") or place_label(where) or "Destination"
    return {
        "src": city_guides.photo_src(item, 1600, 900),
        "alt": alt,
        "name": item.get("name") or "",
        "handle": item.get("handle") or "",
        "item": item,
    }


def assemble_kicker(fields, days=0):
    fields = fields or {}
    origin = place_label(fields.get("origin"))
    dest = place_label(fields.get("where"))
    bits = []
    if origin and dest:
        bits.append(f"{origin} → {dest}")
    elif dest:
        bits.append(dest)
    elif origin:
        bits.append(f"From {origin}")
    days = int(days or 0) or trip_length_days(fields.get("when"))
    if days:
        bits.append(trip_seo.plural(days, "night"))
    who = " ".join(str(fields.get("who") or "").split())
    if who:
        bits.append(who)
    return " · ".join(bits)


_OLD_WIGGLE = (
    # The decorative route drawn before the Nov 30 assembling redesign (#23),
    # viewBox 0 0 420 200: two humps above the start-to-end chord, dipping back
    # to the chord in the middle. Symmetric about the midpoint.
    (36, 146),
    (78, 146), (96, 70), (132, 74),
    (176, 80), (168, 132), (214, 126),
    (260, 120), (258, 58), (300, 62),
    (338, 66), (348, 112), (384, 108),
)


def _wiggle_mapper(start, end):
    """Map the old wiggle onto the segment from start to end.

    A similarity transform (rotate + uniform scale) that sends the old
    start/end points to the given ones, so the wiggle keeps its shape and is
    symmetric about the midpoint between the two points.
    """
    ox0, oy0 = _OLD_WIGGLE[0]
    ox1, oy1 = _OLD_WIGGLE[-1]
    odx, ody = ox1 - ox0, oy1 - oy0
    olen2 = odx * odx + ody * ody
    ndx, ndy = end[0] - start[0], end[1] - start[1]
    # Complex division (ndx + i ndy) / (odx + i ody) gives scale and rotation.
    a = (ndx * odx + ndy * ody) / olen2
    b = (ndy * odx - ndx * ody) / olen2

    def place(point):
        vx, vy = point[0] - ox0, point[1] - oy0
        return (start[0] + a * vx - b * vy, start[1] + b * vx + a * vy)

    return place


def _wiggle_segments(start, end):
    place = _wiggle_mapper(start, end)
    pts = [place(p) for p in _OLD_WIGGLE]
    return [tuple(pts[3 * k:3 * k + 4]) for k in range(4)]


def _wiggle_route_path(start, end):
    """SVG path for the symmetric wiggle from start to end."""
    parts = [f"M{start[0]:.1f} {start[1]:.1f}"]
    for _p0, c1, c2, p3 in _wiggle_segments(start, end):
        parts.append(
            f"C{c1[0]:.1f} {c1[1]:.1f} {c2[0]:.1f} {c2[1]:.1f} {p3[0]:.1f} {p3[1]:.1f}"
        )
    return " ".join(parts)


def _cubic_point(seg, t):
    p0, p1, p2, p3 = seg
    m = 1 - t
    return tuple(
        m ** 3 * p0[k] + 3 * m * m * t * p1[k] + 3 * m * t * t * p2[k] + t ** 3 * p3[k]
        for k in (0, 1)
    )


def _wiggle_point_at(segments, u):
    """Point on the wiggle whose position along the start-to-end direction is u (0..1)."""
    start = segments[0][0]
    end = segments[-1][3]
    dx, dy = end[0] - start[0], end[1] - start[1]
    length2 = dx * dx + dy * dy

    def along(p):
        return ((p[0] - start[0]) * dx + (p[1] - start[1]) * dy) / length2

    samples = []
    steps = 60
    for seg in segments:
        for j in range(steps + 1):
            p = _cubic_point(seg, j / steps)
            samples.append((along(p), p))
    best = min(samples, key=lambda item: abs(item[0] - u))
    return best[1]


def assemble_route_svg(pins):
    """SVG of the traveler's route. Pins and path are unique to this trip.

    The line is the earlier symmetric wiggle between the first and last pin,
    whatever the pin count. The real pins and their labels sit on that line.
    """
    pins = list(pins or [])
    width, height = 640, 280
    pad_x = 72
    mid_y = 140
    count = len(pins)
    if count == 0:
        pins = [{"label": "Your trip", "kind": "to"}]
        count = 1
    start = (float(pad_x), float(mid_y))
    end = (float(width - pad_x), float(mid_y))
    if count == 1:
        points = [((start[0] + end[0]) / 2, mid_y)]
        path = f"M{points[0][0]:.1f} {points[0][1]:.1f}"
    else:
        segments = _wiggle_segments(start, end)
        path = _wiggle_route_path(start, end)
        points = []
        for i in range(count):
            u = i / (count - 1)
            if i == 0:
                points.append(start)
            elif i == count - 1:
                points.append(end)
            else:
                points.append(_wiggle_point_at(segments, u))
    aria = _route_aria(pins)
    guide = (
        f'<path class="route-guide" d="{path}"></path>'
        f'<path class="route-line" pathLength="100" d="{path}"></path>'
    )
    # Labels go on the outside of the curve: above the humps, below the line at
    # the ends and in the middle dip. When a label would overlap an earlier
    # label (common with many day pins on a phone, where labels are 28px in SVG
    # units), it moves to the other side of the line, then one step farther out.
    char_w = 15.5  # SVG units per character at the 28px mobile label size
    placed = []

    def label_box(cx, baseline, half):
        return (cx - half, baseline - 24, cx + half, baseline + 6)

    def overlaps_label(candidate):
        left, top, right, bottom = candidate
        return any(
            left < o[2] + 3 and right > o[0] - 3 and top < o[3] + 2 and bottom > o[1] - 2
            for o in placed
        )

    groups = []
    for i, (pin, (x, y)) in enumerate(zip(pins, points)):
        kind = pin.get("kind") or "stop"
        label = pin.get("label") or ""
        half = max(1, len(label)) * char_w / 2
        above = y < mid_y
        near = y - 28 if above else y + 32
        other = y + 32 if above else y - 28
        far = near + (-32 if above else 32)
        far_other = other + (32 if above else -32)
        label_y = near
        for baseline in (near, other, far, far_other):
            if not overlaps_label(label_box(x, baseline, half)):
                label_y = baseline
                break
        placed.append(label_box(x, label_y, half))
        groups.append(
            f'<g class="pin pin-{i + 1} pin-{esc(kind)}" data-index="{i}">'
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="8"></circle>'
            f'<circle class="pin-core" cx="{x:.1f}" cy="{y:.1f}" r="3"></circle>'
            f'<text class="pin-label" x="{x:.1f}" y="{label_y:.1f}" text-anchor="middle">'
            f"{esc(label)}</text></g>"
        )
    traveler = (
        f'<circle class="traveler" cx="0" cy="0" r="5" '
        f"style=\"offset-path: path('{path}')\"></circle>"
    )
    return (
        '<div class="route-wrap" aria-hidden="true">'
        f'<svg class="route-svg assemble-route" viewBox="0 0 {width} {height}" '
        'xmlns="http://www.w3.org/2000/svg" role="img" '
        f'aria-label="{esc(aria)}">'
        + guide
        + "".join(groups)
        + traveler
        + "</svg></div>"
    )


def _route_aria(pins):
    labels = [pin.get("label") or "" for pin in pins if pin.get("label")]
    if not labels:
        return "A route being drawn between stops"
    if len(labels) == 1:
        return f"Route to {labels[0]}"
    mid = labels[1:-1]
    if mid:
        return f"Route from {labels[0]} to {labels[-1]}, with {', '.join(mid)}"
    return f"Route from {labels[0]} to {labels[-1]}"


def assemble_config(job_id, fields, hero=None, days=0, pin_count=0):
    fields = fields or {}
    days = int(days or 0) or trip_length_days(fields.get("when"))
    payload = {
        "jobId": job_id or "",
        "stages": list(ASSEMBLY_STAGES),
        "days": days,
        "subupdates": assemble_subupdates(fields, days),
        "fadeMs": 400,
        "pinCount": int(pin_count or 0),
        "hero": None,
    }
    if hero and hero.get("src"):
        payload["hero"] = {
            "src": hero.get("src") or "",
            "alt": hero.get("alt") or "",
        }
    return payload


PROGRESS_SCRIPT = """
<script>
(function () {
  var node = document.getElementById("assembleConfig");
  var cfg = {};
  try { cfg = node ? JSON.parse(node.textContent) : {}; } catch (err) { cfg = {}; }
  var jobId = cfg.jobId || "";
  var stages = cfg.stages || [
    "Reading your constraints…",
    "Picking the best area to stay…",
    "Finding stays that match…",
    "Mapping your stops…",
    "Writing your day-by-day plan…"
  ];
  var index = 0;
  var list = document.getElementById("stageList");
  var current = document.getElementById("stageCurrent");
  var note = document.getElementById("stageNote");
  var sub = document.getElementById("stageSub");
  var line = document.querySelector(".assemble-page .route-line");
  var pins = document.querySelectorAll(".assemble-page .pin");
  var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var fadeMs = typeof cfg.fadeMs === "number" ? cfg.fadeMs : 400;
  var subTimer = null;
  var finishing = false;

  function setRoute(ratio) {
    var offset = String(100 - Math.max(0, Math.min(1, ratio)) * 100);
    if (line) {
      line.style.strokeDashoffset = reduce ? "0" : offset;
    }
    var n = pins.length;
    for (var i = 0; i < n; i++) {
      var lit = reduce || n <= 1 || (i / Math.max(1, n - 1)) <= ratio + 0.001;
      if (!reduce && n > 1 && ratio <= 0 && i === 0) lit = true;
      pins[i].classList.toggle("is-lit", lit);
    }
  }

  function startSubs() {
    if (note) note.hidden = false;
    var msgs = cfg.subupdates || [];
    if (!sub || !msgs.length) return;
    var s = 0;
    sub.hidden = false;
    function tick() {
      sub.textContent = msgs[s % msgs.length];
      s += 1;
    }
    tick();
    if (subTimer) clearInterval(subTimer);
    subTimer = setInterval(tick, reduce ? 8000 : 3200);
  }

  function paint() {
    if (list) {
      var items = list.querySelectorAll("li");
      for (var i = 0; i < items.length; i++) {
        items[i].classList.toggle("is-done", i < index);
        items[i].classList.toggle("is-on", i === index);
      }
    }
    if (current && !finishing) current.textContent = stages[index];
    var denom = Math.max(1, stages.length - 1);
    setRoute(index / denom);
    if (index === stages.length - 1) startSubs();
  }

  paint();
  var stepMs = reduce ? 4000 : 2200;
  var timer = setInterval(function () {
    if (index < stages.length - 1) {
      index += 1;
      paint();
    } else {
      clearInterval(timer);
    }
  }, stepMs);

  function showReady(redirect) {
    if (finishing) return;
    finishing = true;
    if (timer) clearInterval(timer);
    if (subTimer) clearInterval(subTimer);
    if (current) current.textContent = "Your trip is ready";
    if (note) note.hidden = true;
    if (sub) sub.hidden = true;
    setRoute(1);
    var ready = document.getElementById("assembleReady");
    function go() {
      if (typeof redirect === "string" && redirect.indexOf("/pages/") === 0) {
        window.location.href = redirect + (redirect.indexOf("?") === -1 ? "?new=1" : "&new=1");
      }
    }
    if (!ready) {
      go();
      return;
    }
    ready.hidden = false;
    if (reduce) {
      ready.classList.add("is-in");
      setTimeout(go, 50);
      return;
    }
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        ready.classList.add("is-in");
        setTimeout(go, fadeMs + 200);
      });
    });
  }

  if (!jobId) return;
  var fails = 0;
  function poll() {
    if (finishing) return;
    fetch("/api/jobs/" + jobId, {headers: {Accept: "application/json"}})
      .then(function (res) {
        if (res.status === 404) {
          window.location.reload();
          return null;
        }
        if (!res.ok) throw new Error("status");
        return res.json();
      })
      .then(function (data) {
        if (!data) return;
        fails = 0;
        if (data.status === "done" && typeof data.redirect === "string" && data.redirect.indexOf("/pages/") === 0) {
          showReady(data.redirect);
          return;
        }
        if (data.status === "error") {
          window.location.reload();
          return;
        }
        setTimeout(poll, 1500);
      })
      .catch(function () {
        fails += 1;
        if (fails > 8 && current) current.textContent = "Still working… this page will keep trying.";
        setTimeout(poll, 1500);
      });
  }
  poll();
})();
</script>
"""


def progress_panel_html(fields, stops=None):
    pins = assemble_stops(fields, stops)
    bits = []
    for i, label in enumerate(ASSEMBLY_STAGES):
        css = ' class="is-on"' if i == 0 else ""
        bits.append(f"<li{css}>{esc(label)}</li>")
    stages = "".join(bits)
    return (
        '<div class="card stage-card assemble-card">'
        + assemble_route_svg(pins)
        + '<p class="stage-current" id="stageCurrent" aria-live="polite">'
        + esc(ASSEMBLY_STAGES[0])
        + "</p>"
        + '<p class="stage-note" id="stageNote" hidden>Usually under a minute</p>'
        + '<p class="stage-sub" id="stageSub" aria-live="polite" hidden></p>'
        + '<ol class="stage-list" id="stageList">'
        + stages
        + "</ol></div>"
    )


def ready_overlay_html(hero):
    photo = ""
    credit = ""
    if hero and hero.get("src"):
        photo = (
            '<img class="assemble-ready-photo" id="readyHero" '
            f'src="{html.escape(hero["src"], quote=True)}" '
            f'alt="{esc(hero.get("alt") or "")}">'
        )
        credit = photo_credit_html(hero.get("item"), "credit")
    return (
        '<div class="assemble-ready" id="assembleReady" hidden>'
        + photo
        + '<div class="assemble-ready-veil"></div>'
        + '<p class="assemble-ready-msg">Your trip is ready</p>'
        + credit
        + "</div>"
    )


def progress_script_html(job_id, fields, hero=None, days=0, pin_count=0):
    payload = assemble_config(job_id, fields, hero=hero, days=days, pin_count=pin_count)
    encoded = json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")
    return (
        '<script type="application/json" id="assembleConfig">'
        + encoded
        + "</script>\n"
        + PROGRESS_SCRIPT
    )



def site_owner_name():
    return " ".join((os.getenv("SITE_OWNER_NAME") or "").split())


def contact_email():
    raw = " ".join((os.getenv("CONTACT_EMAIL") or "").split())
    if not raw or any(ch in raw for ch in "<>\"'\n\r"):
        return ""
    if raw.count("@") != 1:
        return ""
    local, _, domain = raw.partition("@")
    if not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        return ""
    return raw


def who_behind_html(heading="h2"):
    """A 'Who\'s behind' block. Hidden when name and email are both unset."""
    name = site_owner_name()
    email = contact_email()
    if not name and not email:
        return ""
    paragraphs = []
    if name:
        paragraphs.append(
            f"<p>TripAssembler is built by {esc(name)}, an avid world traveler. "
            "The site uses AI tools to turn your constraints into a fresh, custom trip plan: "
            "how to get there, the neighborhoods that fit, a few named places to stay, "
            "and a day-by-day itinerary.</p>"
        )
    else:
        paragraphs.append(
            "<p>TripAssembler uses AI tools to turn your constraints into a fresh, custom trip plan: "
            "how to get there, the neighborhoods that fit, a few named places to stay, "
            "and a day-by-day itinerary.</p>"
        )
    paragraphs.append(
        "<p>You say where you want to go, how long, who is coming, "
        "how you want to stay, and a budget level or a must-have such as no car, a private pool, or a published pet policy. "
        "The planner assembles a trip around those facts. You can also browse published itineraries "
        "built the same way.</p>"
    )
    if email:
        href = html.escape("mailto:" + email, quote=True)
        paragraphs.append(
            "<p>If something is wrong or out of date, write to "
            f'<a href="{href}">{esc(email)}</a>. We correct the page and update its date. '
            "If the premise was wrong, the old URL redirects to the corrected one.</p>"
        )
    return (
        f'<section id="who"><{heading}>Who&rsquo;s behind TripAssembler</{heading}>'
        + "".join(paragraphs)
        + "</section>"
    )


FAVORITES_SCRIPT = page_perf.deferred_publisher_script()


def site_footer_html():
    unsplash = html.escape(city_guides.unsplash_url(), quote=True)
    return (
        '<footer class="site-footer">'
        '<div class="site-footer-inner">'
        '<div><a class="site-brand" href="/">' + BRAND_SVG + '<span class="brand-name">TripAssembler</span></a>'
        '<p class="site-footer-tag">Custom assemblies for real travel constraints. No account to create.</p></div>'
        '<div><p class="site-footer-h">Explore</p><ul>'
        '<li><a href="/destinations">Destinations</a></li>'
        '<li><a href="/flights">Flights</a></li>'
        '<li><a href="/ai-trip-planner">AI trip planner</a></li>'
        '<li><a href="/itinerary-planner">Itinerary planner</a></li>'
        '<li><a href="/best-places">Best places to visit</a></li>'
        '<li><a href="/between">Road trip stops</a></li>'
        '<li><a href="/where-to-stay">Where to stay</a></li>'
        '<li><a href="/places">Places to visit</a></li>'
        f'<li><a href="{PLAN_HREF}">{PLAN_LABEL}</a></li>'
        '<li><a href="/saved">Saved trips</a></li></ul></div>'
        '<div><p class="site-footer-h">Site</p><ul>'
        '<li><a href="/about">About</a></li>'
        '<li><a href="/contact">Contact</a></li>'
        '<li><a href="/privacy">Privacy</a></li>'
        '<li><a href="/sitemap.xml">Sitemap</a></li></ul></div>'
        "</div>"
        '<div class="site-footer-base"><span>&copy; TripAssembler</span>'
        '<div class="site-fav">'
        '<span class="site-fav-label">On Google Search</span>'
        '<div google-add-preferred-source-btn data-theme="light" data-lang="en"></div>'
        "</div>"
        f'<span>Photos from <a href="{unsplash}">Unsplash</a> and Wikimedia Commons, credited on each image</span></div>'
        + FAVORITES_SCRIPT
        + "</footer>"
    )


ICON_LINKS = (
    '<link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">\n'
    '<link rel="apple-touch-icon" href="/apple-touch-icon.png">\n'
    '<link rel="manifest" href="/site.webmanifest">\n'
)
OG_IMAGE_ALT = "TripAssembler: Assemble the perfect trip. Your constraints, not a wish list."


def page_shell(title, body_html, head_extra="", script=""):
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        '<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        + ICON_LINKS
        + "<title>" + esc(title) + "</title>\n"
        + page_perf.stylesheet_tag(STYLES_HREF)
        + site_head_html()
        + (head_extra or "")
        + "</head>\n<body>\n"
        + site_header_html()
        + "\n"
        + body_html
        + "\n"
        + site_footer_html()
        + "\n"
        + (script or "")
        + "\n</body>\n</html>"
    )


SITE_CRITICAL_CSS = (
    "<style>body{margin:0;background:#FBF8F3;color:#1C1A17;"
    "font-family:Inter,system-ui,-apple-system,sans-serif}</style>"
)


def site_shell(title, body_html, head_extra="", script="", active="", overlay=False, robots="", body_class=""):
    """The redesigned site pages: paper background, shared header and footer."""
    robots_tag = f'<meta name="robots" content="{esc(robots)}">\n' if robots else ""
    css = "site-page" + (f" {body_class}" if body_class else "")
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        '<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        + ICON_LINKS
        + "<title>" + esc(title) + "</title>\n"
        + robots_tag
        + page_perf.stylesheet_tag(STYLES_HREF)
        + site_head_html()
        + '<link rel="preconnect" href="https://images.unsplash.com">\n'
        + (head_extra or "")
        + f'</head>\n<body class="{css}">\n'
        + site_header_html(active=active, overlay=overlay)
        + "\n"
        + body_html
        + "\n"
        + site_footer_html()
        + "\n"
        + (script or "")
        + "\n</body>\n</html>"
    )


def render_simple(title, message):
    body = (
        '<div class="container"><div class="hero"><h2>'
        + esc(title)
        + "</h2><p>"
        + esc(message)
        + '</p></div><a class="btn" href="/" aria-label="Assemble a trip">Plan trip</a></div>'
    )
    return page_shell(title + " | TripAssembler", body)


def recap_html(fields):
    rows = [
        ("From", "origin"),
        ("Where", "where"),
        ("Travel", "travel_mode"),
        ("Flight priority", "flight_priority"),
        ("Budget", "budget"),
        ("Who", "who"),
        ("Must-haves", "must"),
        ("When", "when"),
        ("Interests", "interests"),
    ]
    parts = []
    mode = normalize_mode((fields or {}).get("travel_mode"))
    for label, key in rows:
        if key == "flight_priority" and mode == "drive":
            continue
        value = str((fields or {}).get(key) or "").strip()
        if key == "travel_mode":
            value = _MODE_LABELS.get(mode, "")
        elif key == "flight_priority":
            value = _PRIORITY_LABELS.get(normalize_priority(value), "")
        if not value:
            continue
        parts.append("<dt>" + esc(label) + "</dt><dd>" + esc(value) + "</dd>")
    if not parts:
        return ""
    return '<div class="card recap"><h2>What you asked for</h2><dl>' + "".join(parts) + "</dl></div>"


def render_assembling(job, job_id=""):
    if job is None:
        heading = "This assembly isn't available"
        intro = (
            "That progress page expired — the server may have restarted. "
            "Start again and, if this browser saved a draft, your details will be filled back in."
        )
        panel = ""
        recap = ""
        actions = '<p class="btn-row"><a class="btn-pill btn-accent" href="/" aria-label="Assemble a trip">Plan trip</a></p>'
        script = ""
        head_extra = "<noscript></noscript>"
        status = 404
        page_title = heading
        overlay = ""
        kicker = ""
    elif job.get("status") == "error":
        heading = "We couldn't finish that trip"
        intro = job.get("error") or (
            "Something went wrong while assembling your trip. Your details are still here — try again."
        )
        panel = ""
        recap = recap_html(job.get("fields") or {})
        retry = html.escape(job.get("retry") or "/", quote=True)
        actions = f'<p class="btn-row"><a class="btn-pill btn-accent" href="{retry}">Try again</a></p>'
        script = ""
        head_extra = "<noscript></noscript>"
        status = 200
        page_title = heading
        overlay = ""
        kicker = assemble_kicker(job.get("fields") or {})
    else:
        fields = job.get("fields") or {}
        days = trip_length_days(fields.get("when"))
        stops = job.get("stops") if isinstance(job.get("stops"), list) else None
        hero = assemble_hero(fields.get("where"))
        heading = "Assembling your trip"
        intro = "Your page will open as soon as the plan is ready."
        panel = progress_panel_html(fields, stops)
        recap = recap_html(fields)
        actions = ""
        safe_id = job_id if re.fullmatch(r"[a-f0-9]{16}", job_id or "") else ""
        script = progress_script_html(
            safe_id, fields, hero=hero, days=days, pin_count=len(assemble_stops(fields, stops))
        )
        preload = ""
        if hero and hero.get("src"):
            preload = (
                f'<link rel="preload" as="image" href="{html.escape(hero["src"], quote=True)}">\n'
            )
        head_extra = preload + "<noscript><meta http-equiv=\"refresh\" content=\"3\"></noscript>"
        status = 200
        page_title = "Assembling your trip"
        overlay = ready_overlay_html(hero)
        kicker = assemble_kicker(fields, days)
    kicker_html = f'<p class="eyebrow assemble-kicker">{esc(kicker)}</p>' if kicker else ""
    body = (
        '<div class="assemble-page"><div class="assemble-wrap">'
        + kicker_html
        + "<h1>"
        + esc(heading)
        + "</h1><p class=\"assemble-intro\">"
        + esc(intro)
        + "</p>"
        + panel
        + recap
        + actions
        + "</div>"
        + overlay
        + "</div>"
    )
    return site_shell(
        page_title + " | TripAssembler",
        body,
        head_extra,
        script,
        robots="noindex",
    ), status

PAGE_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="icon" href="/favicon.ico" type="image/x-icon" sizes="any">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="manifest" href="/site.webmanifest">
<title>{title_tag}</title>
<meta name="description" content="{meta_desc}">
<link rel="canonical" href="{page_url}">
<meta property="og:title" content="{title_tag}">
<meta property="og:description" content="{meta_desc}">
<meta property="og:type" content="article">
<meta property="og:url" content="{page_url}">
<meta property="og:site_name" content="TripAssembler">
<meta name="twitter:title" content="{title_tag}">
<meta name="twitter:description" content="{meta_desc}">
{social_extra}
{font_head}
<link rel="stylesheet" href="{styles_href}" media="print" onload="this.media='all'">
<noscript><link rel="stylesheet" href="{styles_href}"></noscript>
<link rel="stylesheet" href="{site_css_href}" media="print" onload="this.media='all'">
<noscript><link rel="stylesheet" href="{site_css_href}"></noscript>
<link rel="stylesheet" href="{trip_css_href}" media="print" onload="this.media='all'">
<noscript><link rel="stylesheet" href="{trip_css_href}"></noscript>
<link rel="preconnect" href="https://thumb.wikimedia.org" crossorigin>
{map_head}
<script type="application/ld+json">{json_ld}</script>
{breadcrumb_ld}
</head>
<body class="{body_class}">
{header}
{hero_html}
{nav_html}
<main class="trip-layout {layout_class}">
  <div class="trip-main">
    {overview_html}
    <div class="itinerary-block" id="itinerary">
      {itinerary_html}
      {open_route_html}
    </div>
    {getting_there_html}
    {stays_html}
    {attractions_html}
    {routes_html}
    {food_html}
    {tips_html}
    {faqs_html}
    {more_city_html}
    {related_html}
    <div class="actions">
      <button type="button" data-action="print" aria-label="Print or save PDF">Print</button>
    </div>
    <div class="cta">
      <a class='btn' href='/' aria-label='Assemble another trip'>Plan trip</a>
    </div>
  </div>
  {map_aside}
</main>
{map_sheet}
{footer}
{map_script}
<!-- ta-enhanced v3 -->
</body>
</html>
"""


def hosted_og_url(slug):
    """A self-hosted share image for this trip, when one was saved under static/photos."""
    if not _SLUG_RE.fullmatch(slug or ""):
        return ""
    directory = os.path.join(STATIC_DIR, "photos")
    path = os.path.join(directory, slug + ".jpg")
    if os.path.isfile(path) and _inside(path, directory):
        return f"{BASE_URL}/photos/{slug}.jpg"
    return ""


def content_image_url(assembly, records):
    """A photo of a named sight on this page. Wrong-place images are skipped."""
    candidates = []
    card = assembly.get("card_image") if isinstance(assembly, dict) else None
    if isinstance(card, dict):
        candidates.append(card)
    for item in (assembly or {}).get("attractions") or []:
        if isinstance(item, dict):
            candidates.append(item.get("image"))
    for record in records or []:
        if isinstance(record, dict):
            candidates.append(record.get("image"))
    for day in (assembly or {}).get("itinerary") or []:
        if isinstance(day, dict):
            candidates.append(day.get("image"))
    for hotel in (assembly or {}).get("hotels") or []:
        if isinstance(hotel, dict):
            candidates.append(hotel.get("image"))
            if hotel.get("image_url"):
                candidates.append({"src": hotel.get("image_url"), "title": hotel.get("name") or ""})
    for image in candidates:
        if not isinstance(image, dict):
            continue
        src = str(image.get("src") or "")
        if not (src.startswith("https://") or src.startswith("/")):
            continue
        if not trip_seo.image_is_relevant(image, assembly or {}):
            continue
        if src.startswith("https://") and not is_real_photo(src, image.get("title") or ""):
            continue
        return src
    return ""


_OG_IMAGE_RE = re.compile(
    r'<meta[^>]+(?:property|name)\s*=\s*["\']og:image(?::secure_url)?["\'][^>]*>',
    re.I,
)
_OG_CONTENT_RE = re.compile(r'content\s*=\s*["\']([^"\']+)["\']', re.I)


def is_generic_listing_url(url):
    parsed = urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if "google." in host and "/maps" in path:
        return True
    if "booking.com" in host and "search" in path:
        return True
    return False


def _og_image_from_html(page_url, body):
    for tag in _OG_IMAGE_RE.findall(body or ""):
        found = _OG_CONTENT_RE.search(tag)
        if not found:
            continue
        src = found.group(1).strip()
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            parsed = urlparse(page_url)
            src = f"{parsed.scheme}://{parsed.netloc}{src}"
        if src.startswith("https://") or src.startswith("http://"):
            return src
    return ""


async def fetch_hotel_image(http, url):
    """og:image from a hotel's own page, and only if that image itself loads."""
    if is_generic_listing_url(url) or not safe_url(url):
        return None
    try:
        response = await http.get(url, headers={"User-Agent": WIKI_UA, "Accept": "text/html"})
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    src = _og_image_from_html(str(response.url), response.text[:200000])
    if not src or not safe_url(src):
        return None
    try:
        image = await http.get(src, headers={"User-Agent": WIKI_UA, "Accept": "image/*"})
    except httpx.HTTPError:
        return None
    if image.status_code != 200:
        return None
    ctype = (image.headers.get("content-type") or "").lower()
    if ctype and not ctype.startswith("image/"):
        return None
    if len(image.content) < 800:
        return None
    return {"src": src, "title": ""}


async def attach_hotel_images(hotels, timeout=6.0):
    """Store a preview only when the property's own page exposes an og:image."""
    if not FETCH_HOTEL_IMAGES:
        return
    pending = []
    for hotel in hotels or []:
        if not isinstance(hotel, dict):
            continue
        if isinstance(hotel.get("image"), dict) and hotel["image"].get("src"):
            continue
        if hotel.get("url_kind") != "official":
            continue
        pending.append(hotel)
    if not pending:
        return
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=2.0), follow_redirects=True) as http:
            async def one(hotel):
                image = await fetch_hotel_image(http, hotel.get("url"))
                if image:
                    image["title"] = str(hotel.get("name") or "Stay")
                    hotel["image"] = image
                    hotel["image_url"] = image["src"]

            tasks = [asyncio.create_task(one(hotel)) for hotel in pending[:4]]
            done, not_done = await asyncio.wait(tasks, timeout=timeout)
            for task in not_done:
                task.cancel()
    except Exception:
        log.info("hotel image lookup failed", exc_info=True)


def breadcrumb_parts(slug, title, location):
    token = trip_seo.destination_token(slug, location)
    profile = trip_seo.city_profile(token) if token else {}
    city = profile.get("display") or ""
    groups = destination_groups()
    hub = bool(token and (groups.get(token) or {}).get("hub"))
    city_href = f"/destinations/{token}" if hub else "/destinations"
    return token, city, city_href, hub


def itinerary_crumbs(slug, title, location):
    """Home, Destinations, the city hub when one exists, then this page."""
    _token, city, city_href, hub = breadcrumb_parts(slug, title, location)
    parts = [("Home", "/"), ("Destinations", "/destinations")]
    if hub and city:
        parts.append((city, city_href))
    parts.append((title or "Trip", ""))
    return parts


def _crumb_labels(parts):
    labels = []
    for name, path in parts:
        label = " ".join(str(name or "").split()) or "Trip"
        labels.append((label, str(path or "")))
    return labels or [("Home", "/")]


def breadcrumb_ld(parts):
    """Standalone BreadcrumbList. Every step has a name; only the last omits item."""
    crumbs = _crumb_labels(parts)
    last = len(crumbs) - 1
    elements = []
    for index, (name, path) in enumerate(crumbs):
        entry = {"@type": "ListItem", "position": index + 1, "name": name}
        if index != last:
            entry["item"] = absolute_public_url(path or "/")
        elements.append(entry)
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": elements,
    }


def breadcrumb_script(parts):
    payload = json.dumps(breadcrumb_ld(parts), ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/ld+json">{payload}</script>'


def breadcrumb_nav_from(parts):
    crumbs = _crumb_labels(parts)
    last = len(crumbs) - 1
    bits = []
    for index, (name, path) in enumerate(crumbs):
        if index == last:
            bits.append(f'<span aria-current="page">{esc(name)}</span>')
        else:
            href = path or "/"
            bits.append(f'<a href="{html.escape(href, quote=True)}">{esc(name)}</a>')
    sep = ' <span aria-hidden="true">/</span> '
    return '<nav class="crumbs" aria-label="Breadcrumb">' + sep.join(bits) + "</nav>"


def breadcrumb_nav(slug, title, location):
    return breadcrumb_nav_from(itinerary_crumbs(slug, title, location))


def more_city_html(slug, location):
    _token, city, city_href, hub = breadcrumb_parts(slug, title="", location=location)
    if not hub or not city:
        return ""
    return (
        f'<p class="more-city"><a href="{html.escape(city_href, quote=True)}">'
        f"More trips in {esc(city)}</a></p>"
    )


def proof_text(count):
    noun = "traveler" if int(count) == 1 else "travelers"
    return f"Saved or shared by {int(count):,} {noun}"


def proof_paragraph(slug):
    count = social_proof.traveler_count(slug)
    if not social_proof.label_visible(count):
        return ""
    return f'<p class="social-proof">{esc(proof_text(count))}</p>'


def absolute_public_url(url):
    url = html.unescape(str(url or "").strip())
    if url.startswith("https://") or url.startswith("http://"):
        return url
    if url.startswith("/"):
        return BASE_URL + url
    return ""


def trip_share_image(slug, document=""):
    """Absolute picture for Pinterest. A hosted trip photo wins, then og:image."""
    hosted = hosted_og_url(slug)
    if hosted:
        return hosted
    match = re.search(r'property="og:image"\s+content="([^"]+)"', document or "", re.I)
    if not match:
        match = re.search(r'content="([^"]+)"\s+property="og:image"', document or "", re.I)
    if match:
        return absolute_public_url(match.group(1))
    return ""


def _share_glyph(kind, svg):
    return f'<span class="share-glyph share-glyph-{kind}" aria-hidden="true">{svg}</span>'


def _share_item(action, channel, label, glyph, hidden=False):
    hide = " hidden" if hidden else ""
    return (
        f'<button type="button" role="menuitem" data-action="{action}" data-channel="{channel}"{hide}>'
        f"{glyph}<span class=\"share-name\">{label}</span></button>"
    )


_ICON_GMAIL = (
    '<svg viewBox="0 0 48 48" aria-hidden="true">'
    '<path fill="#4caf50" d="M45 16.2l-5 2.75-5 4.75L35 40h7c1.66 0 3-1.34 3-3V16.2z"/>'
    '<path fill="#1e88e5" d="M3 16.2l3.61 1.71L13 23.7V40H6c-1.66 0-3-1.34-3-3V16.2z"/>'
    '<polygon fill="#e53935" points="35,11.2 24,19.45 13,11.2 12,17 13,23.7 24,31.95 35,23.7 36,17"/>'
    '<path fill="#c62828" d="M3 12.3V16.2l10 7.5V11.2L9.88 8.86C9.13 8.3 8.23 8 7.3 8 4.92 8 3 9.92 3 12.3z"/>'
    '<path fill="#fbc02d" d="M45 12.3V16.2l-10 7.5V11.2l3.12-2.34C38.87 8.3 39.77 8 40.7 8 43.08 8 45 9.92 45 12.3z"/>'
    "</svg>"
)
_ICON_WHATSAPP = (
    '<svg viewBox="0 0 24 24" aria-hidden="true">'
    '<path fill="#fff" d="M12.04 2C6.58 2 2.15 6.43 2.15 11.89c0 1.74.46 3.45 1.32 4.95L2.05 22l5.25-1.38a9.9 9.9 0 0 0 4.74 1.21c5.46 0 9.89-4.43 9.89-9.89C21.93 6.43 17.5 2 12.04 2zm5.76 14.05c-.24.68-1.4 1.25-1.94 1.33-.5.07-1.13.1-1.82-.11-.41-.13-.94-.31-1.63-.6-2.85-1.23-4.71-4.1-4.85-4.29-.14-.19-1.16-1.54-1.16-2.94 0-1.4.73-2.09.99-2.37.26-.28.57-.35.76-.35.19 0 .38 0 .55.01.18.01.41-.07.64.49.24.58.82 2 .89 2.14.07.15.12.32.02.51-.09.19-.14.31-.27.48-.14.17-.29.37-.41.5-.14.13-.28.28-.12.55.16.26.7 1.16 1.5 1.88 1.03.92 1.9 1.2 2.17 1.34.27.13.43.12.59-.07.16-.19.68-.79.86-1.06.18-.27.36-.23.61-.14.24.08 1.55.73 1.81.86.27.14.45.2.51.31.07.12.07.67-.17 1.35z"/>'
    "</svg>"
)
_ICON_MESSENGER = (
    '<svg viewBox="0 0 24 24" aria-hidden="true">'
    '<path fill="#fff" d="M12 2C6.5 2 2 6.14 2 11.26c0 2.9 1.44 5.5 3.7 7.2V22l3.35-1.84c.93.26 1.92.4 2.95.4 5.5 0 10-4.14 10-9.26S17.5 2 12 2zm1.05 12.45-2.55-2.72-4.98 2.72 5.48-5.82 2.61 2.72 4.92-2.72-5.48 5.82z"/>'
    "</svg>"
)
_ICON_TEXT = (
    '<svg viewBox="0 0 24 24" aria-hidden="true">'
    '<path fill="#fff" d="M12 3C6.48 3 2 6.8 2 11.5S6.48 20 12 20c.72 0 1.42-.08 2.08-.22L19.5 22l-.9-3.3C20.7 17.1 22 14.45 22 11.5 22 6.8 17.52 3 12 3z"/>'
    "</svg>"
)
_ICON_PINTEREST = (
    '<svg viewBox="0 0 24 24" aria-hidden="true">'
    '<path fill="#fff" d="M12.3 2C7.1 2 4 5.3 4 9.2c0 2.2 1.2 4.1 3.1 4.8.3.1.5 0 .6-.3l.2-1c.1-.2 0-.3-.2-.5-.5-.6-.8-1.4-.8-2.5 0-3.2 2.4-6.1 6.3-6.1 3.4 0 5.3 2.1 5.3 4.9 0 3.7-1.6 6.8-4.1 6.8-1.3 0-2.3-1.1-2-2.4.4-1.6 1.1-3.3 1.1-4.4 0-1-.6-1.9-1.7-1.9-1.4 0-2.5 1.4-2.5 3.3 0 1.2.4 2 0.4 2L8.4 16c-.4 1.6-.1 3.6-.1 3.8 0 .1.1.1.2 0 .8-.1 2.2-2.7 2.5-4.2.2-.6.9-2.4.9-2.4.5.9 1.8 1.7 3.2 1.7 4.2 0 7-3.8 7-8.9C21.9 4.8 18.2 2 12.3 2z"/>'
    "</svg>"
)
_ICON_LINK = (
    '<svg viewBox="0 0 24 24" aria-hidden="true">'
    '<path fill="none" stroke="#3c4043" stroke-width="2" stroke-linecap="round" d="M10 13a5 5 0 0 0 7.1.5l2.1-2.1a5 5 0 0 0-7.1-7.1L10.7 5.7"/>'
    '<path fill="none" stroke="#3c4043" stroke-width="2" stroke-linecap="round" d="M14 11a5 5 0 0 0-7.1-.5l-2.1 2.1a5 5 0 0 0 7.1 7.1l1.4-1.4"/>'
    "</svg>"
)
_ICON_DEVICE = (
    '<svg viewBox="0 0 24 24" aria-hidden="true">'
    '<path fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="M12 16V4M7 8l5-5 5 5M5 14v5a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-5"/>'
    "</svg>"
)


def trip_actions_block(slug, image=""):
    safe = html.escape(slug, quote=True)
    picture = absolute_public_url(image)
    picture_attr = f' data-image="{html.escape(picture, quote=True)}"' if picture else ""
    app_id = (os.getenv("FB_APP_ID") or "").strip()
    app_attr = f' data-fb-app-id="{html.escape(app_id, quote=True)}"' if app_id else ""
    menu = (
        '<div id="share-menu" class="share-menu" role="menu" aria-label="Share this trip" hidden>'
        + _share_item("share", "native", "This device", _share_glyph("native", _ICON_DEVICE), hidden=True)
        + _share_item("send", "whatsapp", "WhatsApp", _share_glyph("whatsapp", _ICON_WHATSAPP))
        + _share_item("send", "messenger", "Messenger", _share_glyph("messenger", _ICON_MESSENGER), hidden=True)
        + _share_item("send", "gmail", "Gmail", _share_glyph("gmail", _ICON_GMAIL))
        + _share_item("send", "sms", "Text", _share_glyph("text", _ICON_TEXT))
        + _share_item("send", "pinterest", "Pinterest", _share_glyph("pinterest", _ICON_PINTEREST))
        + _share_item("share", "copy", "Copy link", _share_glyph("copy", _ICON_LINK))
        + "</div>"
    )
    return (
        f'<div class="trip-actions" id="trip-actions" data-slug="{safe}"{picture_attr}{app_attr}>\n'
        '<div class="trip-action-row">'
        '<div class="actions">'
        '<button type="button" data-action="save" data-channel="save" aria-pressed="false">Save</button>'
        '<div class="share-wrap">'
        '<button type="button" data-action="toggle-share" aria-haspopup="menu" aria-expanded="false" aria-controls="share-menu">Share</button>'
        + menu
        + "</div></div>\n"
        "<!--ta-proof-->\n"
        "</div></div>"
    )


_PROOF_P_RE = re.compile(r'\s*<p class="social-proof"[^>]*>.*?</p>', re.S | re.I)
_LEGACY_FAKE_SAVE_RE = re.compile(
    r'''\s*<button[^>]*onclick="alert\('Saved'\)"[^>]*>.*?</button>''',
    re.I | re.S,
)
_LEGACY_FAKE_SHARE_RE = re.compile(
    r'''\s*<button[^>]*onclick="navigator\.share\s*\?[^"]*"[^>]*>.*?</button>''',
    re.I | re.S,
)
_OLD_COPY_RE = re.compile(
    r'''\s*<button[^>]*>\s*Copy share link\s*</button>''',
    re.I | re.S,
)

TRIP_ACTIONS_SCRIPT = """<script id="trip-actions-script">
(function () {
  var root = document.getElementById("trip-actions");
  if (!root) return;
  var slug = root.getAttribute("data-slug") || "";
  if (!slug) return;
  var KEY = "ta_vid";
  var SAVED = "ta_saved";

  function randomId() {
    var bytes = new Uint8Array(16);
    if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(bytes);
    else for (var i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
    var hex = "";
    for (var j = 0; j < bytes.length; j++) {
      var h = bytes[j].toString(16);
      hex += h.length === 1 ? "0" + h : h;
    }
    return hex;
  }

  function readCookie() {
    var parts = document.cookie ? document.cookie.split("; ") : [];
    for (var i = 0; i < parts.length; i++) {
      if (parts[i].indexOf("ta_vid=") === 0) return decodeURIComponent(parts[i].slice(7));
    }
    return "";
  }

  function valid(id) {
    return /^[A-Za-z0-9_-]{16,80}$/.test(id || "");
  }

  function visitorId() {
    var id = "";
    try { id = localStorage.getItem(KEY) || ""; } catch (e) {}
    if (!valid(id)) id = readCookie();
    if (!valid(id)) id = randomId();
    try { localStorage.setItem(KEY, id); } catch (e) {}
    document.cookie = "ta_vid=" + encodeURIComponent(id) + "; Path=/; Max-Age=34560000; SameSite=Lax";
    return id;
  }

  function readSaved() {
    try {
      var parsed = JSON.parse(localStorage.getItem(SAVED) || "[]");
      return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
      return [];
    }
  }

  function writeSaved(list) {
    try { localStorage.setItem(SAVED, JSON.stringify(list)); } catch (e) {}
  }

  function paintSaved() {
    var list = readSaved();
    var on = list.indexOf(slug) !== -1;
    var buttons = root.querySelectorAll('[data-action="save"]');
    for (var i = 0; i < buttons.length; i++) {
      if (buttons[i].getAttribute("data-heart") === "1") continue;
      buttons[i].textContent = on ? "Saved" : "Save";
      buttons[i].setAttribute("aria-pressed", on ? "true" : "false");
      if (buttons[i].classList) buttons[i].classList.toggle("is-saved", on);
    }
    var hearts = document.querySelectorAll('[data-heart="1"]');
    for (var h = 0; h < hearts.length; h++) {
      hearts[h].textContent = on ? "♥" : "♡";
      hearts[h].setAttribute("aria-pressed", on ? "true" : "false");
      if (hearts[h].classList) hearts[h].classList.toggle("is-saved", on);
    }
  }

  function track(action, channel) {
    var body = JSON.stringify({action: action, channel: channel, id: visitorId()});
    var url = "/api/trips/" + encodeURIComponent(slug) + "/action";
    try {
      if (navigator.sendBeacon) {
        var blob = new Blob([body], {type: "application/json"});
        if (navigator.sendBeacon(url, blob)) return;
      }
    } catch (e) {}
    try {
      fetch(url, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: body,
        keepalive: true,
        credentials: "same-origin"
      }).catch(function () {});
    } catch (e2) {}
  }

  function ga(name, channel) {
    if (typeof gtag !== "function") return;
    gtag("event", name, {channel: channel, trip_slug: slug});
  }

  function shareUrl(channel) {
    var url;
    try { url = new URL(location.href); }
    catch (e) { return location.href; }
    ["utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "fbclid", "gclid"].forEach(function (key) {
      url.searchParams.delete(key);
    });
    url.searchParams.set("utm_source", "share");
    url.searchParams.set("utm_medium", channel);
    return url.toString();
  }

  function fallbackCopy(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    try { document.execCommand("copy"); } catch (e) {}
    document.body.removeChild(area);
  }

  function copyLink(channel) {
    var url = shareUrl(channel);
    var finish = function () {
      track("share", channel);
      ga("share_trip", channel);
      var name = menu && menu.querySelector('[data-channel="copy"] .share-name');
      if (!name) return;
      name.textContent = "Copied";
      setTimeout(function () { if (name.textContent === "Copied") name.textContent = "Copy link"; }, 1600);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(finish).catch(function () {
        fallbackCopy(url);
        finish();
      });
      return;
    }
    fallbackCopy(url);
    finish();
  }

  function nativeShare() {
    var url = shareUrl("native");
    if (navigator.share) {
      navigator.share({title: document.title, url: url}).then(function () {
        track("share", "native");
        ga("share_trip", "native");
      }).catch(function () {});
      return;
    }
    copyLink("copy");
  }

  function isHandset() {
    var ua = navigator.userAgent || "";
    if (/Android|iPhone|iPad|iPod|Mobile/i.test(ua)) return true;
    return !!(window.matchMedia && window.matchMedia("(max-width: 820px)").matches);
  }

  function send(channel) {
    var url = shareUrl(channel);
    var title = document.title || "A trip";
    var text = title + " " + url;
    var href = "";
    var protocol = false;
    if (channel === "gmail") {
      href = "https://mail.google.com/mail/?view=cm&fs=1&su=" + encodeURIComponent(title) + "&body=" + encodeURIComponent(text);
    } else if (channel === "whatsapp") {
      href = "https://wa.me/?text=" + encodeURIComponent(text);
    } else if (channel === "sms") {
      href = "sms:?&body=" + encodeURIComponent(text);
      protocol = true;
    } else if (channel === "pinterest") {
      var hero = root.getAttribute("data-image") || "";
      href = "https://www.pinterest.com/pin/create/button/?url=" + encodeURIComponent(url) + "&description=" + encodeURIComponent(title);
      if (hero) href += "&media=" + encodeURIComponent(hero);
    } else if (channel === "messenger") {
      if (isHandset()) {
        href = "fb-messenger://share/?link=" + encodeURIComponent(url);
        protocol = true;
      } else if (fbAppId) {
        href = "https://www.facebook.com/dialog/send?app_id=" + encodeURIComponent(fbAppId) + "&link=" + encodeURIComponent(url) + "&redirect_uri=" + encodeURIComponent(url);
      }
    }
    if (!href) return;
    if (protocol) window.location.href = href;
    else window.open(href, "_blank", "noopener,noreferrer");
    track("send", channel);
    ga("send_trip", channel);
  }

  function onSave() {
    var list = readSaved();
    var index = list.indexOf(slug);
    if (index === -1) {
      list.push(slug);
      writeSaved(list);
      paintSaved();
      track("save", "save");
      ga("save_trip", "save");
      return;
    }
    list.splice(index, 1);
    writeSaved(list);
    paintSaved();
  }

  function actionButton(node) {
    while (node && node !== document) {
      if (node.getAttribute && node.getAttribute("data-action")) return node;
      node = node.parentNode;
    }
    return null;
  }

  var toggle = root.querySelector('[data-action="toggle-share"]');
  var menu = document.getElementById("share-menu");
  var wrap = root.querySelector(".share-wrap");
  var fbAppId = root.getAttribute("data-fb-app-id") || "";
  if (menu && navigator.share) {
    var nativeItem = menu.querySelector('[data-channel="native"]');
    if (nativeItem) nativeItem.hidden = false;
  }
  if (menu) {
    var messengerItem = menu.querySelector('[data-channel="messenger"]');
    if (messengerItem && (isHandset() || fbAppId)) messengerItem.hidden = false;
  }

  function menuItems() {
    var found = [];
    if (!menu) return found;
    var items = menu.querySelectorAll('[role="menuitem"]');
    for (var i = 0; i < items.length; i++) {
      if (!items[i].hidden) found.push(items[i]);
    }
    return found;
  }

  function menuOpen() {
    return !!(menu && !menu.hidden);
  }

  function openMenu() {
    if (!menu || !toggle) return;
    menu.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
    var items = menuItems();
    if (items.length) items[0].focus();
  }

  function closeMenu(restore) {
    if (!menu || !toggle) return;
    menu.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
    if (restore) toggle.focus();
  }

  function itemIndex(items, node) {
    for (var i = 0; i < items.length; i++) {
      if (items[i] === node) return i;
    }
    return -1;
  }

  function runShare(action, channel) {
    if (action === "share" && channel === "copy") copyLink("copy");
    else if (action === "share") nativeShare();
    else if (action === "send") send(channel);
  }

  document.addEventListener("click", function (event) {
    var button = actionButton(event.target);
    if (button) {
      var action = button.getAttribute("data-action");
      var channel = button.getAttribute("data-channel") || "";
      if (action === "toggle-share") {
        event.preventDefault();
        if (menuOpen()) closeMenu(false);
        else openMenu();
        return;
      }
      if (action === "print") {
        window.print();
        return;
      }
      if (action === "save") {
        event.preventDefault();
        onSave();
        return;
      }
      if (menu && menu.contains(button) && (action === "share" || action === "send")) {
        event.preventDefault();
        if (channel !== "copy") closeMenu(true);
        runShare(action, channel);
        return;
      }
    }
    if (menuOpen() && wrap && !wrap.contains(event.target)) closeMenu(false);
  });

  document.addEventListener("keydown", function (event) {
    if (!menuOpen()) return;
    var items = menuItems();
    if (!items.length) return;
    var index = itemIndex(items, document.activeElement);
    if (event.key === "Escape") {
      event.preventDefault();
      closeMenu(true);
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowRight") {
      event.preventDefault();
      items[(index + 1) % items.length].focus();
      return;
    }
    if (event.key === "ArrowUp" || event.key === "ArrowLeft") {
      event.preventDefault();
      items[(index <= 0 ? items.length - 1 : index - 1)].focus();
      return;
    }
    if (event.key === "Home") {
      event.preventDefault();
      items[0].focus();
      return;
    }
    if (event.key === "End") {
      event.preventDefault();
      items[items.length - 1].focus();
      return;
    }
    if (event.key === "Tab") closeMenu(false);
  });

  paintSaved();
})();
</script>
"""


def _insert_trip_actions(document, block):
    for pattern in (
        r"(<p\b[^>]*>\s*<strong>\s*Location:\s*</strong>.*?</p>)",
        r'(<h1\b[^>]*class="[^"]*trip-title[^"]*"[^>]*>.*?</h1>)',
        r'(<div class="container">)',
    ):
        match = re.search(pattern, document, re.S | re.I)
        if match:
            return document[:match.end()] + "\n" + block + document[match.end():]
    if "</header>" in document.lower():
        match = re.search(r"</header>", document, re.I)
        if match:
            return document[:match.end()] + "\n" + block + document[match.end():]
    return block + document


def present_trip_page(document, slug):
    """Add save, share, and send controls, and the cached traveler count."""
    if not document or not _SLUG_RE.fullmatch(slug or ""):
        return document
    # Pages saved before the Ready to book AI note was removed still carry it.
    document = trip_ready.strip_stored_disclosure(document)
    document = _LEGACY_FAKE_SAVE_RE.sub("", document, count=1)
    document = _LEGACY_FAKE_SHARE_RE.sub("", document, count=1)
    document = _OLD_COPY_RE.sub("", document, count=1)
    if 'id="trip-actions"' not in document:
        document = _insert_trip_actions(document, trip_actions_block(slug, trip_share_image(slug, document)))
    if 'id="trip-actions-script"' not in document:
        if "</body>" in document:
            document = document.replace("</body>", TRIP_ACTIONS_SCRIPT + "\n</body>", 1)
        else:
            document += "\n" + TRIP_ACTIONS_SCRIPT
    document = trip_ready.with_email_form(document)
    document = _PROOF_P_RE.sub("", document, count=1)
    label = proof_paragraph(slug)
    if "<!--ta-proof-->" in document:
        document = document.replace("<!--ta-proof-->", label, 1)
    elif label:
        document = re.sub(
            r'(<div class="trip-actions" id="trip-actions"[^>]*>)',
            lambda match: match.group(1) + "\n" + label,
            document,
            count=1,
        )
    return document


def trip_page_response(document, slug, private=False):
    body = present_trip_page(document, slug)
    headers = {"Cache-Control": f"public, max-age={social_proof.SOCIAL_PROOF_CACHE_SECONDS}"}
    if private:
        # Belt and braces: the header and the meta tag both say noindex.
        body = _html_noindex(body)
        headers["X-Robots-Tag"] = "noindex, follow"
    return HTMLResponse(body, headers=headers)


def _catalog_by_slug():
    found = {}
    for bucket in destination_groups().values():
        token = bucket.get("token") or ""
        for trip in bucket.get("trips") or []:
            slug = trip.get("slug") or ""
            if not slug:
                continue
            found[slug] = {
                "title": trip.get("title") or slug.replace("-", " "),
                "token": token or trip_seo.destination_token(slug, trip.get("location") or ""),
            }
    return found


def _index_by_slug():
    found = {}
    try:
        items = generated_entries()
    except (OSError, ValueError):
        return found
    for item in items:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "")
        if not slug:
            continue
        location = str(item.get("location") or "")
        found[slug] = {
            "title": str(item.get("title") or slug.replace("-", " ")),
            "token": trip_seo.destination_token(slug, location),
        }
    return found


def most_saved_entries(city_token=None, limit=6):
    counts = social_proof.all_counts()
    catalog = _catalog_by_slug()
    index_titles = None
    rows = []
    for slug, count in counts.items():
        if not social_proof.label_visible(count):
            continue
        if not _SLUG_RE.fullmatch(slug) or not live_page(slug):
            continue
        meta = catalog.get(slug)
        if meta is None:
            if index_titles is None:
                index_titles = _index_by_slug()
            meta = index_titles.get(slug)
        if meta is None:
            meta = {
                "title": slug.replace("-", " "),
                "token": trip_seo.destination_token(slug, ""),
            }
        if city_token and meta.get("token") != city_token:
            continue
        rows.append((count, str(meta.get("title") or slug), slug))
    rows.sort(key=lambda item: (-item[0], item[1].casefold()))
    return rows[:limit]


def most_saved_html(city_token=None, limit=6):
    rows = most_saved_entries(city_token=city_token, limit=limit)
    if not rows:
        return ""
    cards = []
    for count, title, slug in rows:
        cards.append(
            f'<a class="example" href="/pages/{esc(slug)}.html">'
            f"<strong>{esc(title)}</strong><small>{esc(proof_text(count))}</small></a>"
        )
    return (
        '<section class="related-trips" id="most-saved">'
        "<h2>Most-saved trips</h2>"
        f'<div class="examples">{"".join(cards)}</div>'
        "</section>"
    )


_coord_cache = {}
_coord_loaded = False


def _coord_cache_path():
    override = (os.getenv("COORD_CACHE") or "").strip()
    if override:
        return override
    return os.path.join(os.path.dirname(WIKI_CACHE_PATH) or ".", "coord_cache.json")


def _load_coord_cache():
    global _coord_loaded, _coord_cache
    if _coord_loaded:
        return
    _coord_loaded = True
    _coord_cache = {}
    try:
        with open(_coord_cache_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return
    if isinstance(data, dict):
        _coord_cache = data


def _save_coord_cache():
    try:
        path = _coord_cache_path()
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(_coord_cache, handle)
    except OSError:
        log.warning("could not store coordinate cache", exc_info=True)


def _pair_from_page(page):
    if not isinstance(page, dict) or "missing" in page:
        return None
    coords = page.get("coordinates") or []
    if not isinstance(coords, list) or not coords or not isinstance(coords[0], dict):
        return None
    pair = trip_geo.lat_lng({"lat": coords[0].get("lat"), "lng": coords[0].get("lon")})
    if not pair:
        return None
    return {"lat": pair[0], "lng": pair[1]}


def _remember_coordinates(data, titles):
    """Store Wikipedia coordinates for each requested title. Missing stays None."""
    pages = ((data or {}).get("query") or {}).get("pages") if isinstance(data, dict) else None
    by_title = {}
    if isinstance(pages, dict):
        for page in pages.values():
            if isinstance(page, dict) and page.get("title"):
                by_title[_norm_title(page.get("title"))] = _pair_from_page(page)
    # Follow the API's own normalized/redirect trail ("Bosques de Palermo" ->
    # "Parque Tres de Febrero"). Never match a title to a different article
    # just because one name contains the other: "Palermo" is Sicily, and that
    # put Buenos Aires' Bosques de Palermo in Italy.
    hops = {}
    query = (data or {}).get("query") if isinstance(data, dict) else None
    if isinstance(query, dict):
        for kind in ("normalized", "converted", "redirects"):
            for hop in query.get(kind) or []:
                if isinstance(hop, dict) and hop.get("from") and hop.get("to"):
                    hops[_norm_title(hop["from"])] = _norm_title(hop["to"])
    for title in titles:
        key = _norm_title(title)
        target = key
        for _ in range(4):
            if target in hops and hops[target] != target:
                target = hops[target]
            else:
                break
        _coord_cache[key] = by_title.get(target)


def _coord_titles(assembly, records):
    titles = []

    def add(title):
        title = opt_text(title, 160)
        if title and title not in titles:
            titles.append(title)

    for record in records or []:
        if not isinstance(record, dict) or trip_geo.lat_lng(record):
            continue
        add(record.get("wiki_title"))
        if not record.get("wiki_title"):
            head = str(record.get("label") or "").split(",")[0].strip()
            if head and "." not in head and len(head) <= 80:
                add(head)
    if isinstance(assembly, dict):
        for day in assembly.get("itinerary") or []:
            if isinstance(day, dict) and not trip_geo.lat_lng(day):
                add(day.get("wiki_title"))
        for item in assembly.get("attractions") or []:
            if isinstance(item, dict) and not trip_geo.lat_lng(item):
                add(item.get("wiki_title"))
        add(assembly.get("location"))
    return titles[:20]


def _cached_coordinate(title, codes):
    """Coordinates stored for a Wikipedia title, or None when that pin is outside
    the trip's countries. The cache entry itself stays: Palermo, Sicily is the
    right pin for an Italy trip and the wrong one for Buenos Aires."""
    stored = _coord_cache.get(_norm_title(title))
    pair = trip_geo.lat_lng(stored) if isinstance(stored, dict) else None
    if pair and not trip_geo.in_countries(pair, codes):
        return None
    return pair


async def attach_coordinates(assembly, records):
    """Fill coordinates from the trip, Wikipedia articles, then the geocoder.

    The geocoder is cached, so a curated page does not ask again on the next view.
    A stop that still has no coordinates is left off the map.
    """
    titles = _coord_titles(assembly, records)
    if not titles:
        _drop_foreign_coordinates(assembly, records)
        await asyncio.to_thread(_geocode_names, assembly, records)
        _drop_foreign_coordinates(assembly, records)
        return
    _load_coord_cache()
    pending = [title for title in titles if _norm_title(title) not in _coord_cache]
    if pending:
        try:
            async with wiki_client() as http:
                for start in range(0, len(pending), 16):
                    chunk = pending[start:start + 16]
                    data = await _get_json(http, WIKI_API, {
                        "action": "query",
                        "titles": "|".join(chunk),
                        "prop": "coordinates",
                        "format": "json",
                        "redirects": "1",
                    })
                    _remember_coordinates(data, chunk)
            _save_coord_cache()
        except Exception:
            log.warning("coordinate lookup failed", exc_info=True)

    codes = trip_geo.trip_countries(assembly, records)

    def apply(obj, title):
        if not isinstance(obj, dict) or trip_geo.lat_lng(obj):
            return
        pair = _cached_coordinate(title, codes)
        # A drive can start outside the destination. Keep that cached pin
        # so it can be added after the country filter. Other titles stay
        # country-checked, which is what keeps Palermo, Sicily off a
        # Buenos Aires trip.
        if not pair and _is_drive_origin(assembly, title, obj.get("label"), obj.get("name")):
            stored = _coord_cache.get(_norm_title(title))
            pair = trip_geo.lat_lng(stored) if isinstance(stored, dict) else None
        if pair:
            obj["lat"], obj["lng"] = pair

    for record in records or []:
        if isinstance(record, dict):
            apply(record, record.get("wiki_title") or str(record.get("label") or "").split(",")[0])
    if isinstance(assembly, dict):
        for day in assembly.get("itinerary") or []:
            if isinstance(day, dict):
                apply(day, day.get("wiki_title"))
        for item in assembly.get("attractions") or []:
            if isinstance(item, dict):
                apply(item, item.get("wiki_title"))
        apply(assembly, assembly.get("location"))
    _drop_foreign_coordinates(assembly, records)
    # Nominatim and its one-second pace are blocking; keep them off the event loop.
    await asyncio.to_thread(_geocode_names, assembly, records)
    _drop_foreign_coordinates(assembly, records)


def drop_foreign_map_points(points, codes):
    """Map pins outside every country the trip names are left off the map."""
    if not codes:
        return points
    kept = []
    for point in points or []:
        pair = trip_geo.lat_lng(point) if isinstance(point, dict) else None
        if pair and not trip_geo.in_countries(pair, codes):
            continue
        kept.append(point)
    return kept


def _drop_foreign_coordinates(assembly, records):
    """Forget coordinates that fall outside every country the trip names.

    A Wikipedia title such as "Palermo" is the Sicilian city, so a Buenos
    Aires trip could get an Italian pin. Dropping it lets the
    destination-qualified geocoder lookup ("Palermo, Buenos Aires,
    Argentina") place it instead, or leaves the stop off the map.
    """
    codes = trip_geo.trip_countries(assembly, records)
    if not codes:
        return

    def check(obj):
        if not isinstance(obj, dict):
            return
        # Leave the drive origin's coordinates in place. The map filter
        # still drops that pin, and the road-trip map adds it back after.
        if _is_drive_origin(assembly, obj.get("label"), obj.get("name"), obj.get("wiki_title")):
            return
        pair = trip_geo.lat_lng(obj)
        if pair and not trip_geo.in_countries(pair, codes):
            for key in ("lat", "lng", "lon", "latitude", "longitude"):
                obj.pop(key, None)
            log.info("dropped out-of-country coordinates for %s", obj.get("label") or obj.get("name") or obj.get("wiki_title"))

    for record in records or []:
        check(record)
    if isinstance(assembly, dict):
        for day in assembly.get("itinerary") or []:
            check(day)
        for item in assembly.get("attractions") or []:
            check(item)
        for item in assembly.get("hotels") or []:
            check(item)
        store = assembly.get("_geocodes")
        if isinstance(store, dict):
            for key in list(store):
                if _is_drive_origin(assembly, key):
                    continue
                hit = store.get(key)
                pair = trip_geo.lat_lng(hit) if isinstance(hit, dict) else None
                if pair and not trip_geo.in_countries(pair, codes):
                    del store[key]


def _remember_geocode(assembly, query, pair):
    if not isinstance(assembly, dict) or not pair:
        return
    store = assembly.setdefault("_geocodes", {})
    text = " ".join(str(query or "").split())
    if not text:
        return
    payload = {"lat": pair[0], "lng": pair[1]}
    store[text.casefold()] = payload
    short = text.split(",")[0].strip()
    if short:
        store.setdefault(short.casefold(), payload)


def _geocode_names(assembly, records):
    """Fill coordinates the Wikipedia articles did not have.

    Generic lines such as 'Back to the hotel' are not queried. Results,
    including misses, stay in the geocoder's own cache so a curated page
    does not ask again on the next view.
    """
    if isinstance(assembly, dict):
        for hotel in assembly.get("hotels") or []:
            if isinstance(hotel, dict) and trip_geo.lat_lng(hotel) and hotel.get("_coord_source") != "geocode":
                hotel["_coord_source"] = "given"
    queries = trip_view.geocode_queries(assembly, records)
    if not queries:
        return
    try:
        found = trip_geo.active_geocoder().locate_many(queries, trip_geo.bias_for(assembly))
    except Exception:
        log.warning("geocoder failed", exc_info=True)
        return
    if not isinstance(found, dict):
        return
    codes = trip_geo.trip_countries(assembly, records)
    for query, pair in found.items():
        if not pair:
            continue
        # Keep a geocode of the drive's start even when it is outside the
        # destination. Every other hit still has to fall inside the trip.
        if not trip_geo.in_countries(pair, codes) and not _is_drive_origin(assembly, query):
            continue
        _remember_geocode(assembly, query, pair)
        for record in records or []:
            if not isinstance(record, dict) or trip_geo.lat_lng(record):
                continue
            label = str(record.get("label") or "")
            head = label.split(",")[0].strip()
            if query.casefold().startswith(head.casefold()) and head:
                record["lat"], record["lng"] = pair
        if isinstance(assembly, dict):
            for hotel in assembly.get("hotels") or []:
                if not isinstance(hotel, dict) or trip_geo.lat_lng(hotel):
                    continue
                name = " ".join(str(hotel.get("name") or "").split())
                if name and query.casefold().startswith(name.casefold()):
                    hotel["lat"], hotel["lng"] = pair
                    hotel["_coord_source"] = "geocode"


def trip_map_points(assembly, records, points):
    """Map pins for the trip page, in route order.

    Fly and other non-drive trips start at the arrival airport (when it has
    coordinates) or the first stop, and never include the traveler's From city.
    Road trips keep the From city as the first pin, then the stops in order.
    """
    points = [dict(point) for point in points or []]
    mode = trip_route_mode(assembly)
    origin = traveler_origin(assembly)
    if mode == "drive" and origin:
        if points and _mentions_place(points[0].get("label"), origin):
            return points
        coords = None
        for record in records or []:
            if isinstance(record, dict) and _mentions_place(record.get("label"), origin):
                coords = trip_geo.lat_lng(record)
                if coords:
                    break
        if not coords:
            coords = trip_view._lookup_geocode(assembly, origin)
        if not coords and isinstance(assembly, dict):
            picked = assembly.get("_origin_place")
            if isinstance(picked, dict) and _mentions_place(picked.get("label") or origin, origin):
                coords = trip_geo.lat_lng(picked)
        if coords:
            points.insert(0, {
                "n": 1,
                "label": origin,
                "lat": coords[0],
                "lng": coords[1],
                "day": points[0].get("day") if points else 1,
                "hotel": False,
            })
        return points
    if origin:
        points = [
            point for point in points
            if not _mentions_place(point.get("label"), origin)
        ]
    airport = arrival_airport(assembly)
    if airport and records:
        first = records[0] if isinstance(records[0], dict) else {}
        coords = trip_geo.lat_lng(first)
        already = points and (
            _is_airport_point(points[0].get("label"), airport)
            or places_match(points[0].get("label"), first.get("label"))
        )
        if coords and _is_airport_point(first.get("label"), airport) and not already:
            points.insert(0, {
                "n": 1,
                "label": first.get("label") or airport["label"],
                "lat": coords[0],
                "lng": coords[1],
                "day": points[0].get("day") if points else 1,
                "hotel": False,
            })
    return points


def build_trip_html(assembly, records, slug):
    """The shared trip page. Generated trips and curated legacy trips both use it."""
    title = str(assembly.get("title") or "").strip() or "Your trip assembly"
    location = str(assembly.get("location") or "").strip()
    records = route_records(assembly, records)
    labels = [record["label"] for record in records]
    _map_url, open_url = build_map_urls(labels, location)
    route = {
        "mode": trip_route_mode(assembly),
        "origin": traveler_origin(assembly),
        "airport": arrival_airport(assembly) or {},
    }
    hotels = assembly.get("hotels") if isinstance(assembly.get("hotels"), list) else []
    itinerary = assembly.get("itinerary") if isinstance(assembly.get("itinerary"), list) else []
    faqs = assembly.get("faqs") if isinstance(assembly.get("faqs"), list) else []
    hotels_html = hotels_to_html(hotels)
    itinerary_html, points = trip_view.timeline_html(assembly, records, encode_place)
    # Country filter first, then the drive-origin pin. The other order would
    # delete a cross-border start along with stray pins such as Palermo,
    # Sicily on a Buenos Aires trip.
    points = drop_foreign_map_points(points, trip_geo.trip_countries(assembly, records))
    points = trip_map_points(assembly, records, points)
    faqs_html = faqs_to_html(faqs)
    if faqs_html:
        faqs_html = f'<div class="card">{faqs_html}</div>'
    related_html = related_to_html([], slug, location, title=title)
    page_url = f"{BASE_URL}/pages/{slug}.html"
    summary = assembly.get("summary", "")
    if not isinstance(summary, str):
        summary = str(summary or "")
    desc = trip_seo.trip_meta_description(assembly)
    image_url = hosted_og_url(slug) or content_image_url(_with_slug(assembly, slug), records)
    published, modified = trip_date_pair(slug, assembly)
    json_ld = build_json_ld(
        page_url, title, desc, location, itinerary, faqs,
        image_url=image_url, slug=slug, published=published or "", modified=modified or "",
    )
    crumbs = itinerary_crumbs(slug, title, location)
    crumbs_html = breadcrumb_nav_from(crumbs)
    more_city = more_city_html(slug, location)
    if image_url:
        escaped = safe_url(image_url)
        alt = esc(title)
        social_extra = (
            f'<meta property="og:image" content="{escaped}">\n'
            f'<meta property="og:image:alt" content="{alt}">\n'
            f'<meta name="twitter:card" content="summary_large_image">\n'
            f'<meta name="twitter:image" content="{escaped}">\n'
            f'<meta name="twitter:image:alt" content="{alt}">'
        )
    else:
        social_extra = '<meta name="twitter:card" content="summary">'
    center = list(points)
    located = trip_geo.lat_lng(assembly)
    if not center and located:
        center = [{"lat": located[0], "lng": located[1]}]
    hero_html = trip_view.hero_html(
        assembly, records, route, center, crumbs_html, slug=slug,
        created=trip_created_date(slug),
    )
    body_class = "trip-page cover-photo" if "trip-hero has-photo" in hero_html else "trip-page"
    fragments = trip_view.map_fragments(points, open_url, _map_url, route=len(labels) >= 2)
    actions = trip_actions_block(slug, absolute_public_url(image_url))
    page = PAGE_TEMPLATE.format(
        title_tag=esc(document_title(title)),
        meta_desc=esc(desc),
        page_url=esc(page_url),
        json_ld=json_ld,
        font_head=page_perf.fonts_html().rstrip(),
        styles_href=html.escape(STYLES_HREF, quote=True),
        trip_css_href=html.escape(TRIP_CSS_HREF, quote=True),
        site_css_href=html.escape(SITE_CSS_HREF, quote=True),
        social_extra=social_extra,
        map_head=fragments["head"],
        body_class=body_class,
        hero_html=hero_html,
        nav_html=trip_view.nav_html(assembly, actions),
        layout_class=fragments["layout"],
        overview_html=trip_view.overview_html(assembly, route) + _trip_see_also_html(assembly),
        itinerary_html=itinerary_html,
        open_route_html=fragments["open"],
        getting_there_html=getting_there_to_html(_with_slug(assembly, slug)),
        stays_html=trip_view.stays_html(assembly, hotels_html),
        attractions_html=attractions_to_html(assembly.get("attractions")),
        routes_html=routes_to_html(assembly.get("scenic_routes")),
        food_html=food_to_html(assembly.get("food")),
        tips_html=trip_view.tips_costs_html(assembly),
        faqs_html=faqs_html,
        more_city_html=more_city,
        related_html=related_html,
        breadcrumb_ld=breadcrumb_script(crumbs),
        header=site_header_html(),
        footer=site_footer_html(),
        map_aside=fragments["aside"],
        map_sheet=fragments["sheet"],
        map_script=fragments["script"],
    )
    # The fresh-trip panel, Ready to book and the Book tab go in after the page is
    # built, anchored on the stays card, so the template itself stays as it is.
    book_items = trip_ready.book_items(
        assembly, open_url, origin=route["origin"], mode=route["mode"], airport=route["airport"],
    )
    return trip_ready.decorate_page(page, slug, assembly, book_items)


def persist_assembly(assembly, records, slug="", created_at=None, quality=None):
    """Write the page and its index entry. `quality` is the gate's verdict for a
    visitor trip: a private trip is saved with noindex and kept out of every list.
    Callers with no verdict (backfills, tests) publish as before."""
    created_at = created_at or datetime.now(timezone.utc)
    title = str(assembly.get("title") or "").strip() or "Your trip assembly"
    location = str(assembly.get("location") or "").strip()
    if not slug:
        stamp = created_at.strftime("%Y%m%d%H%M")
        slug = f"{slugify(title)}-{stamp}-{secrets.token_hex(2)}"

    quality = quality or {}
    visibility = trip_quality.PRIVATE if quality.get("tier") == trip_quality.PRIVATE else trip_quality.PUBLIC
    html_out = build_trip_html(assembly, records, slug)
    if visibility == trip_quality.PRIVATE:
        html_out = _html_noindex(html_out)
    os.makedirs(PAGES_DIR, exist_ok=True)
    with open(os.path.join(PAGES_DIR, f"{slug}.html"), "w", encoding="utf-8") as handle:
        handle.write(html_out)
    entry = {
        "slug": slug,
        "title": title,
        "location": location,
        "created_at": created_at.strftime("%Y-%m-%d"),
        "created_ts": int(created_at.timestamp()),
        "visibility": visibility,
    }
    for key in ("reasons", "fingerprint", "ip_hash", "session_hash", "engaged_ms"):
        if quality.get(key) not in (None, "", []):
            entry[key] = quality[key]
    index = load_index()
    index.insert(0, entry)
    save_index(index)
    meta_entry = dict(entry)
    if isinstance(quality.get("inputs"), dict) and quality["inputs"]:
        # What the visitor typed, for the admin review. Kept next to the quality
        # record only, so index.json stays small.
        meta_entry["inputs"] = quality["inputs"]
    save_quality_meta(slug, meta_entry)
    indexnow.notify_published(slug, public=visibility == trip_quality.PUBLIC)
    return f"/pages/{slug}.html"


async def _completion_text(response):
    """Text of a streamed completion. A plain completion is accepted too."""
    choices = getattr(response, "choices", None)
    if choices is not None and not hasattr(response, "__aiter__"):
        return choices[0].message.content or ""
    parts = []
    try:
        async for chunk in response:
            for choice in getattr(chunk, "choices", None) or []:
                delta = getattr(choice, "delta", None)
                text = getattr(delta, "content", None) if delta is not None else None
                if text:
                    parts.append(text)
    finally:
        close = getattr(response, "close", None)
        if close is not None:
            try:
                result = close()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                pass
    return "".join(parts)


async def generate_assembly(request_text):
    async def run():
        response = await client.chat.completions.create(
            model=MODEL,
            messages=[{"role": "user", "content": PROMPT + request_text[:2500]}],
            temperature=0.7,
            max_tokens=MAX_OUTPUT_TOKENS,
            response_format={"type": "json_object"},
            stream=True,
            timeout=LLM_IDLE_TIMEOUT_SECONDS,
        )
        return await _completion_text(response)

    content = await asyncio.wait_for(run(), LLM_DEADLINE_SECONDS)
    assembly = json.loads(content)
    if not isinstance(assembly, dict):
        raise ValueError("model returned unexpected JSON")
    return assembly


async def run_job(job_id, request_text):
    job = JOBS.get(job_id)
    if not job:
        return
    job["status"] = "working"
    await asyncio.sleep(0)
    try:
        assembly = await generate_assembly(request_text)
        apply_traveler(assembly, job.get("fields") or {})
        records = route_records(
            assembly, _clean_records(assembly.get("map_places"), assembly.get("location") or "")
        )
        title = str(assembly.get("title") or "").strip() or "Your trip assembly"
        created_at = datetime.now(timezone.utc)
        slug = f"{slugify(title)}-{created_at.strftime('%Y%m%d%H%M')}-{secrets.token_hex(2)}"
        quality = dict(job.get("quality") or {})
        verdict = trip_quality.classify_trip(
            job.get("fields") or {}, assembly,
            {"tier": quality.get("tier") or trip_quality.PUBLIC, "reasons": quality.get("reasons") or []},
        )
        quality.update(tier=verdict["tier"], reasons=verdict["reasons"])
        if verdict["tier"] == trip_quality.REJECTED:
            # Nothing is saved and no photo or map lookups are spent on it.
            log.info("assembly job %s not saved: %s", job_id, ",".join(verdict["reasons"]))
            job["error"] = (
                "We couldn't build a usable plan from those details. "
                "Your details are still here \u2014 try again."
            )
            job["status"] = "error"
            return
        skipped = await enrich_new_trip(assembly, records, slug)
        job["redirect"] = await asyncio.to_thread(
            persist_assembly, assembly, records, slug=slug, created_at=created_at, quality=quality
        )
        LIMITER.record_saved(quality.get("ip_hash"))
        log.info("assembly job %s saved as %s: %s", job_id, verdict["tier"], ",".join(verdict["reasons"]) or "-")
        job["status"] = "done"
        if skipped:
            # The page is up; map pins the geocoder had no time for follow.
            spawn(finish_new_trip(assembly, records, slug))
    except Exception:
        log.exception("assembly job %s failed", job_id)
        job["error"] = (
            "Something went wrong while assembling your trip. "
            "Your details are still here — try again."
        )
        job["status"] = "error"


def job_geocode_budget():
    """Seconds a new trip may wait on the 1-a-second geocoder before its page goes up.

    The rest of the lookups finish in the background and the page file is
    rewritten. "none" waits for every lookup, as before.
    """
    raw = (os.getenv("TRIP_JOB_GEOCODE_BUDGET") or "").strip().lower()
    if raw in {"none", "off", "unlimited"}:
        return None
    try:
        return max(0.0, float(raw)) if raw else 4.0
    except ValueError:
        return 4.0


async def enrich_new_trip(assembly, records, slug):
    """Photos, coordinates and hotel previews at the same time, not one after another.

    They touch different fields. Returns True when geocoding was cut short
    by the job budget and should finish in the background.
    """
    async def coordinates():
        with net_budget.window(job_geocode_budget()) as window:
            await attach_coordinates(assembly, records)
        return bool(window.skipped)

    results = await asyncio.gather(
        attach_images(assembly, records, slug=slug),
        coordinates(),
        attach_hotel_images(assembly.get("hotels") or []),
        return_exceptions=True,
    )
    for result in results:
        if isinstance(result, BaseException):
            log.warning("trip enrichment step failed for %s", slug, exc_info=result)
    return results[1] is True


async def finish_new_trip(assembly, records, slug):
    """Finish skipped geocoder lookups, then rewrite the trip page with the pins."""
    try:
        await attach_coordinates(assembly, records)
        html_out = await asyncio.to_thread(build_trip_html, assembly, records, slug)
        if disk_page_visibility(slug) != trip_quality.PUBLIC:
            html_out = _html_noindex(html_out)
        lock = _page_locks.get(slug)
        if lock is None:
            lock = asyncio.Lock()
            _page_locks[slug] = lock
        # Same lock as the first view's enhancement, so neither write is lost.
        async with lock:
            await asyncio.to_thread(
                write_text_atomic, os.path.join(PAGES_DIR, f"{slug}.html"), html_out
            )
    except Exception:
        log.warning("background map fill failed for %s", slug, exc_info=True)


def spawn(coro):
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


def prune_jobs():
    cutoff = time.time() - JOB_TTL_SECONDS
    for job_id, job in list(JOBS.items()):
        if job["created"] < cutoff:
            JOBS.pop(job_id, None)


def refresh_job(job):
    if job["status"] in {"queued", "working"} and time.time() - job["created"] > JOB_TIMEOUT_SECONDS:
        job["status"] = "error"
        job["error"] = "This one took too long and was stopped. Your details are still here — try again."


_redirects_cache = None
_PAGE_PREFIXES = ("/pages/", "/page/", "/trip/", "/trips/")


def redirects():
    global _redirects_cache
    if _redirects_cache is not None:
        return _redirects_cache
    path = os.path.join(ROOT_DIR, "content", "redirects.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    clean = {}
    if isinstance(data, dict):
        for key, value in data.items():
            old, new = str(key), str(value)
            if _SLUG_RE.fullmatch(old) and _SLUG_RE.fullmatch(new):
                clean[old] = new
    _redirects_cache = clean
    return clean


def follow_redirect(slug):
    seen = set()
    while slug in redirects() and slug not in seen:
        seen.add(slug)
        slug = redirects()[slug]
    return slug


def disk_page(slug):
    if is_gone(slug):
        return False
    path = os.path.join(PAGES_DIR, slug + ".html")
    return os.path.isfile(path) and _inside(path, PAGES_DIR)


def legacy_page(slug):
    if is_gone(slug):
        return False
    path = os.path.join(LEGACY_DIR, slug + ".html")
    return os.path.isfile(path) and _inside(path, LEGACY_DIR)


def curated_or_disk(slug):
    return disk_page(slug) or (bool(slug) and os.path.isfile(curated_path(slug)) and _inside(curated_path(slug), CONTENT_DIR))


def live_page(slug):
    """A slug that should return 200. Redirect sources are not live when their target is."""
    if not _SLUG_RE.fullmatch(slug or ""):
        return False
    target = follow_redirect(slug)
    if target != slug and curated_or_disk(target):
        return False
    if curated_or_disk(slug):
        return True
    return legacy_page(slug)


def public_sitemap_slug(slug):
    """Canonical slug to list in the sitemap, or None for a redirect source or dead page."""
    if not _SLUG_RE.fullmatch(slug or ""):
        return None
    target = follow_redirect(slug)
    if target != slug and (curated_or_disk(target) or live_page(target)):
        slug = target
    if live_page(slug):
        return slug
    return None


def closest_slug(name):
    """Best current trip when a URL names a city we publish but not an exact page."""
    text = name.replace("-", " ")
    city = ""
    for key in _PLACE_KEYS:
        if key in text:
            city = key
            break
    if not city:
        return None
    token = city.replace(" ", "-")
    tokens = set(name.split("-"))
    candidates = []
    for slug in curated_slugs():
        if slug == token or slug.startswith(token + "-") or f"-{token}-" in f"-{slug}-":
            candidates.append(slug)
    if not candidates:
        return None
    candidates.sort(key=lambda slug: (-len(set(slug.split("-")) & tokens), slug))
    return candidates[0]


def resolve_page_slug(name):
    """Return the slug to show. None when nothing we publish matches."""
    if not _SLUG_RE.fullmatch(name or ""):
        return None
    if is_gone(name):
        return None
    if name in redirects():
        target = follow_redirect(name)
        if curated_or_disk(target):
            return target
    if curated_or_disk(name) or legacy_page(name):
        return name
    fuzzy = closest_slug(name)
    if fuzzy and (curated_or_disk(fuzzy) or legacy_page(fuzzy)):
        return fuzzy
    return None


def desired_path(path):
    """Canonical path for a GET, or None when the path should be handled as-is."""
    original = path or "/"
    cleaned = original
    if cleaned != "/" and cleaned.endswith("/"):
        cleaned = cleaned.rstrip("/") or "/"
    while "//" in cleaned:
        cleaned = cleaned.replace("//", "/")
    folded = cleaned.lower()
    if folded in {"/index.html", "/home", "/index"}:
        cleaned = "/"
    elif folded == "/sitemap":
        cleaned = "/sitemap.xml"
    elif folded == "/robots":
        cleaned = "/robots.txt"
    elif folded in {"/blog", "/blog.html"}:
        cleaned = "/destinations"
    elif folded == "/pages":
        cleaned = "/destinations"
    elif folded in {"/page", "/trip", "/trips"}:
        cleaned = "/"
    else:
        for prefix in _PAGE_PREFIXES:
            if folded.startswith(prefix):
                rest = cleaned[len(prefix):]
                if rest.lower().endswith(".html"):
                    rest = rest[:-5]
                rest = rest.lower()
                if not _SLUG_RE.fullmatch(rest):
                    return None
                target = resolve_page_slug(rest)
                if not target:
                    canon = f"/pages/{rest}.html"
                    return canon if canon != original else None
                canon = f"/pages/{target}.html"
                return canon if canon != original else None
    return cleaned if cleaned != original else None


_GENERATED_SLUG_RE = re.compile(r"^.+-\d{12}-[0-9a-f]{4}$", re.I)


def migrate_legacy_state():
    """Move index, social-proof and wiki caches off the deploy directory if needed."""
    copied = 0
    if copy_if_missing(LEGACY_INDEX_FILE, INDEX_FILE):
        copied += 1
    dest_db = social_proof.db_path()
    if copy_if_missing(LEGACY_SOCIAL_PROOF_DB, dest_db):
        copied += 1
    if copy_if_missing(LEGACY_SOCIAL_PROOF_DB + ".salt", dest_db + ".salt"):
        copied += 1
    if copy_if_missing(LEGACY_WIKI_CACHE, WIKI_CACHE_PATH):
        copied += 1
    if copy_if_missing(LEGACY_COORD_CACHE, _coord_cache_path()):
        copied += 1
    return copied


def _created_from_slug(slug):
    match = re.search(r"-(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})-[0-9a-f]{4}$", slug or "", re.I)
    if not match:
        return "", None
    year, month, day, hour, minute = match.groups()
    created_at = f"{year}-{month}-{day}"
    try:
        created_ts = int(datetime(
            int(year), int(month), int(day), int(hour), int(minute), tzinfo=timezone.utc
        ).timestamp())
    except ValueError:
        created_ts = None
    return created_at, created_ts


def _title_from_page(path):
    import trip_scan
    facts = trip_scan._page_facts(path)
    title = re.sub(r"\s*[|\u2013-]\s*TripAssembler\s*$", "", facts.get("title") or "").strip()
    return title, facts


def _recovery_visibility(entry):
    """Keep a stored quality decision unless the repo lists the slug as private.
    Pre-gate real trips go public; junk, retreat-style, or anything
    flag_test_trips would recommend private stays private."""
    if is_listed_private(entry.get("slug")):
        return trip_quality.PRIVATE
    if entry.get("visibility"):
        return trip_quality.entry_visibility(entry)
    import trip_scan
    reasons = [item for item in trip_scan.reasons_for(entry) if item not in {"orphan_no_record", "already_private"}]
    if reasons:
        return trip_quality.PRIVATE
    return trip_quality.PUBLIC


def recover_generated_pages():
    """Re-register generated HTML on disk that is missing from the index.

    Quality-gate visibility is kept when known. Pre-gate pages with no record
    become public unless flag_test_trips would flag them as test or thin.
    """
    import trip_scan
    if not os.path.isdir(PAGES_DIR):
        return 0
    try:
        protected = set(curated_slugs()) | set(legacy_slugs())
    except Exception:
        protected = set()
    try:
        redirect_slugs = set(redirects())
    except Exception:
        redirect_slugs = set()
    try:
        index = load_index()
    except (OSError, ValueError):
        index = []
    if not isinstance(index, list):
        index = []
    seen = set()
    clean = []
    for item in index:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "")
        if not slug or slug in seen:
            continue
        seen.add(slug)
        clean.append(item)
    meta = load_quality_meta()
    added = 0
    updated_meta = dict(meta) if isinstance(meta, dict) else {}
    for name in sorted(os.listdir(PAGES_DIR)):
        if not name.endswith(".html") or name.startswith("."):
            continue
        slug = name[:-5]
        if slug in seen or slug in protected or slug in redirect_slugs:
            continue
        if not _SLUG_RE.fullmatch(slug):
            continue
        record = updated_meta.get(slug) if isinstance(updated_meta.get(slug), dict) else {}
        if not record and not _GENERATED_SLUG_RE.fullmatch(slug):
            continue
        if is_gone(slug):
            continue
        path = os.path.join(PAGES_DIR, slug + ".html")
        if not os.path.isfile(path) or not _inside(path, PAGES_DIR):
            continue
        title, facts = _title_from_page(path)
        created_at, created_ts = _created_from_slug(slug)
        entry = {
            "slug": slug,
            "title": str(record.get("title") or title or slug.replace("-", " ")),
            "location": str(record.get("location") or ""),
            "created_at": str(record.get("created_at") or created_at or ""),
            "orphan": not bool(record),
            "on_disk": True,
            "facts": facts,
        }
        if record.get("created_ts") not in (None, ""):
            entry["created_ts"] = record["created_ts"]
        elif created_ts is not None:
            entry["created_ts"] = created_ts
        for key in ("reasons", "fingerprint", "ip_hash", "session_hash", "engaged_ms", "inputs"):
            if record.get(key) not in (None, "", []):
                entry[key] = record[key]
        if record.get("visibility"):
            entry["visibility"] = trip_quality.entry_visibility(record)
        visibility = _recovery_visibility(entry)
        stored = {
            "slug": slug,
            "title": entry["title"],
            "location": entry["location"],
            "created_at": entry["created_at"],
            "visibility": visibility,
        }
        if entry.get("created_ts") is not None:
            stored["created_ts"] = entry["created_ts"]
        for key in ("reasons", "fingerprint", "ip_hash", "session_hash", "engaged_ms", "inputs"):
            if entry.get(key) not in (None, "", []):
                stored[key] = entry[key]
        if visibility == trip_quality.PRIVATE and "reasons" not in stored:
            scan_reasons = [item for item in trip_scan.reasons_for(entry) if item not in {"orphan_no_record", "already_private"}]
            if scan_reasons:
                stored["reasons"] = scan_reasons
        clean.append(stored)
        seen.add(slug)
        updated_meta[slug] = stored
        added += 1
    if added:
        # Newest first, matching persist_assembly.
        clean.sort(key=lambda item: -(item.get("created_ts") or 0))
        save_index(clean)
        with _meta_lock:
            write_text_atomic(quality_meta_path(), json.dumps(updated_meta, indent=1, sort_keys=True))
            _meta_cache["key"] = None
        log.info("re-registered %s generated trip(s) missing from the index", added)
    return added


def apply_listed_private():
    """Mark repo-listed slugs private in the index and quality record, as review_trips would."""
    slugs = listed_private_slugs()
    if not slugs:
        return 0
    try:
        index = load_index()
    except (OSError, ValueError):
        index = []
    if not isinstance(index, list):
        index = []
    by_slug = {}
    clean = []
    for item in index:
        if not isinstance(item, dict):
            continue
        slug = str(item.get("slug") or "")
        if not slug or slug in by_slug:
            continue
        by_slug[slug] = item
        clean.append(item)
    loaded_meta = load_quality_meta()
    meta = dict(loaded_meta) if isinstance(loaded_meta, dict) else {}
    changed = 0
    for slug in sorted(slugs):
        if is_gone(slug) or slug in redirects():
            continue
        record = dict(meta[slug]) if isinstance(meta.get(slug), dict) else {}
        entry = by_slug.get(slug)
        already = (
            record.get("visibility") == trip_quality.PRIVATE
            and (entry is None or entry.get("visibility") == trip_quality.PRIVATE)
        )
        if already and record.get("slug") == slug:
            continue
        if not entry and not record and not os.path.isfile(os.path.join(PAGES_DIR, slug + ".html")):
            continue
        title = str((entry or {}).get("title") or record.get("title") or slug.replace("-", " "))
        location = str((entry or {}).get("location") or record.get("location") or "")
        created_at = str((entry or {}).get("created_at") or record.get("created_at") or "")
        stored = dict(record)
        stored.update({
            "slug": slug,
            "title": title,
            "location": location,
            "visibility": trip_quality.PRIVATE,
        })
        if created_at:
            stored["created_at"] = created_at
        if (entry or {}).get("created_ts") not in (None, ""):
            stored["created_ts"] = entry["created_ts"]
        elif record.get("created_ts") not in (None, ""):
            stored["created_ts"] = record["created_ts"]
        reasons = list(stored.get("reasons") or [])
        if not isinstance(reasons, list):
            reasons = [reasons]
        if "listed_private" not in reasons:
            reasons.append("listed_private")
        stored["reasons"] = reasons
        meta[slug] = stored
        if entry is not None:
            entry["visibility"] = trip_quality.PRIVATE
            if "listed_private" not in list(entry.get("reasons") or []):
                entry_reasons = list(entry.get("reasons") or [])
                entry_reasons.append("listed_private")
                entry["reasons"] = entry_reasons
        else:
            clean.append(dict(stored))
            by_slug[slug] = stored
        changed += 1
    if changed:
        clean.sort(key=lambda item: -(item.get("created_ts") or 0))
        save_index(clean)
        with _meta_lock:
            write_text_atomic(quality_meta_path(), json.dumps(meta, indent=1, sort_keys=True))
            _meta_cache["key"] = None
        log.info("marked %s listed private trip(s)", changed)
    return changed


def apply_page_repairs():
    """Startup: apply the exact edits in page_repairs to stored generated pages.

    Generated pages are finished HTML on the disk, so a code change does not
    reach them. Each repair is idempotent. Returns the number of pages changed.
    """
    import page_repairs
    changed = 0
    for slug, spec in page_repairs.REPAIRS.items():
        touched = False
        for path in (os.path.join(PAGES_DIR, slug + ".html"), sidecar_path(slug)):
            if not os.path.isfile(path):
                continue
            try:
                document = read_text(path)
                updated, did = page_repairs.repair_document(slug, document)
                if did:
                    write_text_atomic(path, updated)
                    touched = True
            except OSError:
                log.warning("could not repair %s", path, exc_info=True)
        old, new = spec.get("old_title"), spec.get("new_title")
        if old and new:
            try:
                index = load_index()
                if isinstance(index, list) and any(
                    isinstance(item, dict) and item.get("slug") == slug and item.get("title") == old
                    for item in index
                ):
                    for item in index:
                        if isinstance(item, dict) and item.get("slug") == slug and item.get("title") == old:
                            item["title"] = new
                    save_index(index)
                    touched = True
                record = load_quality_meta().get(slug)
                if isinstance(record, dict) and record.get("title") == old:
                    save_quality_meta(slug, {**record, "title": new})
                    touched = True
            except (OSError, ValueError):
                log.warning("could not update the index title for %s", slug, exc_info=True)
        if touched:
            changed += 1
            log.info("repaired stored page %s", slug)
    if changed:
        _page_mem.clear()
    return changed


def prepare_persistent_state():
    """Startup: keep durable state on the pages disk and recover orphan trips."""
    os.makedirs(PAGES_DIR, exist_ok=True)
    migrate_legacy_state()
    recover_generated_pages()
    apply_page_repairs()
    apply_listed_private()


@asynccontextmanager
async def _app_lifespan(_application):
    prepare_persistent_state()
    # Destination hubs and country hubs ask for every place page. Build that index before the first request.
    try:
        programmatic.load_pages()
        programmatic.places()
    except Exception:
        log.exception("Place index warm-up failed")
    # Related links: use the precomputed file, or build them off the request path if it is missing or stale.
    try:
        status = programmatic.start_related_warmup()
        if status != "fresh":
            log.warning("programmatic related.json is %s; building Related links in the background", status)
    except Exception:  # never keep the app from starting
        log.exception("Related links warm-up failed to start")
    # IndexNow: ping programmatic pages that are new or updated since the last boot (background thread).
    try:
        indexnow.start_programmatic_notify(
            lambda: indexnow.programmatic_url_map(sitemap_groups()),
            indexnow.snapshot_path(PAGES_DIR),
        )
    except Exception:  # never keep the app from starting
        log.exception("IndexNow programmatic check failed to start")
    warm_task = asyncio.create_task(_warm_curated_trips())
    try:
        yield
    finally:
        warm_task.cancel()


async def _warm_curated_trips():
    """Render curated trips in the background so the first visitor does not pay the cold lookup."""
    for slug in curated_slugs():
        curated = load_curated(slug)
        if not curated:
            continue
        try:
            # Cache-only: a background warm-up must not spend the geocoder or photo budget
            # or pause lookups for the next visitor.
            await render_curated(curated, slug, 0.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("curated trip warm-up failed for %s", slug, exc_info=True)


app.router.lifespan_context = _app_lifespan


def render_not_found():
    """404 with links to real trips. Unknown URLs only; old URLs redirect instead."""
    cards = []
    seen = set()
    for slug in HOME_TRIP_SLUGS:
        slug = follow_redirect(slug.lower())
        if slug in seen or not live_page(slug):
            continue
        seen.add(slug)
        trip = load_curated(slug) or {"slug": slug, "title": slug.replace("-", " ")}
        trip["slug"] = slug
        token = trip_seo.destination_token(slug, trip.get("location") or "")
        cards.append(trip_card_html(trip, token, photo=city_guides.trip_photo(slug, token)))
        if len(cards) >= 6:
            break
    photo = city_guides.photo(city_guides.SITE_PHOTOS["not_found"])
    grid = ""
    if cards:
        grid = (
            '<section class="nf-trips"><div class="wrap">'
            '<p class="eyebrow">Current trips</p>'
            '<h2 class="section-title">Somewhere you meant to go?</h2>'
            f'<div class="trip-cards">{"".join(cards)}</div></div></section>'
        )
    body = (
        '<section class="nf-hero">'
        + (photo_img_html(photo, 2000, 1000, "A world map with pins", eager=True) if photo else "")
        + photo_credit_html(photo)
        + '<div class="nf-copy"><p class="eyebrow">Error 404 · Off the map</p>'
        "<h1>That page is <em>not here</em></h1>"
        "<p>The link does not match a trip we publish. Browse destinations, or open one of these current trips.</p>"
        '<div class="nf-actions">'
        f'<a class="btn-pill btn-accent" href="{PLAN_HREF}" aria-label="Assemble a trip">Plan trip →</a>'
        '<a class="btn-pill btn-glass" href="/destinations">All destinations</a>'
        '<a class="btn-pill btn-glass" href="/about">About</a></div></div></section>'
        + grid
    )
    return site_shell("Page not found | TripAssembler", body, overlay=True, robots="noindex")


# Public HTML pages that set no Cache-Control of their own (hubs, destinations,
# about, programmatic pages, ...). Short freshness plus stale-while-revalidate so
# repeat visitors and crawlers can reuse a copy while it refreshes.
_PUBLIC_PAGE_CACHE = "public, max-age=300, stale-while-revalidate=3600"
_PUBLIC_PAGE_PREFIXES = (
    "/between",
    "/best-places",
    "/where-to-stay",
    "/places",
    "/destinations",
    "/pages/",
)
_PUBLIC_PAGE_PATHS = frozenset(
    {"/", "/about", "/contact", "/privacy", "/flights", "/ai-trip-planner", "/itinerary-planner"}
)


def _is_public_page_path(path):
    if path in _PUBLIC_PAGE_PATHS:
        return True
    return any(
        path == prefix.rstrip("/") or path.startswith(prefix.rstrip("/") + "/")
        for prefix in _PUBLIC_PAGE_PREFIXES
    )


@app.middleware("http")
async def cache_headers(request, call_next):
    response = await call_next(request)
    if response.status_code != 200 or request.method not in {"GET", "HEAD"}:
        return response
    path = request.url.path
    if (
        "cache-control" not in response.headers
        and "set-cookie" not in response.headers
        and response.headers.get("content-type", "").startswith("text/html")
        and _is_public_page_path(path)
    ):
        # Only pages that chose no policy. Private or noindex trip pages,
        # /saved, /api/*, admin, and job pages keep the headers they set.
        response.headers["Cache-Control"] = _PUBLIC_PAGE_CACHE
    if path in {"/styles.css", "/trip.css", "/site.css"} or (path.startswith("/pages/") and path not in {"/pages", "/pages/"}):
        # Trip HTML sets a short max-age itself because the saved/shared count is live.
        # A versioned stylesheet sets a longer Cache-Control itself.
        response.headers.setdefault("Cache-Control", "public, max-age=86400")
    elif path in {"/sitemap.xml", "/robots.txt", indexnow.KEY_PATH} or path.startswith("/sitemaps/"):
        response.headers.setdefault("Cache-Control", "public, max-age=3600")
    elif path == "/":
        response.headers.setdefault("Cache-Control", "public, max-age=60")
    return response


def _request_host(request):
    return (request.headers.get("host") or "").split(":")[0].lower()


def _forwarded_proto(request):
    """Client scheme from the proxy. Empty when the header is absent (local dev)."""
    raw = request.headers.get("x-forwarded-proto") or ""
    return raw.split(",")[0].strip().lower()


def _is_https_request(request):
    proto = _forwarded_proto(request)
    if proto:
        return proto == "https"
    return (request.url.scheme or "").lower() == "https"


def _has_page_param(request):
    return any((key or "").lower() == "page" for key in request.query_params.keys())


def _canonical_redirect(request):
    """Location for a 301, or None when this request should be served.

    http://tripassembler.com/x becomes https://www.tripassembler.com/x in one hop,
    and the query string comes along. The canonical https://www host keeps
    utm_*, ref, fbclid, and gclid so analytics can read them. rel=canonical
    is the clean URL. /healthz is never redirected. A missing X-Forwarded-Proto
    stays put, except on a production host, which still publishes as https://www.
    """
    if request.method not in {"GET", "HEAD"}:
        return None
    path = request.url.path or "/"
    if path == "/healthz":
        return None
    host = _request_host(request)
    proto = _forwarded_proto(request)
    insecure = proto == "http" or (not proto and host in _PRODUCTION_HOSTS)
    off_host = host in _PRODUCTION_HOSTS and host != "www.tripassembler.com"
    target = desired_path(path) or path
    query = request.url.query
    suffix = ("?" + query) if query else ""
    if not (insecure or off_host or target != path):
        return None
    if insecure or host in _PRODUCTION_HOSTS:
        return f"{_CANONICAL_ORIGIN}{target}{suffix}"
    return f"{target}{suffix}"


def _transport_headers(request, response):
    """HSTS on https responses for production hosts. ?page= copies are noindex."""
    if _is_https_request(request) and _request_host(request) in _PRODUCTION_HOSTS:
        response.headers["Strict-Transport-Security"] = _HSTS_VALUE
    if _has_page_param(request):
        # No route is paginated. ?page=N repeats the same document, so a
        # self-referencing canonical would ask Google to index a duplicate.
        # The canonical link stays the clean https://www URL, without ?page=.
        response.headers.setdefault("X-Robots-Tag", "noindex")
    return response


@app.middleware("http")
async def canonical_requests(request, call_next):
    """301 apex and plain http to https://www, and old trip URLs to one path.

    Query strings, including utm_*, stay on the URL. The canonical link is clean.
    """
    location = _canonical_redirect(request)
    if location:
        return _transport_headers(request, RedirectResponse(location, status_code=301))
    response = await call_next(request)
    return _transport_headers(request, response)


@app.middleware("http")
async def restrict_blocked_countries(request, call_next):
    """Drop CN/IN visitors before redirects, HTML rendering, or GA4 injection."""
    blocked = await geo_block.maybe_block(request)
    if blocked is not None:
        return blocked
    return await call_next(request)


# --- Admin review of visitor-generated trips ---------------------------------------------
# Off unless TA_ADMIN_SECRET is set (then every route answers 404). Bearer auth,
# constant-time compare, per-IP lockout. Never logs the token. No-store, noindex,
# and under /api/, which robots.txt already disallows; none of it is in the sitemap.
ADMIN_GATE = trip_review.AuthGate()
_review_lock = threading.Lock()
_ADMIN_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"}


def _admin_json(body, status=200, headers=None):
    merged = dict(_ADMIN_HEADERS)
    merged.update(headers or {})
    return JSONResponse(body, status_code=status, headers=merged)


def _admin_denied(request):
    """None when the bearer token is valid, else the response to send."""
    peer = request.client.host if request.client else ""
    ip = trip_quality.client_ip(request.headers, peer)
    status, retry = ADMIN_GATE.check(os.getenv("TA_ADMIN_SECRET", "").strip(), request.headers.get("authorization"), ip)
    if status == "ok":
        return None
    if status == "disabled":
        return _admin_json({"detail": "Not Found"}, 404)
    if status == "locked":
        return _admin_json({"error": "too_many_attempts"}, 429, {"Retry-After": str(retry)})
    return _admin_json({"error": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer"})


def _is_curated_slug(name):
    return (
        name in set(curated_slugs()) or name in set(legacy_slugs())
        or os.path.isfile(curated_path(name))
    )


def _review_rows():
    metas = {str(item.get("slug")): item for item in generated_entries(include_private=True)}
    return trip_review.build_rows(
        PAGES_DIR, INDEX_FILE, redirects(), set(gone_slugs()),
        disk_page_visibility, lambda slug: metas.get(slug),
    )


def _review_item(row):
    stops, excerpt = trip_review.page_facts(os.path.join(PAGES_DIR, row["slug"] + ".html"))
    inputs = row["inputs"]
    return {
        "slug": row["slug"],
        "url": f"{BASE_URL}/pages/{row['slug']}.html",
        "tier": row["tier"],
        "reasons": row["reasons"],
        "created_at": row["created_at"],
        "title": row["title"],
        "location": row["location"],
        "from": (inputs or {}).get("origin"),
        "to": (inputs or {}).get("where"),
        "request": (inputs or {}).get("request"),
        "inputs": inputs,
        "stops": stops,
        "excerpt": excerpt,
        "needs_attention": row["needs_attention"],
        "decision": row["decision"],
    }


def _review_list(scope, limit):
    rows, total = trip_review.select(_review_rows(), scope, limit)
    return {
        "scope": scope,
        "limit": limit,
        "total": total,
        "count": len(rows),
        "trips": [_review_item(row) for row in rows],
    }


@app.get("/api/admin/reviews")
async def admin_reviews(request: Request, scope: str = "attention", limit: str = ""):
    denied = _admin_denied(request)
    if denied:
        return denied
    scope = (scope or "attention").strip().lower()
    if scope not in trip_review.SCOPES:
        return _admin_json({"error": "scope must be attention or all"}, 422)
    try:
        count = int(limit) if str(limit).strip() else trip_review.DEFAULT_LIMIT
    except ValueError:
        return _admin_json({"error": "limit must be a whole number"}, 422)
    if count < 1:
        return _admin_json({"error": "limit must be at least 1"}, 422)
    count = min(count, trip_review.MAX_LIMIT)
    return _admin_json(await asyncio.to_thread(_review_list, scope, count))


def _review_set_visibility(name, visibility):
    """Set public or private in the quality record and the index, and make the
    saved page (and its sidecar) agree. Returns the stored record."""
    path = os.path.join(PAGES_DIR, name + ".html")
    meta = load_quality_meta().get(name)
    index = load_index()
    index = index if isinstance(index, list) else []
    entry = next((item for item in index if isinstance(item, dict) and item.get("slug") == name), None)
    record = dict(meta) if isinstance(meta, dict) else {}
    if not record:
        record = dict(entry or {})
    if not record.get("slug"):
        title, _facts = _title_from_page(path) if os.path.isfile(path) else ("", {})
        created_at, created_ts = _created_from_slug(name)
        record.update({
            "slug": name,
            "title": str(title or name.replace("-", " ")),
            "location": str(record.get("location") or ""),
            "created_at": str(created_at or ""),
        })
        if created_ts is not None:
            record["created_ts"] = created_ts
    record["slug"] = name
    record["visibility"] = visibility
    save_quality_meta(name, record)
    if entry is not None:
        entry["visibility"] = visibility
        save_index(index)
    else:
        row = {k: v for k, v in record.items() if k != "inputs"}
        index.insert(0, row)
        index.sort(key=lambda item: -(item.get("created_ts") or 0) if isinstance(item, dict) else 0)
        save_index(index)
    for target in (path, sidecar_path(name)):
        if not os.path.isfile(target):
            continue
        document = read_text(target)
        updated = _html_noindex(document) if visibility == trip_quality.PRIVATE else trip_review.strip_noindex(document)
        if updated != document:
            write_text_atomic(target, updated)
    _page_mem.pop(name, None)
    return record


def _review_apply(name, decision):
    """Returns (status, body). Runs in a worker thread, one decision at a time."""
    with _review_lock:
        tombstoned = name in trip_review.deleted_slugs(PAGES_DIR)
        if tombstoned:
            if decision == "delete":
                return 200, {"slug": name, "decision": "delete", "already": True,
                             "decided_at": trip_review.load_decisions(PAGES_DIR)[name]["at"]}
            return 409, {"error": "already_deleted", "detail": "This trip was deleted and answers 410."}
        if name in redirects():
            return 409, {"error": "redirected", "detail": "This slug is a reviewed 301, not a trip to moderate."}
        known = any(str(item.get("slug")) == name for item in generated_entries(include_private=True))
        known = known or os.path.isfile(os.path.join(PAGES_DIR, name + ".html"))
        if not known:
            return 404, {"error": "not_found"}
        if decision == "publish" and is_listed_private(name):
            return 409, {"error": "listed_private",
                         "detail": "Listed in content/private.json, which wins. Remove it there to publish."}
        if decision == "publish":
            _review_set_visibility(name, trip_quality.PUBLIC)
        elif decision == "keep_private":
            _review_set_visibility(name, trip_quality.PRIVATE)
        record = trip_review.record_decision(PAGES_DIR, name, decision, write_text_atomic)
        _gone_cache["key"] = None
        _page_mem.pop(name, None)
    if decision == "publish":
        try:
            indexnow.notify_published(name, public=True)
        except Exception:
            log.warning("indexnow ping failed for %s", name, exc_info=True)
    log.info("admin review: %s -> %s", name, decision)
    return 200, {
        "slug": name,
        "decision": decision,
        "decided_at": record["at"],
        "tier": None if decision == "delete" else (
            trip_quality.PUBLIC if decision == "publish" else trip_quality.PRIVATE
        ),
        "url": f"{BASE_URL}/pages/{name}.html",
    }


@app.post("/api/admin/reviews/trips/{slug}")
async def admin_review_decide(slug: str, request: Request):
    denied = _admin_denied(request)
    if denied:
        return denied
    name = str(slug or "").lower()
    if not _SLUG_RE.fullmatch(name):
        return _admin_json({"error": "not_found"}, 404)
    if _is_curated_slug(name):
        return _admin_json({"error": "curated_page", "detail": "Curated and legacy pages are never moderated here."}, 422)
    try:
        body = await request.json()
    except Exception:
        body = None
    decision = body.get("decision") if isinstance(body, dict) else None
    if decision not in trip_review.DECISIONS:
        return _admin_json({"error": "decision must be publish, keep_private or delete"}, 422)
    lock = _page_locks.get(name)
    if lock is None:
        lock = asyncio.Lock()
        _page_locks[name] = lock
    async with lock:
        status, payload = await asyncio.to_thread(_review_apply, name, decision)
    return _admin_json(payload, status)


# --- Location autosuggest for the trip form ---------------------------------------------
# Photon (komoot, OpenStreetMap data, no key) for search-as-you-type; Nominatim
# (already used for map pins) for three-letter airport codes such as SFO.
PHOTON_URL = "https://photon.komoot.io/api/"
_SUGGEST_TYPES = {"city", "town", "village", "municipality", "borough", "suburb", "island", "county", "state", "country", "province", "region", "district"}
_suggest_cache = {}
_suggest_lock = threading.Lock()


def _suggest_label(name, parts):
    bits = [name]
    for part in parts:
        part = " ".join(str(part or "").split())
        if part and part.casefold() not in {b.casefold() for b in bits}:
            bits.append(part)
    return ", ".join(bits)


def _photon_suggestions(query):
    params = {"q": query, "limit": "15", "lang": "en"}
    url = PHOTON_URL + "?" + urlencode(params)
    with httpx.Client(timeout=httpx.Timeout(4.0, connect=2.0)) as client:
        response = client.get(url, headers={"User-Agent": trip_geo.NOMINATIM_UA})
    if response.status_code != 200:
        return []
    data = response.json()
    out = []
    for feature in (data or {}).get("features") or []:
        props = feature.get("properties") or {}
        coords = (feature.get("geometry") or {}).get("coordinates") or []
        name = props.get("name")
        key, value = props.get("osm_key"), props.get("osm_value")
        is_airport = key == "aeroway" and value == "aerodrome"
        if not name or not (is_airport or (key == "place" and value in _SUGGEST_TYPES) or key == "boundary"):
            continue
        if len(coords) < 2:
            continue
        region = props.get("state") or ""
        if region and (region.casefold() == name.casefold() or name.casefold() in region.casefold()):
            region = ""
        kind = "airport" if is_airport else (value if key == "place" else props.get("type") or value or "place")
        out.append({
            "label": _suggest_label(name, [region, props.get("country")]),
            "kind": kind,
            "_prefix": name.casefold().startswith(query.casefold()),
            "country": props.get("country") or "",
            "lat": round(float(coords[1]), 6),
            "lng": round(float(coords[0]), 6),
        })
    return out


def _nominatim_code_suggestions(query):
    data = trip_geo._nominatim_fetch({"q": query, "format": "jsonv2", "limit": "5", "addressdetails": "1"})
    out = []
    for item in data or []:
        if not isinstance(item, dict):
            continue
        address = item.get("address") or {}
        name = item.get("name") or str(item.get("display_name") or "").split(",")[0]
        pair = trip_geo.lat_lng({"lat": item.get("lat"), "lng": item.get("lon")})
        if not name or not pair:
            continue
        out.append({
            "label": _suggest_label(name, [address.get("city") or address.get("town"), address.get("country")]),
            "kind": "airport" if item.get("category", item.get("class")) == "aeroway" else (item.get("type") or "place"),
            "country": address.get("country") or "",
            "lat": pair[0],
            "lng": pair[1],
        })
    return out


def place_suggestions(query):
    query = " ".join(str(query or "").split())[:80]
    if len(query) < 2:
        return []
    key = query.casefold()
    with _suggest_lock:
        if key in _suggest_cache:
            return _suggest_cache[key]
    found = []
    if re.fullmatch(r"[A-Za-z]{3}", query):
        try:
            found.extend(_nominatim_code_suggestions(query.upper() + " airport"))
        except Exception:
            pass
    try:
        found.extend(_photon_suggestions(query))
    except Exception:
        log.info("place suggest failed for %r", query)
    seen = set()
    unique = []
    for item in found:
        k = item["label"].casefold()
        if k in seen:
            continue
        seen.add(k)
        unique.append(item)
    rank = {"city": 0, "airport": 0, "town": 1, "state": 2, "province": 2, "region": 2, "island": 2,
            "country": 2, "municipality": 3, "borough": 3, "suburb": 3, "county": 4, "district": 5, "village": 5}
    unique.sort(key=lambda item: (not item.get("_prefix", True), rank.get(item.get("kind"), 4)))
    for item in unique:
        item.pop("_prefix", None)
    unique = unique[:6]
    with _suggest_lock:
        if len(_suggest_cache) > 2000:
            _suggest_cache.clear()
        _suggest_cache[key] = unique
    return unique


@app.get("/api/place-suggest")
async def api_place_suggest(q: str = ""):
    items = await asyncio.to_thread(place_suggestions, q)
    return JSONResponse({"suggestions": items}, headers={"Cache-Control": "public, max-age=3600"})


@app.get("/healthz")
async def healthz():
    """Cheap liveness check. Ping it to keep a free Render instance from sleeping."""
    return Response(content="ok", media_type="text/plain", headers={"Cache-Control": "no-store"})


@app.get("/", response_class=HTMLResponse)
async def home(
    example: str = "",
    where: str = "",
    origin: str = "",
    budget: str = "",
    who: str = "",
    must: str = "",
    when: str = "",
    interests: str = "",
    travel_mode: str = "",
    flight_priority: str = "",
    trip_style: str = "",
    pace: str = "",
    budget_level: str = "",
    spend_more: str = "",
    budget_total: str = "",
    budget_currency: str = "",
):
    fields = fields_from(
        where, budget, who, must, when, interests,
        origin=origin, travel_mode=travel_mode, flight_priority=flight_priority,
        trip_style=trip_style, pace=pace, budget_level=budget_level, spend_more=spend_more,
        budget_total=budget_total, budget_currency=budget_currency,
    )
    if example == "1" and not any(value for key, value in fields.items() if key not in {"travel_mode", "budget_total_raw", "budget_currency_raw"}):
        fields = dict(EXAMPLE_FIELDS)
    return render_home(values=fields)


def screen_submission(http_request, fields, free_text="", engaged=""):
    """Run the field-level gate for one /assemble post. Returns (verdict, stored).

    `stored` is what the job keeps for later: the tier so far, reasons, a
    fingerprint and hashed visitor ids. Raw IPs are never kept or logged.
    """
    headers = http_request.headers if http_request is not None else {}
    peer = http_request.client.host if http_request is not None and http_request.client else ""
    ip = trip_quality.client_ip(headers, peer)
    cookies = http_request.cookies if http_request is not None else {}
    key = _quality_key()
    ip_hash = trip_quality.hash_value(key, "ip", ip)
    session_hash = trip_quality.hash_value(key, "session", cookies.get("ta_vid") or "")
    try:
        engaged_ms = max(0, min(int(float(str(engaged or "").strip())), 6 * 3600 * 1000)) if str(engaged or "").strip() else None
    except ValueError:
        engaged_ms = None
    fp = trip_quality.fingerprint(fields)
    context = LIMITER.snapshot(ip_hash, fp)
    public = [item for item in generated_entries() if item.get("fingerprint")]
    context.update(
        engaged_ms=engaged_ms,
        admin_ip=trip_quality.ip_in_cidrs(ip, os.getenv("ADMIN_IP_CIDRS", "")),
        public_fingerprints={item["fingerprint"] for item in public},
        public_near={trip_quality.near_fingerprint_of(item["fingerprint"]) for item in public},
    )
    probe = dict(fields)
    probe["request"] = free_text
    verdict = trip_quality.classify_fields(probe, context, EXAMPLE_FIELDS)
    stored = {
        "tier": verdict["tier"],
        "reasons": verdict["reasons"],
        "fingerprint": fp,
        "ip_hash": ip_hash,
        "session_hash": session_hash,
    }
    if engaged_ms is not None:
        stored["engaged_ms"] = engaged_ms
    if verdict["tier"] != trip_quality.REJECTED:
        LIMITER.record_start(ip_hash, fp)
    return verdict, stored


def _quality_key():
    seed = os.getenv("FORM_TOKEN_SECRET") or os.getenv("OPENAI_API_KEY") or ""
    if not seed:
        seed = _FORM_FALLBACK_SEED
    return hashlib.sha256(("tripassembler-quality|" + seed).encode("utf-8")).digest()


@app.post("/assemble")
async def assemble(
    http_request: Request,
    where: str = Form(""),
    origin: str = Form(""),
    budget: str = Form(""),
    who: str = Form(""),
    must: str = Form(""),
    when: str = Form(""),
    interests: str = Form(""),
    travel_mode: str = Form(""),
    flight_priority: str = Form(""),
    trip_style: str = Form(""),
    pace: str = Form(""),
    budget_level: str = Form(""),
    spend_more: str = Form(""),
    budget_total: str = Form(""),
    budget_currency: str = Form(""),
    form_ts: str = Form(""),
    website: str = Form(""),
    request: str = Form(""),
    engaged: str = Form("", alias="formEngagedMs"),
    dest_place: str = Form(""),
    dest_lat: str = Form(""),
    dest_lng: str = Form(""),
    origin_place: str = Form(""),
    origin_lat: str = Form(""),
    origin_lng: str = Form(""),
):
    fields = present_fields(fields_from(
        where, budget, who, must, when, interests,
        origin=origin, travel_mode=travel_mode, flight_priority=flight_priority,
        trip_style=trip_style, pace=pace, budget_level=budget_level, spend_more=spend_more,
        budget_total=budget_total, budget_currency=budget_currency,
    ))
    fields.update(selected_place_fields(
        fields, dest_place, dest_lat, dest_lng, origin_place, origin_lat, origin_lng,
    ))
    if str(website or "").strip():
        log.info("assemble: honeypot field filled; not starting a job")
        return HTMLResponse(render_home(SPAM_ERROR, fields), status_code=400)
    problem = check_form_token(form_ts)
    if problem:
        log.info("assemble: form check failed (%s); not starting a job", problem)
        message = FAST_ERROR if problem == "too_fast" else STALE_ERROR
        return HTMLResponse(render_home(message, fields), status_code=400)
    if not fields["where"] or len(fields["where"]) < 2:
        return HTMLResponse(
            render_home("Add a destination so we know where to plan.", fields),
            status_code=400,
        )
    if trip_form.is_road_trip(fields) and (not fields["origin"] or len(fields["origin"]) < 2):
        return HTMLResponse(render_home(trip_form.DRIVE_START_ERROR, fields), status_code=400)
    budget_issues = trip_form.budget_problems({
        "budget_total": budget_total,
        "budget_currency": budget_currency,
    })
    if budget_issues:
        message = budget_issues.get("budget_total") or budget_issues.get("budget_currency")
        return HTMLResponse(render_home(message, fields), status_code=400)
    free_text = clean_field(request, 400)
    screen, quality = screen_submission(http_request, fields, free_text, engaged)
    quality["inputs"] = trip_review.clean_inputs(fields, free_text)
    if screen["tier"] == trip_quality.REJECTED:
        reason = (screen["reasons"] or ["not_a_place"])[0]
        log.info("assemble: not started (%s)", ",".join(screen["reasons"]))
        limited = reason in trip_quality.RATE_LIMIT_REASONS
        message = trip_quality.REASON_TEXT.get(reason) or SPAM_ERROR
        response = HTMLResponse(render_home(message, fields), status_code=429 if limited else 400)
        if limited:
            response.headers["Retry-After"] = "600"
        return response
    prune_jobs()
    job_id = secrets.token_hex(8)
    JOBS[job_id] = {
        "status": "queued",
        "redirect": "",
        "error": "",
        "retry": retry_query(fields),
        "fields": fields,
        "quality": quality,
        "created": time.time(),
    }
    request_text = compose_request(
        where=fields["where"],
        budget=fields["budget"],
        who=fields["who"],
        must=fields["must"],
        when=fields["when"],
        interests=fields["interests"],
        origin=fields["origin"] if trip_form.is_road_trip(fields) or fields.get("origin") else "",
        travel_mode=fields["travel_mode"],
        trip_style=fields.get("trip_style") or "",
        pace=fields.get("pace") or "",
        budget_level=fields.get("budget_level") or "",
        spend_more=fields.get("spend_more") or "",
        budget_total=fields.get("budget_total") or "",
        budget_currency=fields.get("budget_currency") or "",
        request=free_text,
    )
    spawn(run_job(job_id, request_text))
    return RedirectResponse(f"/assembling/{job_id}", status_code=303)


@app.get("/assembling/{job_id}")
async def assembling(job_id: str):
    headers = {"Cache-Control": "no-store"}
    if not re.fullmatch(r"[a-f0-9]{16}", job_id):
        body, status = render_assembling(None)
        return HTMLResponse(body, status_code=status, headers=headers)
    job = JOBS.get(job_id)
    if not job:
        body, status = render_assembling(None)
        return HTMLResponse(body, status_code=status, headers=headers)
    refresh_job(job)
    redirect = str(job.get("redirect") or "")
    if job["status"] == "done" and redirect.startswith("/pages/"):
        return RedirectResponse(redirect + ("&" if "?" in redirect else "?") + "new=1", status_code=303)
    body, status = render_assembling(job, job_id)
    return HTMLResponse(body, status_code=status, headers=headers)


@app.get("/api/jobs/{job_id}")
async def job_status(job_id: str):
    job = JOBS.get(job_id)
    if not job or not re.fullmatch(r"[a-f0-9]{16}", job_id):
        return JSONResponse(
            {
                "status": "error",
                "redirect": "",
                "error": "This assembly is no longer available. The server may have restarted.",
            },
            status_code=404,
            headers={"Cache-Control": "no-store"},
        )
    refresh_job(job)
    return JSONResponse(
        {
            "status": job["status"],
            "redirect": job.get("redirect") or "",
            "error": job.get("error") or "",
        },
        headers={"Cache-Control": "no-store"},
    )


def _action_json(body, status_code=200):
    return JSONResponse(body, status_code=status_code, headers={"Cache-Control": "no-store"})


EMAIL_LIMITS = trip_ready.EmailLimits()


def email_suppressions():
    return trip_ready.Suppressions(os.path.join(PAGES_DIR, "email-suppressed.json"))


def _email_reply(ok, error="", status=200):
    return JSONResponse({"ok": ok, "error": error}, status_code=status, headers={"Cache-Control": "no-store"})


@app.post("/api/trips/{slug}/email")
async def email_trip(slug: str, request: Request):
    """Email me this trip: one message to the address typed on the fresh-trip panel."""
    if not trip_ready.email_enabled():
        return _email_reply(False, "Email isn't available right now. Copy the link instead.", 404)
    slug = slug.lower()
    if not _SLUG_RE.fullmatch(slug) or not disk_page(slug):
        return _email_reply(False, "We couldn't find that trip.", 404)
    try:
        data = await request.json()
    except Exception:
        data = None
    if not isinstance(data, dict):
        return _email_reply(False, "Enter a valid email address.", 400)
    if str(data.get("website") or "").strip():
        return _email_reply(True)
    address = trip_ready.valid_email(data.get("email"))
    if not address:
        return _email_reply(False, "Enter a valid email address.", 400)
    if data.get("consent") is not True:
        return _email_reply(False, "Tick the box so we can send it.", 400)
    page = trip_ready.read_page_data(read_text(os.path.join(PAGES_DIR, slug + ".html")))
    if page is None:
        return _email_reply(False, "This trip can't be emailed. Copy the link instead.", 409)
    key = _quality_key()
    token = trip_ready.email_token(key, address)
    if email_suppressions().has(token):
        return _email_reply(False, "That address unsubscribed from TripAssembler email.", 403)
    peer = request.client.host if request.client else ""
    ip_hash = trip_quality.hash_value(key, "ip", trip_quality.client_ip(request.headers, peer))
    limited = EMAIL_LIMITS.allow(ip_hash, token)
    if limited:
        return _email_reply(False, "Too many emails for now. Try again later.", 429)
    page_url = f"{BASE_URL}/pages/{slug}.html"
    unsubscribe_url = f"{BASE_URL}/email/unsubscribe?t={token}"
    subject, body, text = trip_ready.build_email(page, page_url, unsubscribe_url)
    try:
        async with httpx.AsyncClient() as http:
            sent = await trip_ready.send_email(http, address, subject, body, text, unsubscribe_url)
    except Exception:
        log.exception("trip email failed for %s", slug)
        sent = False
    if not sent:
        log.warning("trip email not accepted for %s", slug)
        return _email_reply(False, "We couldn't send it. Try again in a minute.", 502)
    log.info("trip email sent for %s", slug)
    return _email_reply(True)


@app.api_route("/email/unsubscribe", methods=["GET", "POST"], response_class=HTMLResponse)
async def email_unsubscribe(t: str = ""):
    """The email's unsubscribe link, and the one-click List-Unsubscribe POST."""
    token = (t or "").strip().lower()
    if re.fullmatch(r"[a-f0-9]{32}", token):
        email_suppressions().add(token)
        message = "You're unsubscribed. TripAssembler won't email this address again."
    else:
        message = "That unsubscribe link isn't valid. Email info@tripassembler.com and we'll remove you."
    body = (
        '<section class="nf-hero"><div class="nf-copy"><p class="eyebrow">Email</p>'
        f"<h1>Unsubscribe</h1><p>{esc(message)}</p>"
        f'<div class="nf-actions"><a class="btn-pill btn-accent" href="/" aria-label="Back to TripAssembler">Go home</a></div>'
        "</div></section>"
    )
    response = HTMLResponse(site_shell("Unsubscribe | TripAssembler", body, robots="noindex"))
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex"
    return response


@app.post("/api/trips/{slug}/action")
async def trip_action(slug: str, request: Request):
    """Count one real save, share, or send. Bots and repeat visits today are ignored."""
    name = slug[:-5] if slug.lower().endswith(".html") else slug
    name = name.lower()
    if not _SLUG_RE.fullmatch(name) or not live_page(name):
        return _action_json({"ok": False, "counted": False, "reason": "not_found"}, 404)
    raw = await request.body()
    if len(raw) > 2048:
        return _action_json({"ok": False, "counted": False, "reason": "bad_request"}, 400)
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, ValueError):
        return _action_json({"ok": False, "counted": False, "reason": "bad_request"}, 400)
    if not isinstance(payload, dict):
        return _action_json({"ok": False, "counted": False, "reason": "bad_request"}, 400)
    action = str(payload.get("action") or "").strip().lower()
    channel = str(payload.get("channel") or "").strip().lower()
    anon = str(payload.get("id") or request.cookies.get("ta_vid") or "").strip()
    user_agent = request.headers.get("user-agent") or ""
    if social_proof.is_bot(user_agent):
        return _action_json({"ok": True, "counted": False, "reason": "bot"})
    if not social_proof.valid_id(anon):
        return _action_json({"ok": True, "counted": False, "reason": "missing_id"})
    if action not in social_proof.ACTIONS or channel not in social_proof.ACTIONS[action]:
        return _action_json({"ok": False, "counted": False, "reason": "bad_request"}, 400)
    try:
        result = await asyncio.to_thread(social_proof.record, name, anon, action, channel)
    except Exception:
        log.exception("social proof write failed")
        return _action_json({"ok": False, "counted": False, "reason": "error"}, 500)
    status = 429 if result.get("reason") == "rate_limited" else 200
    return _action_json(
        {
            "ok": status == 200,
            "counted": bool(result.get("counted")),
            "reason": result.get("reason") or "",
            "travelers": int(result.get("travelers") or 0),
        },
        status,
    )


def _share_head(title, description, url, image_path="/og-share.png"):
    image = BASE_URL + image_path
    return (
        f'<meta name="description" content="{esc(description)}">\n'
        f'<link rel="canonical" href="{esc(url)}">\n'
        f'<meta property="og:title" content="{esc(title)}">\n'
        f'<meta property="og:description" content="{esc(description)}">\n'
        f'<meta property="og:type" content="website">\n'
        f'<meta property="og:url" content="{esc(url)}">\n'
        f'<meta property="og:site_name" content="TripAssembler">\n'
        f'<meta property="og:image" content="{esc(image)}">\n'
        f'<meta property="og:image:width" content="1200">\n'
        f'<meta property="og:image:height" content="630">\n'
        f'<meta property="og:image:alt" content="{esc(OG_IMAGE_ALT)}">\n'
        f'<meta name="twitter:card" content="summary_large_image">\n'
        f'<meta name="twitter:title" content="{esc(title)}">\n'
        f'<meta name="twitter:description" content="{esc(description)}">\n'
        f'<meta name="twitter:image" content="{esc(image)}">\n'
        f'<meta name="twitter:image:alt" content="{esc(OG_IMAGE_ALT)}">\n'
    )


def _paragraphs(text):
    parts = []
    for block in str(text or "").split("\n\n"):
        block = " ".join(block.split())
        if block:
            parts.append(f"<p>{esc(block)}</p>")
    return "".join(parts)


def hub_chip_nav(groups):
    """Plain links to every city hub, in the same chip style as the home form."""
    chips = []
    ordered = sorted(groups.values(), key=lambda item: (item.get("display") or "").casefold())
    for bucket in ordered:
        if not bucket.get("hub"):
            continue
        chips.append(
            f'<a class="chip" href="/destinations/{esc(bucket["token"])}">{esc(bucket["display"])}</a>'
        )
    if not chips:
        return ""
    return '<nav class="chips" aria-label="City guides">' + "".join(chips) + "</nav>"


def home_hubs():
    """City hubs that exist, A to Z: [(token, display, country)]."""
    groups = destination_groups()
    ordered = sorted(groups.values(), key=lambda item: (item.get("display") or "").casefold())
    return [
        (bucket["token"], bucket.get("display") or bucket["token"], bucket.get("country") or "")
        for bucket in ordered
        if bucket.get("hub")
    ]


def _hero_srcset(item):
    return ", ".join(
        f"{city_guides.photo_src(item, width)} {width}w" for width in (480, 640, 824, 1280, 1650, 2000)
    )


def home_hero_html():
    """Rotating hero slides. Curated, hotlinked Unsplash photos; the first is a real <img>.

    The other slides carry data-src/data-srcset, which the page script swaps in
    shortly before each one shows. No Unsplash API call happens on a page view.
    """
    hubs = {token: (display, country) for token, display, country in home_hubs()}
    slides = []
    for token in HOME_HERO_CITIES:
        item = city_guides.city_photo(token)
        if not item or token not in hubs:
            continue
        display, country = hubs[token]
        place = f"{display}, {country}" if country and country.casefold() != display.casefold() else display
        first = not slides
        src = html.escape(city_guides.photo_src(item, 824), quote=True)
        srcset = html.escape(_hero_srcset(item), quote=True)
        photo_alt = " ".join(str(item.get("alt") or "").split())
        if not photo_alt:
            alt_text = place
        elif photo_alt.casefold() == place.casefold() or photo_alt.casefold().startswith(place.casefold()):
            alt_text = photo_alt
        elif place.casefold() in photo_alt.casefold():
            alt_text = photo_alt
        else:
            alt_text = f"{place}: {photo_alt}"
        alt = esc(alt_text)
        if first:
            img = (
                f'<img src="{src}" srcset="{srcset}" sizes="100vw" alt="{alt}" '
                'width="1600" height="1067" fetchpriority="high" decoding="async">'
            )
        else:
            img = (
                f'<img data-src="{src}" data-srcset="{srcset}" sizes="100vw" alt="{alt}" '
                'width="1600" height="1067" decoding="async">'
            )
        state = ' class="hp-slide is-on"' if first else ' class="hp-slide" aria-hidden="true"'
        trip_photos.track_display(item)
        who = html.escape(city_guides.photographer_url(item), quote=True)
        site = html.escape(city_guides.unsplash_url(), quote=True)
        pause = ""
        if first:
            pause = (
                '<button type="button" class="hp-pause" id="heroPause" '
                'aria-pressed="false" aria-controls="heroSlides" aria-label="Pause photos">'
                '<svg class="hp-icon-pause" viewBox="0 0 12 12" width="12" height="12" '
                'aria-hidden="true" focusable="false">'
                '<rect x="2.1" y="1.4" width="2.7" height="9.2" rx="0.45" fill="currentColor"/>'
                '<rect x="7.2" y="1.4" width="2.7" height="9.2" rx="0.45" fill="currentColor"/>'
                "</svg>"
                '<svg class="hp-icon-play" viewBox="0 0 12 12" width="12" height="12" '
                'aria-hidden="true" focusable="false" hidden>'
                '<path d="M3.1 1.6v8.8L10.5 6z" fill="currentColor"/>'
                "</svg>"
                "</button>"
            )
        slides.append(
            f'<figure{state} data-place="{esc(display)}">{img}'
            '<figcaption class="hp-credit">'
            f"{pause}"
            '<span class="hp-credit-copy">'
            f'<a class="hp-credit-place" href="/destinations/{esc(token)}">{esc(display)}</a>'
            f' · Photo by <a href="{who}" target="_blank" rel="noopener">{esc(item.get("name"))}</a>'
            f' on <a href="{site}" target="_blank" rel="noopener">Unsplash</a>'
            "</span></figcaption></figure>"
        )
    return "".join(slides)


def _per_day(trip):
    budget = trip.get("budget") if isinstance(trip.get("budget"), dict) else {}
    text = " ".join(str(budget.get("per_day_total") or "").split())
    if "$" not in text or not re.search(r"\d", text):
        return ""
    return f"{text} / day"


def home_trip_cards_html():
    """Photo cards for the homepage example trips. Real <a href> on every title."""
    cards = []
    seen = set()
    for slug in HOME_TRIP_SLUGS:
        slug = follow_redirect(slug)
        if slug in seen or not live_page(slug):
            continue
        seen.add(slug)
        trip = load_curated(slug) or {"slug": slug, "title": slug.replace("-", " ")}
        trip["slug"] = slug
        token = trip_seo.destination_token(slug, trip.get("location") or "")
        cards.append(trip_card_html(
            trip, token, photo=city_guides.trip_photo(slug, token), extra_tags=0, price=_per_day(trip),
        ))
    return "".join(cards)


def home_hub_strip_html():
    """Round photo chips, one per city hub, scrolling sideways."""
    chips = []
    for token, display, _country in home_hubs():
        item = city_guides.city_card_photo(token)
        img = photo_img_html(item, 160, 160, "") if item else '<span class="hp-hub-blank" aria-hidden="true"></span>'
        chips.append(
            f'<li><a class="hp-hub" href="/destinations/{esc(token)}">{img}<span>{esc(display)}</span></a></li>'
        )
    if not chips:
        return ""
    return '<ul class="hp-hub-strip" id="hub-strip">' + "".join(chips) + "</ul>"


def home_hub_credit_html():
    """Credit line for the round city photos in the strip, each name a utm link."""
    parts = []
    for token, display, _country in home_hubs():
        item = city_guides.city_card_photo(token)
        if not item or not item.get("name") or not item.get("handle"):
            continue
        trip_photos.track_display(item)
        who = html.escape(city_guides.photographer_url(item), quote=True)
        parts.append(
            f'{esc(display)}, <a href="{who}" target="_blank" rel="noopener">{esc(item.get("name"))}</a>'
        )
    if not parts:
        return ""
    site = html.escape(city_guides.unsplash_url(), quote=True)
    return (
        '<p class="hp-strip-credit">Photo credits, all on '
        f'<a href="{site}" target="_blank" rel="noopener">Unsplash</a>: '
        + " · ".join(parts)
        + "</p>"
    )


def _trip_cards(trips):
    cards = []
    for trip in trips:
        slug = trip.get("slug") or ""
        if not slug:
            continue
        title = trip.get("title") or slug.replace("-", " ")
        hook = str(trip.get("hook") or trip.get("length_label") or "").strip()
        small = f"<small>{esc(hook)}</small>" if hook else ""
        cards.append(
            f'<a class="example" href="/pages/{esc(slug)}.html"><strong>{esc(title)}</strong>{small}</a>'
        )
    return '<div class="examples">' + "".join(cards) + "</div>"


# ---- Redesigned site pages: shared pieces ----------------------------------

_NUMBER_WORDS = {
    1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five",
    6: "Six", 7: "Seven", 8: "Eight", 9: "Nine", 10: "Ten",
}


def photo_img_html(item, width, height, alt, eager=False, css=""):
    """An images.unsplash.com <img> at a fixed crop."""
    if not item:
        return ""
    src = city_guides.photo_src(item, width, height)
    loading = 'fetchpriority="high"' if eager else 'loading="lazy"'
    klass = f' class="{css}"' if css else ""
    srcset = ""
    sizes = ""
    if int(width) > 200:
        widths = (400, 640, 800) if int(width) <= 900 else (480, 640, 824, 1280, 1650, 2000)
        srcset_value = page_perf.unsplash_srcset(src, widths, height=height, base_width=width)
        if srcset_value:
            srcset = f' srcset="{html.escape(srcset_value, quote=True)}"'
            sizes_value = "100vw" if int(width) > 900 else "(max-width: 767px) 92vw, 400px"
            sizes = f' sizes="{sizes_value}"'
            if eager and int(width) >= 1400:
                src = page_perf.unsplash_url(src, 824, max(1, round(int(height) * 824 / int(width))) if height else None)
    return (
        f'<img src="{html.escape(src, quote=True)}"{srcset}{sizes} alt="{esc(alt or item.get("alt") or "")}" '
        f'width="{int(width)}" height="{int(height)}" {loading} decoding="async"{klass}>'
    )


def photo_credit_html(item, css="credit"):
    """Photo by NAME on Unsplash, both links with utm_source=tripassembler."""
    if not item:
        return ""
    trip_photos.track_display(item)
    who = html.escape(city_guides.photographer_url(item), quote=True)
    site = html.escape(city_guides.unsplash_url(), quote=True)
    return (
        f'<div class="{css}">Photo by <a href="{who}" target="_blank" rel="noopener">'
        f'{esc(item.get("name"))}</a> on <a href="{site}" target="_blank" rel="noopener">Unsplash</a></div>'
    )


def wiki_credit_html(image, css="credit-pill"):
    page = safe_url((image or {}).get("page"))
    if not page:
        return ""
    return (
        f'<div class="{css}">Photo via <a href="{page}" target="_blank" rel="noopener">'
        "Wikipedia</a></div>"
    )


def trip_nights(trip):
    """('4 nights', ['Canal belt on foot', ...]) from a trip's hook and nights."""
    hook = str(trip.get("hook") or "").strip()
    parts = [part.strip() for part in hook.split("·") if part.strip()]
    nights = ""
    if parts and re.fullmatch(r"\d+\s+nights?", parts[0], re.I):
        number = int(parts[0].split()[0])
        nights = trip_seo.plural(number, "night")
        parts = parts[1:]
    if not nights:
        try:
            number = int(trip.get("nights") or 0)
        except (TypeError, ValueError):
            number = 0
        if number:
            nights = trip_seo.plural(number, "night")
    return nights, parts


def trip_place(trip, token=""):
    location = " ".join(str(trip.get("location") or "").split())
    if location and location.casefold() not in {"see request", "travel"}:
        return location
    token = token or trip_seo.destination_token(trip.get("slug") or "", location)
    profile = trip_seo.city_profile(token) if token else {}
    bits = [profile.get("display") or "", profile.get("country") or ""]
    return ", ".join(bit for bit in bits if bit)


def trip_card_html(trip, token="", photo=None, wiki_image=None, show_place=True,
                   extra_tags=2, open_link=False, tools="", price=""):
    """Photo card for one trip. The title is the link; credits stay clickable."""
    slug = str(trip.get("slug") or "")
    href = html.escape(f"/pages/{slug}.html", quote=True)
    title = trip.get("title") or slug.replace("-", " ")
    nights, rest = trip_nights(trip)
    place = trip_place(trip, token)
    media = ""
    if photo:
        media = photo_img_html(photo, 800, 600, title) + photo_credit_html(photo, "credit-pill")
    elif wiki_image and safe_url(wiki_image.get("src")):
        media = (
            f'<img src="{safe_url(wiki_image.get("src"))}" alt="{esc(wiki_image.get("title") or title)}" '
            'width="800" height="600" loading="lazy" decoding="async">'
            + wiki_credit_html(wiki_image)
        )
    place_html = f'<span class="trip-card-place">{esc(place)}</span>' if show_place and place else ""
    tags = []
    if nights:
        tags.append(f'<span class="pill">🌙 {esc(nights)}</span>')
    for part in rest[:extra_tags]:
        tags.append(f'<span class="pill">{esc(part)}</span>')
    if price:
        tags.append(f'<span class="pill pill-price">{esc(price)}</span>')
    tags_html = f'<div class="trip-card-tags">{"".join(tags)}</div>' if tags else ""
    open_html = '<div class="trip-card-open" aria-hidden="true">Open itinerary →</div>' if open_link else ""
    return (
        f'<article class="trip-card" data-slug="{esc(slug)}">'
        f'<div class="trip-card-media">{media}{place_html}{tools}</div>'
        f'<div class="trip-card-body"><h3><a class="stretch" href="{href}">{esc(title)}</a></h3>'
        f"{tags_html}{open_html}</div></article>"
    )


def trip_dates_span(trips):
    """(earliest published, latest modified) across trip dicts with a slug."""
    pairs = []
    for trip in trips or []:
        slug = trip.get("slug") if isinstance(trip, dict) else None
        if slug:
            pairs.append(trip_date_pair(slug, created_at=trip.get("created_at")))
    return page_dates.span_of(pairs)


def page_dates_ld(url, name, published, modified, page_type="WebPage"):
    """A WebPage (or CollectionPage) JSON-LD node carrying real publish/updated dates, or ''."""
    published = page_dates.parse_iso(published)
    modified = page_dates.parse_iso(modified)
    if not modified and not published:
        return ""
    node = {"@context": "https://schema.org", "@type": page_type, "name": name, "url": url}
    if published:
        node["datePublished"] = published
    if modified or published:
        node["dateModified"] = modified or published
    return _json_ld_script(node)


def _json_ld_script(payload):
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/ld+json">{data}</script>\n'


def _site_counts(groups=None):
    groups = groups if groups is not None else destination_groups()
    trips = sum(len(bucket.get("trips") or []) for bucket in groups.values())
    hubs = sum(1 for bucket in groups.values() if bucket.get("hub"))
    return trips, len(groups), hubs


# ---- Destinations index ----------------------------------------------------

_SEARCH_ICON = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">'
    '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>'
)

DESTINATIONS_SCRIPT = """<script>
(function () {
  var q = document.getElementById("destQ");
  var chips = document.querySelectorAll(".dest-chip");
  var items = document.querySelectorAll("[data-dest]");
  var empty = document.getElementById("destEmpty");
  var tag = "";
  function apply() {
    var v = ((q && q.value) || "").toLowerCase().trim();
    var shown = 0;
    for (var i = 0; i < items.length; i++) {
      var el = items[i];
      var ok = (!v || (el.getAttribute("data-search") || "").indexOf(v) !== -1) &&
        (!tag || (" " + (el.getAttribute("data-tags") || "") + " ").indexOf(" " + tag + " ") !== -1);
      el.hidden = !ok;
      if (ok) shown++;
    }
    if (empty) empty.style.display = shown ? "none" : "block";
  }
  if (q) q.addEventListener("input", apply);
  for (var c = 0; c < chips.length; c++) {
    chips[c].addEventListener("click", function () {
      tag = this.getAttribute("data-tag") || "";
      for (var k = 0; k < chips.length; k++) chips[k].setAttribute("aria-pressed", chips[k] === this ? "true" : "false");
      apply();
    });
  }
})();
</script>"""


def _search_blob(*parts):
    return esc(" ".join(" ".join(str(part or "").split()) for part in parts).casefold())


def _city_tags(trips):
    found = []
    for trip in trips:
        for key in city_guides.trip_tags(trip):
            if key not in found:
                found.append(key)
    return found


def _dest_tile_html(bucket, feature=False):
    token = bucket["token"]
    display = bucket.get("display") or token
    country = bucket.get("country") or ""
    trips = bucket.get("trips") or []
    photo = city_guides.city_photo(token)
    size = (1100, 1100) if feature else (640, 800)
    img = photo_img_html(photo, size[0], size[1], f"{display}, {country}" if country else display, eager=feature)
    links = []
    for trip in trips[: (3 if feature else 2)]:
        slug = trip.get("slug") or ""
        links.append(
            f'<li><a href="/pages/{esc(slug)}.html">{esc(trip.get("title") or slug)}</a></li>'
        )
    css = "dest-tile is-feature" if feature else "dest-tile"
    return (
        f'<article class="{css}" data-dest="{esc(token)}" data-tags="{esc(" ".join(_city_tags(trips)))}" '
        f'data-search="{_search_blob(display, country, *[trip.get("title") for trip in trips])}">'
        f"{img}"
        f'<span class="dest-count">{esc(trip_seo.plural(len(trips), "itinerary"))}</span>'
        '<div class="dest-tile-body">'
        f'<div class="dest-country">{esc(country)}</div>'
        f'<h2><a class="stretch" href="/destinations/{esc(token)}">{esc(display)}</a></h2>'
        f'<ul class="dest-trips">{"".join(links)}</ul>'
        + photo_credit_html(photo)
        + "</div></article>"
    )


def _more_card_html(bucket):
    token = bucket["token"]
    display = bucket.get("display") or token
    country = bucket.get("country") or ""
    trip = (bucket.get("trips") or [{}])[0]
    slug = trip.get("slug") or ""
    photo = city_guides.city_photo(token)
    nights, rest = trip_nights(trip)
    meta = " · ".join([bit for bit in [nights] + rest[:2] if bit])
    place = f"{display} · {country}" if country and country.casefold() != display.casefold() else display
    thumb = photo_img_html(photo, 240, 240, display) if photo else ""
    credit = ""
    if photo:
        credit = photo_credit_html(photo)
    return (
        f'<article class="more-card" data-dest="{esc(token)}" '
        f'data-tags="{esc(" ".join(city_guides.trip_tags(trip)))}" '
        f'data-search="{_search_blob(display, country, trip.get("title"))}">'
        f'<div class="more-thumb">{thumb}</div>'
        f'<div><small>{esc(place)}</small>'
        f'<h3><a class="stretch" href="/pages/{esc(slug)}.html">{esc(trip.get("title") or slug)}</a></h3>'
        f'<p>{esc(meta)}</p>{credit}</div></article>'
    )


def render_destinations_index():
    groups = destination_groups()
    ordered = sorted(groups.values(), key=lambda item: (item.get("display") or "").casefold())
    hubs = [bucket for bucket in ordered if bucket.get("hub")]
    singles = [bucket for bucket in ordered if not bucket.get("hub")]
    all_trips = [trip for bucket in ordered for trip in bucket.get("trips") or []]
    trip_count, city_count, hub_count = _site_counts(groups)
    description = trip_seo.destinations_meta(trip_count, hub_count)
    title = "Destinations | TripAssembler"
    url = BASE_URL + "/destinations"
    crumbs = [("Home", "/"), ("Destinations", "")]
    feature = None
    for bucket in hubs:
        if feature is None or len(bucket.get("trips") or []) > len(feature.get("trips") or []):
            feature = bucket
    tiles = []
    if feature:
        tiles.append(_dest_tile_html(feature, feature=True))
    for bucket in hubs:
        if bucket is not feature:
            tiles.append(_dest_tile_html(bucket))
    counts = city_guides.tag_counts(all_trips)
    chips = [
        f'<button type="button" class="dest-chip" data-tag="" aria-pressed="true">All '
        f"<span>{len(all_trips)}</span></button>"
    ]
    for key, label in city_guides.TAGS:
        if counts.get(key):
            chip_label = city_guides.TAG_CHIP_LABELS.get(key, label)
            aria = f' aria-label="{esc(label)}"' if chip_label != label else ""
            chips.append(
                f'<button type="button" class="dest-chip" data-tag="{esc(key)}" aria-pressed="false"{aria}>'
                f"{esc(chip_label)} <span>{counts[key]}</span></button>"
            )
    more = "".join(_more_card_html(bucket) for bucket in singles)
    more_html = ""
    if more:
        more_html = (
            '<section class="more-section" aria-labelledby="more-title">'
            '<p class="eyebrow">One-off trips</p>'
            '<h2 class="section-title" id="more-title">More places, one itinerary each</h2>'
            f'<div class="more-grid">{more}</div></section>'
        )
    index_blocks = []
    for bucket in ordered:
        display = bucket.get("display") or "Destination"
        trips = bucket.get("trips") or []
        if bucket.get("hub"):
            heading = f'<h3><a href="/destinations/{esc(bucket["token"])}">{esc(display)}</a></h3>'
        else:
            heading = f"<h3>{esc(display)}</h3>"
        items = "".join(
            f'<li><a href="/pages/{esc(trip.get("slug"))}.html">{esc(trip.get("title") or trip.get("slug"))}</a></li>'
            for trip in trips
        )
        index_blocks.append(f'<div class="all-trips-city">{heading}<ul>{items}</ul></div>')
    every = (
        '<details class="all-trips"><summary>Every itinerary, A to Z by city '
        f'({esc(trip_seo.plural(trip_count, "itinerary"))})</summary>'
        f'<div class="all-trips-grid">{"".join(index_blocks)}</div></details>'
    )
    dest_published, dest_modified = page_dates.for_page_pair("destinations")
    collection = {
                "@type": "CollectionPage",
                "name": "Destinations",
                "url": url,
                "description": description,
            }
    if dest_published:
        collection["datePublished"] = dest_published
    if dest_modified:
        collection["dateModified"] = dest_modified
    payload = {
        "@context": "https://schema.org",
        "@graph": [
            collection,
            {
                "@type": "ItemList",
                "name": "City guides",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": index,
                        "name": bucket.get("display"),
                        "url": f"{BASE_URL}/destinations/{bucket['token']}",
                    }
                    for index, bucket in enumerate(hubs, start=1)
                ],
            },
        ],
    }
    body = (
        '<section class="dest-head"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + '<div class="dest-head-grid"><div>'
        '<h1>Where to <em>next</em></h1>'
        '<p class="lede">Every published itinerary, grouped by city. '
        "A city with more than one trip, or a written guide, has its own page.</p>"
        "</div>"
        '<div class="stat-row">'
        f'<div class="stat"><strong>{trip_count}</strong><span>{"itinerary" if trip_count == 1 else "itineraries"}</span></div>'
        f'<div class="stat"><strong>{city_count}</strong><span>{"city" if city_count == 1 else "cities"}</span></div>'
        "</div></div></div></section>"
        '<div class="dest-filter"><div class="wrap">'
        f'<label class="dest-search">{_SEARCH_ICON}<span class="visually-hidden" hidden>Search</span>'
        '<input id="destQ" type="search" placeholder="Search a city or a trip" aria-label="Search a city or a trip" autocomplete="off"></label>'
        f'<div class="dest-chips" role="group" aria-label="Filter by trip type">{"".join(chips)}</div>'
        "</div></div>"
        '<main class="dest-main"><div class="wrap">'
        f'<div class="dest-grid">{"".join(tiles)}</div>'
        '<p class="dest-empty" id="destEmpty">No city matches that. Try another word, or '
        '<a href="/#plan">assemble your own trip</a>.</p>'
        + more_html
        + _orphan_index_html()
        + every
        + "</div></main>"
    )
    head = (
        _share_head(title, description, url)
        + _json_ld_script(payload)
        + breadcrumb_script(crumbs)
        + "\n"
    )
    return site_shell(title, body, head, DESTINATIONS_SCRIPT, active="destinations")


# ---- City guide ------------------------------------------------------------

def _city_access_html(token, display, country):
    """Getting there: the arrival note, airports, and the plan-your-own link."""
    text = trip_seo.city_access(token)
    if not text:
        return ""
    data = city_guides.guide(token)
    airports = data.get("airports") or ()
    place = f"{display}, {country}" if country else display
    heading = f"Fly into {airports[0][1]}" if airports else f"How to get to {display}"
    rows = []
    for code, name, note in airports:
        rows.append(
            '<div class="airport">'
            f'<div class="airport-code">{esc(code)}</div>'
            f"<div><strong>{esc(name)}</strong><span>{esc(note)}</span></div></div>"
        )
    return (
        '<section class="guide-section" id="there" aria-labelledby="there-title">'
        '<div class="there"><div>'
        f'<p class="eyebrow">Getting to {esc(display)}</p>'
        f'<h2 id="there-title">{esc(heading)}</h2>'
        f'<p data-guide-copy="there">{esc(text)}</p></div>'
        f'<div class="airports">{"".join(rows)}{plan_from_link(place)}</div>'
        "</div></section>"
    )


def _districts_html(token, trips, district_photos):
    seen = {}
    order = []
    for trip in trips:
        for area in trip.get("neighborhoods") or []:
            if not isinstance(area, dict):
                continue
            name = " ".join(str(area.get("name") or "").split())
            why = " ".join(str(area.get("why") or "").split())
            if not name:
                continue
            key = name.casefold()
            if key not in seen:
                seen[key] = {"name": name, "why": why, "trips": []}
                order.append(key)
            seen[key]["trips"].append(trip)
    cards = []
    for key in order[:6]:
        item = seen[key]
        photo = city_guides.photo(district_photos.get(item["name"]))
        if photo:
            media = (
                '<div class="district-media">'
                + photo_img_html(photo, 800, 500, item["name"])
                + photo_credit_html(photo, "credit-pill")
                + "</div>"
            )
        else:
            media = '<div class="district-icon" aria-hidden="true">📍</div>'
        pills = []
        for trip in item["trips"][:2]:
            pills.append(
                f'<span class="pill"><a href="/pages/{esc(trip.get("slug"))}.html">'
                f'{esc(trip.get("title") or trip.get("slug"))}</a></span>'
            )
        cards.append(
            f'<article class="district">{media}<div class="district-body">'
            f'<div class="trip-card-tags">{"".join(pills)}</div>'
            f'<h3>{esc(item["name"])}</h3>'
            + (f"<p>{esc(item['why'])}</p>" if item["why"] else "")
            + "</div></article>"
        )
    if not cards:
        return ""
    return f'<div class="districts">{"".join(cards)}</div>'


# Saved trip pages with no contextual inbound. Link them from the city hub when one exists.
SAVED_ORPHANS = (
    ("best-quiet-hotels-in-lisbon-for-couples-202612010423-f57f", "Quiet hotels in Lisbon for couples", "lisbon"),
    ("best-walkable-hotels-in-tokyo-for-food-lovers-202612010117-99cc", "Walkable hotels in Tokyo for food lovers", "tokyo"),
    ("best-wheelchair-accessible-hotels-in-chicago-202612022154-3463", "Wheelchair-accessible hotels in Chicago", ""),
    ("best-coastal-towns-and-villages-in-croatia-202611292317-28c0", "Coastal towns and villages in Croatia", ""),
)


def _orphan_saved_links(city_token):
    """Orphans whose city hub is this token. Empty token is not used here."""
    if not city_token:
        return []
    out = []
    for slug, title, city in SAVED_ORPHANS:
        if city == city_token and live_page(slug):
            out.append((f"/pages/{slug}.html", title))
    return out


def _orphan_index_html():
    """Orphans with no city hub, linked from /destinations when the page is actually live."""
    out = []
    for slug, title, city in SAVED_ORPHANS:
        if city:
            continue
        if live_page(slug):
            out.append((f"/pages/{slug}.html", title))
    if not out:
        return ""
    return (
        '<section class="more-section" id="saved-trips">'
        '<h2 class="section-title">More saved trips</h2>'
        + _pg_link_list(out, "planner-links")
        + "</section>"
    )


def _guide_trip_cards(token, trips):
    cards = []
    used = set()
    for index, trip in enumerate(trips):
        slug = trip.get("slug") or ""
        photo = city_guides.photo(city_guides.TRIP_PHOTOS.get(slug))
        wiki = None
        if not photo and index == 0:
            photo = city_guides.city_card_photo(token)
        if not photo:
            card_image = trip.get("card_image") if isinstance(trip.get("card_image"), dict) else None
            src = safe_url((card_image or {}).get("src"))
            if card_image and src and src not in used and trip_seo.image_is_relevant(card_image, trip):
                wiki = card_image
                used.add(src)
            else:
                photo = city_guides.city_card_photo(token)
        cards.append(trip_card_html(trip, token, photo=photo, wiki_image=wiki, show_place=False, extra_tags=3, open_link=True))
    css = "trip-cards cols-2" if len(cards) in (1, 2, 4) else "trip-cards"
    return f'<div class="{css}">{"".join(cards)}</div>'


def _climate_html(token, display):
    months = city_guides.climate(token)
    if not months:
        return ""
    bars = "".join(
        f'<div class="month" title="{esc(name)}: {esc(label)}"><i class="season-{esc(code)}"></i>'
        f"<b>{esc(letter)}</b></div>"
        for name, letter, code, label in months
    )
    used = []
    for _name, _letter, code, _label in months:
        if code not in used:
            used.append(code)
    legend = "".join(
        f'<span><i class="season-{esc(code)}"></i>{esc(label)}</span>'
        for code, label in city_guides.CLIMATE_LEGEND
        if code in used
    )
    best = city_guides.best_months(token)
    note = (
        f'<p class="best-note"><strong>Best months:</strong> {esc(best)}. '
        "Read from the guide below; every trip page has its own season notes.</p>"
        if best else ""
    )
    return (
        '<div class="guide-card">'
        f'<div class="months" role="img" aria-label="{esc(display)} months by season">{bars}</div>'
        f'<div class="legend">{legend}</div>{note}</div>'
    )


def _nearby_html(token, groups):
    tiles = []
    for other in trip_seo.nearby_tokens(token, groups):
        bucket = groups.get(other) or {}
        photo = city_guides.city_photo(other)
        name = bucket.get("display") or other
        count = len(bucket.get("trips") or [])
        tiles.append(
            f'<article class="nearby-tile">{photo_img_html(photo, 700, 500, name)}'
            '<div class="nearby-body">'
            f'<small>{esc(bucket.get("country") or "")}</small>'
            f'<h3><a class="stretch" href="/destinations/{esc(other)}">{esc(name)}</a></h3>'
            f'<p>{esc(trip_seo.plural(count, "itinerary"))}</p>'
            + photo_credit_html(photo)
            + "</div></article>"
        )
    if not tiles:
        return '<p><a href="/destinations">All destinations</a></p>'
    return f'<div class="nearby" id="related-destinations">{"".join(tiles)}</div>'


def render_destination_hub(token):
    groups = destination_groups()
    bucket = groups.get(token or "")
    if not bucket or not bucket.get("hub"):
        return None
    display = bucket["display"]
    country = bucket.get("country") or ""
    trips = bucket.get("trips") or []
    title = trip_seo.hub_page_title(display)
    description = trip_seo.hub_meta_description(display, country, trips)
    url = f"{BASE_URL}/destinations/{token}"
    guide = city_guides.guide(token)
    paragraphs = guide["paragraphs"]
    if not paragraphs:
        intro = trip_seo.hub_intro(display, country, trips)
        paragraphs = {"when": " ".join(intro.split())}
    place = f"{display}, {country}" if country else display
    plan_href = "/?" + urlencode({"where": place}) + "#plan"
    photo = guide["photo"]
    count = len(trips)
    chips = []
    if guide["best_months"]:
        chips.append(f'<span class="pill">☀ Best: {esc(guide["best_months"])}</span>')
    nights = sorted({int(trip.get("nights")) for trip in trips if str(trip.get("nights") or "").isdigit()})
    if nights:
        span = trip_seo.plural(nights[0], "night") if len(nights) == 1 else f"{nights[0]}–{nights[-1]} nights"
        chips.append(f'<span class="pill">🌙 {esc(span)}</span>')
    if guide["airports"]:
        codes = " · ".join(code for code, _name, _note in guide["airports"][:2])
        chips.append(f'<span class="pill">✈ {esc(codes)}</span>')
    hero = (
        '<section class="guide-hero">'
        + (photo_img_html(photo, 2000, 1100, f"{display}", eager=True) if photo else "")
        + '<div class="guide-hero-copy">'
        + breadcrumb_nav_from([("Home", "/"), ("Destinations", "/destinations"), (display, "")])
        + f'<p class="eyebrow">{esc(country)} · {esc(trip_seo.plural(count, "itinerary"))}</p>'
        + f'<h1>{esc(display)}<span class="h1-sub"> Itineraries &amp; Where to Stay</span></h1>'
        + f'<p class="guide-lede">{esc(description)}</p>'
        + (f'<div class="guide-chips">{"".join(chips)}</div>' if chips else "")
        + "</div>"
        + photo_credit_html(photo)
        + "</section>"
    )
    tabs = [("trips", "Itineraries", "")]
    if paragraphs.get("when"):
        tabs.append(("when", "Best time", "When to go"))
    if paragraphs.get("stay"):
        tabs.append(("stay", "Stays", "Where to stay"))
    if paragraphs.get("around") or paragraphs.get("cost"):
        tabs.append(("around", "Getting around", ""))
    if trip_seo.city_access(token):
        tabs.append(("there", "Getting there", ""))
    tabs.append(("nearby", "Nearby", ""))
    tabs_html = (
        '<nav class="guide-tabs" aria-label="On this page"><div class="wrap">'
        + "".join(
            f'<a href="#{key}"'
            + (f' aria-label="{esc(aria)}"' if aria else "")
            + f">{esc(label)}</a>"
            for key, label, aria in tabs
        )
        + _plan_anchor(plan_href, "Plan trip", css="tab-plan", style="", aria=f"Plan a {display} trip")
        + "</div></nav>"
    )
    word = _NUMBER_WORDS.get(count)
    trips_heading = (
        f"{word} {'way' if count == 1 else 'ways'} to do {display}" if word else f"{count} ways to do {display}"
    )
    budget_html = ""
    if token == "cancun":
        budget_html = (
            '<h2 class="section-title">Cancun vacation ideas by budget</h2>'
            '<p class="prose">Under $200: a Hotel Zone room in summer, or downtown when the beach rate is higher. '
            'Beachfront under $300 in the Hotel Zone. '
            'Oceanfront luxury at Punta Nizuc is a different category from a budget room. '
            'Winter, especially the weeks around Christmas and the spring school holidays, is when rates jump.</p>'
        )
    orphan_html = ""
    orphans = _orphan_saved_links(token)
    if orphans:
        orphan_html = (
            '<section class="guide-section" id="saved-trips">'
            '<h2 class="section-title">More saved trips</h2>'
            + _pg_link_list(orphans, "planner-links")
            + "</section>"
        )
    sections = [
        '<section class="guide-section" id="trips" aria-labelledby="trips-title">'
        '<p class="eyebrow">Itineraries</p>'
        f'<h2 class="section-title" id="trips-title">{esc(trips_heading)}</h2>'
        + budget_html
        + f'<div style="margin-top:24px">{_guide_trip_cards(token, trips)}</div></section>'
    ]
    if paragraphs.get("when"):
        when_title = guide["when_title"] or f"When to go to {display}"
        sections.append(
            '<section class="guide-section" id="when" aria-labelledby="when-title"><div class="guide-split"><div>'
            '<p class="eyebrow">When to go</p>'
            f'<h2 class="section-title" id="when-title">{esc(when_title)}</h2>'
            f'<p class="prose" data-guide-copy="when">{esc(paragraphs["when"])}</p></div>'
            + _climate_html(token, display)
            + "</div></section>"
        )
    if paragraphs.get("stay"):
        sections.append(
            '<section class="guide-section" id="stay" aria-labelledby="stay-title">'
            '<p class="eyebrow">Where to stay</p>'
            f'<h2 class="section-title" id="stay-title">Where to stay in {esc(display)}</h2>'
            f'<p class="prose" data-guide-copy="stay" style="max-width:860px">{esc(paragraphs["stay"])}</p>'
            + _districts_html(token, trips, guide["district_photos"])
            + "</section>"
        )
    around = paragraphs.get("around") or ""
    cost = paragraphs.get("cost") or ""
    if around or cost:
        cards = []
        if around:
            lead, rest = city_guides.first_sentence(around)
            heading = lead or f"Getting around {display}"
            body = rest if lead else around
            lead_attr = ' data-guide-copy="around-lead"' if lead else ""
            cards.append(
                '<div class="dark-card"><p class="eyebrow">Getting around</p>'
                f'<h2 id="around-title"{lead_attr}>{esc(heading)}</h2>'
                f'<p data-guide-copy="around">{esc(body)}</p></div>'
            )
        if cost:
            cards.append(
                '<div class="guide-card"><p class="eyebrow">What it costs</p>'
                f"<h2>What a night costs in {esc(display)}</h2>"
                f'<p data-guide-copy="cost">{esc(cost)}</p></div>'
            )
        css = "guide-split" if len(cards) == 2 else ""
        sections.append(
            f'<section class="guide-section" id="around" aria-labelledby="around-title"><div class="{css}">'
            + "".join(cards)
            + "</div></section>"
        )
    access = _city_access_html(token, display, country)
    if access:
        sections.append(access)
    saved = most_saved_html(city_token=token)
    if saved:
        sections.append(f'<section class="guide-section">{saved}</section>')
    ideas = pg_hub_section(token, display, country)
    if ideas:
        sections.append(ideas)
    if orphan_html:
        sections.append(orphan_html)
    sections.append(
        '<section class="guide-section" id="nearby" aria-labelledby="nearby-title">'
        '<p class="eyebrow">Related destinations</p>'
        '<h2 class="section-title" id="nearby-title">Nearby, in spirit</h2>'
        + _nearby_html(token, groups)
        + "</section>"
    )
    items = []
    for index, trip in enumerate(trips, start=1):
        items.append({
            "@type": "ListItem",
            "position": index,
            "name": trip.get("title") or trip.get("slug"),
            "url": f"{BASE_URL}/pages/{trip.get('slug')}.html",
        })
    crumbs = [("Home", "/"), ("Destinations", "/destinations"), (display, "")]
    hub_published, hub_modified = trip_dates_span(trips)
    hub_collection = {"@type": "CollectionPage", "name": title, "url": url}
    if hub_published:
        hub_collection["datePublished"] = hub_published
    if hub_modified:
        hub_collection["dateModified"] = hub_modified
    payload = {
        "@context": "https://schema.org",
        "@graph": [
            hub_collection,
            {
                "@type": "ItemList",
                "name": f"{display} itineraries",
                "itemListElement": items,
            },
        ],
    }
    body = hero + tabs_html + '<main class="guide-main"><div class="wrap">' + "".join(sections) + "</div></main>"
    image_path = "/og-share.png"
    head = (
        _share_head(title, description, url, image_path)
        + _json_ld_script(payload)
        + breadcrumb_script(crumbs)
        + "\n"
    )
    return site_shell(title, body, head, active="destinations", overlay=True)


# ---- About and Privacy -----------------------------------------------------

TOC_SCRIPT = """<script>
(function () {
  var links = document.querySelectorAll(".toc a");
  if (!links.length || !("IntersectionObserver" in window)) return;
  var byId = {};
  for (var i = 0; i < links.length; i++) byId[links[i].getAttribute("href").slice(1)] = links[i];
  var io = new IntersectionObserver(function (entries) {
    entries.forEach(function (entry) {
      if (!entry.isIntersecting) return;
      for (var k in byId) byId[k].classList.toggle("is-on", k === entry.target.id);
    });
  }, {rootMargin: "-30% 0px -60% 0px"});
  for (var id in byId) {
    var el = document.getElementById(id);
    if (el) io.observe(el);
  }
})();
</script>"""


def _toc_html(entries):
    items = "".join(f'<li><a href="#{key}">{esc(label)}</a></li>' for key, label in entries)
    return (
        '<nav class="toc" aria-label="On this page"><p class="toc-title">On this page</p>'
        f"<ol>{items}</ol></nav>"
    )


def _text_page(title_tag, description, url, crumb, eyebrow, heading, lede, toc, article, aside, active="",
               dates=(None, None)):
    crumbs = [("Home", "/"), (crumb, "")]
    body = (
        '<section class="text-hero"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + f'<p class="eyebrow">{esc(eyebrow)}</p>'
        + f"<h1>{esc(heading)}</h1>"
        + f'<p class="lede">{esc(lede)}</p>'
        + "</div></section>"
        + '<div class="text-layout">'
        + _toc_html(toc)
        + f'<article class="text-article">{article}</article>'
        + f'<aside><div class="aside-stack">{aside}</div></aside>'
        + "</div>"
    )
    head = (
        _share_head(title_tag, description, url)
        + page_dates_ld(url, heading, dates[0], dates[1])
        + breadcrumb_script(crumbs)
        + "\n"
    )
    return site_shell(title_tag, body, head, TOC_SCRIPT, active=active)


def render_about():
    title = "About TripAssembler"
    description = trip_seo.about_meta()
    url = BASE_URL + "/about"
    trip_count, city_count, hub_count = _site_counts()
    example = city_guides.photo(city_guides.SITE_PHOTOS["about_example"])
    example_html = ""
    if example and live_page("kyoto-luxury-garden-hotels"):
        example_html = (
            '<figure class="example-card">'
            + photo_img_html(example, 1100, 620, "A pagoda above Kyoto at sunset")
            + "<figcaption><small>Example</small>"
            '<blockquote><a class="stretch" href="/pages/kyoto-luxury-garden-hotels.html">'
            "“Kyoto is inland.” The garden-hotel trip says so, then plans the Kamogawa instead.</a></blockquote>"
            "</figcaption>"
            + photo_credit_html(example, "credit-pill")
            + "</figure>"
        )
    article = (
        '<section id="what"><h2>What this site does</h2>'
        "<p>TripAssembler turns a few real constraints into a day-by-day trip. "
        "You say where you want to go, how long, who is coming, "
        "how you want to stay, and what matters. The result is how to get there, neighborhoods, "
        "a few places to stay, and a plan for the days.</p>"
        '<div class="mini-cards">'
        '<div class="mini-card"><div class="step">1</div><strong>Your constraints</strong>'
        "<span>Where, how long, who's coming, budget, what matters</span></div>"
        '<div class="mini-card"><div class="step">2</div><strong>Assembled</strong>'
        "<span>Getting there, neighborhoods, stays, days</span></div>"
        '<div class="mini-card"><div class="step">3</div><strong>Your call</strong>'
        "<span>A starting point. Check prices before you book</span></div>"
        "</div></section>"
        '<section id="curated"><h2>How curated trips are made</h2>'
        "<p>The published trip pages are written one at a time from those same constraints. "
        "A page names the neighborhoods that fit, named hotels drawn from public listings, and what to do each day.</p>"
        "<p>If the request does not fit the place — an ocean view in an inland city, a private pool in a canal house — "
        "the page says so and describes the trip that actually exists. Pages are updated when the premise was wrong, "
        "and the old URL redirects to the corrected one.</p>"
        + example_html
        + "</section>"
        '<section id="build"><h2>How to build your own</h2>'
        "<p>Use the form on the home page. Your answers are sent as a trip request and come back as a new page "
        "with stays, a route, and a day-by-day plan. Treat it as a starting point and check current prices before you book. "
        "There is no account to create.</p>"
        f'<p><a class="btn-pill btn-accent" href="{PLAN_HREF}" style="text-decoration:none;color:#fff" aria-label="Assemble a trip">Plan trip →</a></p>'
        '<p>How we handle the form, saved trips, and analytics is on the <a href="/privacy">privacy page</a>.</p>'
        "</section>"
        + who_behind_html()
    )
    aside = (
        '<div class="aside-card">'
        f"<b>{trip_count}</b><p>published {'itinerary' if trip_count == 1 else 'itineraries'}</p>"
        f"<b>{city_count}</b><p>{'city' if city_count == 1 else 'cities'}, {hub_count} with their own guide</p>"
        '<a href="/destinations">Browse destinations →</a></div>'
        '<div class="aside-card is-dark"><small>No account</small>'
        'Saved trips stay in your browser. <a href="/saved" style="color:#fff">See saved trips →</a></div>'
    )
    toc = [("what", "What this site does"), ("curated", "How curated trips are made"), ("build", "How to build your own")]
    if who_behind_html():
        toc.append(("who", "Who's behind TripAssembler"))
    return _text_page(
        title + " | TripAssembler", description, url, "About TripAssembler", "What this site does",
        "About TripAssembler",
        "A few real constraints in, a day-by-day trip out: how to get there, neighborhoods, "
        "a few places to stay, and a plan for the days.",
        toc, article, aside, active="about", dates=page_dates.for_page_pair("about"))


def render_privacy():
    title = "Privacy"
    description = trip_seo.privacy_meta()
    url = BASE_URL + "/privacy"
    minimum = social_proof.minimum()
    days = social_proof.SOCIAL_PROOF_RETENTION_DAYS
    article = (
        '<section id="accounts"><h2>No accounts</h2>'
        "<p>TripAssembler does not have accounts and does not ask you to sign in. "
        "There is no profile and no password. A trip you save is kept in this browser only.</p></section>"
        '<section id="saved"><h2>Saved and shared trips</h2>'
        "<p>On a trip page you can save the trip or share it. Share can open Gmail, WhatsApp, a text message, "
        "Messenger, or Pinterest, copy the link, or use the share sheet on your device. "
        'The saved list stays in local storage on your device, and the <a href="/saved">Saved</a> page reads it '
        "from there. Saving, sharing, or sending also tells our server that the action happened.</p>"
        "<p>That message includes the trip, the kind of action, and a random anonymous ID. "
        "Your browser creates the ID and keeps it in local storage and a first-party cookie named <code>ta_vid</code>. "
        "We salt the ID and store only the hash. We do not store the raw ID, and we do not store your IP address. "
        "Requests that look like bots, that have no user agent, or that do not include the ID set by the page are not counted.</p>"
        f"<p>The same anonymous ID is counted at most once for a trip on a given day. "
        f"The label on a trip page is how many distinct IDs have saved or shared that trip. "
        f"We show it only after {minimum} travelers, and we do not add to the number ourselves. "
        f"We keep each action record for {days} days and then delete it. "
        f"When the last record for an ID expires, that traveler drops out of the count.</p>"
        '<div class="mini-cards">'
        f'<div class="mini-card"><b>{minimum}</b><span>travelers before a count is shown</span></div>'
        f'<div class="mini-card"><b>{days} days</b><span>then each action record is deleted</span></div>'
        '<div class="mini-card"><b>Hash only</b><span>no raw ID, no IP address stored</span></div>'
        "</div></section>"
        '<section id="form"><h2>What the form is used for</h2>'
        "<p>The home form collects where you are flying or driving from, the destination, "
        "whether you want to fly, drive, or either, a flight priority, the budget, who is traveling, "
        "must-haves, timing, optional interests, and the answer to a short spam check. "
        "That text is used only to assemble the trip. "
        "It is sent to OpenAI (the gpt-4o-mini model) so the plan can be written. "
        "Do not put passwords, payment card numbers, or other secrets in the form. We do not ask for them.</p>"
        "<p>A finished trip page is stored so the link keeps working. We do not sell the form text.</p></section>"
        '<section id="analytics"><h2>Analytics</h2>'
        "<p>If the site is configured with a GA4 measurement ID, pages load Google's gtag.js and send page views. "
        "Events recorded when that tag is present: <code>generate_trip</code> when the form is submitted "
        "(with whether an origin was provided and the flight priority), "
        "<code>trip_ready</code> when a finished trip page loads, and <code>save_trip</code>, <code>share_trip</code>, "
        "and <code>send_trip</code> when you save, share, or send a trip. If the ID is not set, the Google tag is not added "
        "and those events are not sent.</p></section>"
        '<section id="maps"><h2>Photos, maps, and place lookups</h2>'
        "<p>Trip photos are loaded from Unsplash and credited to the photographer on each image. "
        "Your browser loads them from images.unsplash.com. When Unsplash has no good match, a page can use a photo "
        "from Wikipedia or Wikimedia Commons instead, credited with a link to its source.</p>"
        "<p>Trip maps are drawn with MapLibre, using map tiles from OpenFreeMap built on OpenStreetMap data. "
        "When a map is on screen, your browser loads those tiles from OpenFreeMap. "
        "To put stops on the map, our server looks up place names, never anything about you, with OpenStreetMap's "
        "Nominatim service, and keeps the answers in a cache. The page fonts are loaded from Google Fonts.</p></section>"
        '<section id="links"><h2>Links that leave this site</h2>'
        "<p>Hotel and map links go to Google Maps, a hotel's own site, or another booking page. "
        "Those sites have their own policies. Photo credits link to the photographer on Unsplash, or to the "
        "photo's source page on Wikipedia. Share images we keep on this site are credited, with the source page, at "
        '<a href="/photo-credits.txt">photo-credits.txt</a>.</p></section>'
    )
    aside = (
        '<div class="aside-card"><div class="lock" aria-hidden="true">🔒</div>'
        "<strong>Nothing to sign up for</strong>"
        "Your saved list stays on this device. Only an anonymous, hashed count is kept on our side.</div>"
    )
    toc = [
        ("accounts", "No accounts"),
        ("saved", "Saved and shared trips"),
        ("form", "What the form is used for"),
        ("analytics", "Analytics"),
        ("maps", "Photos, maps, and place lookups"),
        ("links", "Links that leave this site"),
    ]
    return _text_page(
        title + " | TripAssembler", description, url, "Privacy", "The short version", "Privacy",
        "No accounts, no sign-in, no profile. A trip you save is kept in this browser only.",
        toc, article, aside, dates=page_dates.for_page_pair("privacy"))


# ---- Saved trips -----------------------------------------------------------

SAVED_SCRIPT = """<script>
(function () {
  var KEY = "ta_saved";
  var SLUG = /^[A-Za-z0-9][A-Za-z0-9_-]{0,180}$/;
  var grid = document.getElementById("savedGrid");
  var empty = document.getElementById("savedEmpty");
  var status = document.getElementById("savedStatus");
  function read() {
    try {
      var parsed = JSON.parse(localStorage.getItem(KEY) || "[]");
      if (!Array.isArray(parsed)) return [];
      return parsed.filter(function (s) { return typeof s === "string" && SLUG.test(s); });
    } catch (e) { return []; }
  }
  function write(list) {
    try { localStorage.setItem(KEY, JSON.stringify(list)); } catch (e) {}
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c];
    });
  }
  function credit(p) {
    if (!p) return "";
    return '<div class="credit-pill">Photo by <a href="' + esc(p.photographer_url) + '" target="_blank" rel="noopener">' +
      esc(p.name) + '</a> on <a href="' + esc(p.unsplash_url) + '" target="_blank" rel="noopener">Unsplash</a></div>';
  }
  function card(t) {
    var img = t.photo ? '<img src="' + esc(t.photo.src) + '" alt="' + esc(t.title) + '" width="800" height="600" loading="lazy" decoding="async">' + credit(t.photo) : "";
    var tags = "";
    if (t.nights) tags += '<span class="pill">🌙 ' + esc(t.nights) + "</span>";
    (t.tags || []).slice(0, 2).forEach(function (x) { tags += '<span class="pill">' + esc(x) + "</span>"; });
    return '<article class="trip-card" data-saved="' + esc(t.saved) + '">' +
      '<div class="trip-card-media">' + img +
      (t.place ? '<span class="trip-card-place">' + esc(t.place) + "</span>" : "") +
      '<div class="trip-card-tools">' +
      '<button type="button" data-remove="' + esc(t.saved) + '" aria-label="Remove from saved" title="Remove from saved">♥</button>' +
      '<button type="button" data-share="' + esc(t.href) + '" data-title="' + esc(t.title) + '" aria-label="Share" title="Share">' +
      '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 12v7a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7M16 6l-4-4-4 4M12 2v14"/></svg></button>' +
      "</div></div>" +
      '<div class="trip-card-body"><h3><a class="stretch" href="' + esc(t.href) + '">' + esc(t.title) + "</a></h3>" +
      (tags ? '<div class="trip-card-tags">' + tags + "</div>" : "") + "</div></article>";
  }
  function showEmpty(on) {
    empty.hidden = !on;
    if (on) { grid.innerHTML = ""; status.textContent = ""; }
  }
  function render() {
    var list = read();
    if (!list.length) { showEmpty(true); return; }
    showEmpty(false);
    status.textContent = "Loading your saved trips…";
    var newest = list.slice().reverse().slice(0, 60);
    fetch("/api/trips/cards?slugs=" + encodeURIComponent(newest.join(",")), {headers: {Accept: "application/json"}})
      .then(function (res) { if (!res.ok) throw new Error("status"); return res.json(); })
      .then(function (data) {
        var trips = (data && data.trips) || [];
        if (!trips.length) { showEmpty(true); return; }
        grid.innerHTML = trips.map(card).join("");
        status.textContent = trips.length === 1 ? "1 saved trip" : trips.length + " saved trips";
      })
      .catch(function () { status.textContent = "Saved trips could not load. Try again in a moment."; });
  }
  grid.addEventListener("click", function (event) {
    var remove = event.target.closest("[data-remove]");
    if (remove) {
      var slug = remove.getAttribute("data-remove");
      write(read().filter(function (s) { return s !== slug; }));
      var cardEl = remove.closest(".trip-card");
      if (cardEl) cardEl.parentNode.removeChild(cardEl);
      var left = grid.querySelectorAll(".trip-card").length;
      if (!left) showEmpty(true);
      else status.textContent = left === 1 ? "1 saved trip" : left + " saved trips";
      return;
    }
    var share = event.target.closest("[data-share]");
    if (share) {
      var url = new URL(share.getAttribute("data-share"), location.href).toString();
      if (navigator.share) {
        navigator.share({title: share.getAttribute("data-title") || "TripAssembler", url: url}).catch(function () {});
      } else if (navigator.clipboard) {
        navigator.clipboard.writeText(url).then(function () { share.setAttribute("title", "Link copied"); status.textContent = "Link copied"; });
      }
    }
  });
  render();
})();
</script>"""


def render_saved():
    title = "Saved trips | TripAssembler"
    description = "Trips you saved on TripAssembler, kept in this browser only. No account, no sign-in."
    url = BASE_URL + "/saved"
    crumbs = [("Home", "/"), ("Saved", "")]
    empty_photo = city_guides.photo(city_guides.SITE_PHOTOS["saved_empty"])
    empty_media = ""
    if empty_photo:
        empty_media = (
            '<div class="saved-empty-media">'
            + photo_img_html(empty_photo, 900, 600, "A map, a notebook, and a camera")
            + photo_credit_html(empty_photo, "credit-pill")
            + "</div>"
        )
    body = (
        '<section class="saved-head"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + '<div class="saved-head-grid"><div><h1>Saved trips</h1>'
        '<p class="lede">A trip you save is kept in this browser only. No account, no sign-in.</p></div>'
        '<div class="saved-actions"><span class="pill" style="background:#fff;box-shadow:var(--ta-card)">🔒 On this device</span>'
        f'<a class="btn-pill btn-ink" href="{PLAN_HREF}" style="color:#fff" aria-label="Plan a new trip">Plan trip</a></div>'
        "</div></div></section>"
        '<main class="saved-main"><div class="wrap">'
        '<p class="saved-status" id="savedStatus" aria-live="polite"></p>'
        '<div class="trip-cards" id="savedGrid"></div>'
        '<section class="saved-empty" id="savedEmpty" hidden aria-labelledby="saved-empty-title">'
        '<div class="saved-empty-copy"><div class="heart" aria-hidden="true">♡</div>'
        '<h2 id="saved-empty-title">Nothing saved yet</h2>'
        "<p>Tap <strong>♡ Save</strong> on any trip page and it shows up here, in this browser.</p>"
        '<div class="nf-actions"><a class="btn-pill btn-accent" href="/destinations" style="color:#fff">Browse destinations</a>'
        f'<a class="btn-pill btn-ghost-light" href="{PLAN_HREF}" aria-label="Assemble a trip">Plan trip</a></div></div>'
        + empty_media
        + "</section>"
        '<noscript><p class="saved-note">Saved trips are read from this browser with JavaScript. '
        'Turn it on to see them, or <a href="/destinations">browse destinations</a>.</p></noscript>'
        '<p class="saved-note">Saved trips live in this browser’s local storage. Clearing site data, or a '
        'different browser or device, starts an empty list. <a href="/privacy#saved">How saving works</a>.</p>'
        "</div></main>"
    )
    head = (
        f'<meta name="description" content="{esc(description)}">\n'
        f'<link rel="canonical" href="{esc(url)}">\n'
        + breadcrumb_script(crumbs)
        + "\n"
    )
    return site_shell(title, body, head, SAVED_SCRIPT, active="saved", robots="noindex, follow")


def saved_card_data(saved, slug):
    """Card fields for one saved slug, or None when the trip is not published."""
    data = load_curated(slug) or {}
    item = _catalog_item(slug) or {}
    title = data.get("title") or item.get("title") or slug.replace("-", " ").title()
    location = data.get("location") or item.get("location") or ""
    token = trip_seo.destination_token(slug, location)
    trip = dict(data) if data else {"slug": slug, "title": title, "location": location, "nights": item.get("nights")}
    trip["slug"] = slug
    if item.get("hook") and not trip.get("hook"):
        trip["hook"] = item.get("hook")
    nights, rest = trip_nights(trip)
    photo = city_guides.trip_photo(slug, token)
    photo_data = None
    if photo:
        trip_photos.track_display(photo)
        photo_data = {
            "src": city_guides.photo_src(photo, 800, 600),
            "name": photo.get("name"),
            "photographer_url": city_guides.photographer_url(photo),
            "unsplash_url": city_guides.unsplash_url(),
        }
    return {
        "saved": saved,
        "slug": slug,
        "href": f"/pages/{slug}.html",
        "title": title,
        "place": trip_place(trip, token),
        "nights": nights,
        "tags": rest[:2],
        "photo": photo_data,
    }


def _catalog_item(slug):
    for item in trip_catalog():
        if item.get("slug") == slug:
            return item
    return None



@app.get("/destinations")
async def destinations_index():
    return HTMLResponse(render_destinations_index())


@app.get("/destinations/{token}")
async def destination_hub(token: str):
    if not re.fullmatch(r"[a-z0-9-]{2,40}", token or ""):
        return HTMLResponse(render_not_found(), status_code=404)
    page = render_destination_hub(token)
    if page is None:
        return HTMLResponse(render_not_found(), status_code=404)
    return HTMLResponse(page)



def render_contact():
    """A contact page in the same text-page shell as About.

    Name and email only appear when SITE_OWNER_NAME / CONTACT_EMAIL are set.
    """
    title = "Contact TripAssembler"
    description = (
        "How to reach TripAssembler, and a short note on what this site is for."
    )
    url = BASE_URL + "/contact"
    who = who_behind_html()
    if who:
        reach = (
            who
            + "<p>If you spotted a stale hotel or a trip that no longer fits the place, "
            "that is useful to hear.</p>"
        )
        toc_reach = ("who", "Who's behind TripAssembler")
    else:
        reach = (
            '<section id="reach"><h2>How to reach us</h2>'
            "<p>There is no public inbox on this page yet. "
            'See the <a href="/about">About</a> page for how the site works, '
            "and check back here when a contact address is published.</p>"
            "</section>"
        )
        toc_reach = ("reach", "How to reach us")
    article = (
        reach
        + '<section id="about-site"><h2>What this site is</h2>'
        "<p>TripAssembler turns a few real constraints into a day-by-day trip: "
        "how to get there, neighborhoods, a few places to stay, and a plan for the days. "
        "Treat a page as a starting point and check current prices before you book.</p>"
        f'<p><a class="btn-pill btn-accent" href="{PLAN_HREF}" style="text-decoration:none;color:#fff" aria-label="Assemble a trip">Plan trip →</a></p>'
        "</section>"
    )
    aside = (
        '<div class="aside-card">'
        "<b>About</b><p>How curated trips are written, and how to build your own.</p>"
        '<a href="/about">Read about the site →</a></div>'
        '<div class="aside-card is-dark"><small>Privacy</small>'
        'How we handle the form, saved trips, and analytics. '
        '<a href="/privacy" style="color:#fff">Privacy →</a></div>'
    )
    toc = [toc_reach, ("about-site", "What this site is")]
    lede = (
        "A short way to get in touch, when we have an address to publish, "
        "and a reminder of what TripAssembler is for."
    )
    return _text_page(
        title + " | TripAssembler", description, url, "Contact", "Contact",
        "Contact TripAssembler",
        lede, toc, article, aside, active="", dates=page_dates.for_page_pair("contact"))


@app.get("/about")
async def about_page():
    return HTMLResponse(render_about())


@app.get("/contact")
async def contact_page():
    return HTMLResponse(render_contact())


@app.get("/privacy")
async def privacy_page():
    return HTMLResponse(render_privacy())


@app.get("/saved")
async def saved_page():
    return HTMLResponse(render_saved(), headers={"Cache-Control": "public, max-age=300"})


@app.get("/api/trips/cards")
async def trip_cards(slugs: str = ""):
    """Card data for the Saved page. Unknown slugs are left out."""
    seen = set()
    targets = set()
    trips = []
    for raw in str(slugs or "").split(",")[:60]:
        name = raw.strip()
        if not name or name in seen or not _SLUG_RE.fullmatch(name):
            continue
        seen.add(name)
        target = resolve_page_slug(name.lower())
        if not target or target in targets:
            continue
        targets.add(target)
        card = saved_card_data(name, target)
        if card:
            trips.append(card)
    return JSONResponse({"trips": trips}, headers={"Cache-Control": "no-store"})


@app.get("/photo-credits.txt")
async def photo_credits():
    path = os.path.join(STATIC_DIR, "photo-credits.txt")
    if not os.path.isfile(path):
        return HTMLResponse(render_not_found(), status_code=404)
    return FileResponse(path, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=86400"})


_STATIC_CACHE = {"Cache-Control": "public, max-age=86400"}
_ICON_FILES = {
    "favicon.ico": "image/x-icon",
    "apple-touch-icon.png": "image/png",
    "logo-512.png": "image/png",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "site.webmanifest": "application/manifest+json",
}


def _static_asset(name, media_type=None):
    allowed = _ICON_FILES.get(name)
    if not allowed:
        return HTMLResponse(render_not_found(), status_code=404)
    path = os.path.join(STATIC_DIR, name)
    if not os.path.isfile(path) or not _inside(path, STATIC_DIR):
        return HTMLResponse(render_not_found(), status_code=404)
    return FileResponse(path, media_type=media_type or allowed, headers=_STATIC_CACHE)


@app.get("/favicon.ico")
async def favicon():
    return _static_asset("favicon.ico")


@app.get("/apple-touch-icon.png")
async def apple_touch_icon():
    return _static_asset("apple-touch-icon.png")


# The share card is a 1200x630 photo. As a JPEG it is ~147 KB instead of ~981 KB
# as a PNG. The /og-share.png URL stays the same because every og:image and
# twitter:image tag, and links shared elsewhere, point at it; the Content-Type
# (image/jpeg) tells clients the real format.
OG_SHARE_FILE = "og-share.jpg"


@app.get("/og-share.png")
@app.get("/og-share.jpg")
async def og_share_image():
    path = os.path.join(STATIC_DIR, OG_SHARE_FILE)
    if not os.path.isfile(path) or not _inside(path, STATIC_DIR):
        return HTMLResponse(render_not_found(), status_code=404)
    return FileResponse(path, media_type="image/jpeg", headers=_STATIC_CACHE)


@app.get("/logo-512.png")
async def logo_512_png():
    return _static_asset("logo-512.png")


@app.get("/site.webmanifest")
async def site_webmanifest():
    return _static_asset("site.webmanifest")


@app.get("/static/{name}")
async def static_icon(name: str):
    if name not in {"icon-192.png", "icon-512.png"}:
        return HTMLResponse(render_not_found(), status_code=404)
    return _static_asset(name)


@app.get("/photos/{name}")
async def hosted_photo(name: str):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,180}\.jpg", name or ""):
        return HTMLResponse(render_not_found(), status_code=404)
    directory = os.path.join(STATIC_DIR, "photos")
    path = os.path.join(directory, name)
    if not os.path.isfile(path) or not _inside(path, directory):
        # A renamed trip keeps its old share image URL working (pins, caches).
        stem = name[:-4].lower()
        target = follow_redirect(stem)
        if target != stem and hosted_og_url(target):
            return RedirectResponse(f"/photos/{target}.jpg", status_code=301)
        return HTMLResponse(render_not_found(), status_code=404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})


def programmatic_sitemap_urls():
    """Verified programmatic pages by kind, plus their index and indexable hub pages.

    Unverified pages and thin hubs never appear. Indexable place pages and the /places hub too.
    Returns {"best-places": [...], "between": [...], "where-to-stay": [...], "hubs": [...], "places": [...]}.
    """
    out = {"best-places": [], "between": [], "where-to-stay": [], "hubs": [], "places": []}
    places = programmatic.places()
    if places:
        dates = [page_dates.for_programmatic("places", p["slug"]) for p in places]
        out["hubs"].append({"loc": f"{BASE_URL}{programmatic.PLACES_PATH}", "lastmod": page_dates.max_iso(dates)})
        for place, lastmod in zip(places, dates):
            out["places"].append({"loc": f"{BASE_URL}{place['path']}", "lastmod": lastmod})
    for kind, (index_path, _label) in PG_INDEX.items():
        pages = programmatic.pages(kind)
        if not pages:
            continue
        dates = {page["path"]: page_dates.for_programmatic(kind, page["slug"]) for page in pages}
        out["hubs"].append({"loc": f"{BASE_URL}{index_path}", "lastmod": page_dates.max_iso(list(dates.values()))})
        for page in pages:
            out[kind].append({"loc": f"{BASE_URL}{page['path']}", "lastmod": dates[page["path"]]})
        for hub in programmatic.hubs(kind):
            if hub.get("merged") is not None:
                continue  # the list page itself is the hub; it is already listed
            lastmod = page_dates.max_iso([page_dates.for_programmatic(kind, p["slug"]) for p in hub["children"]])
            for path in programmatic.hub_paths(hub):
                out["hubs"].append({"loc": f"{BASE_URL}{path}", "lastmod": lastmod})
    return out


SITEMAP_PARTS = ("landing", "trips", "hubs", "best-places", "between", "where-to-stay", "places")


def sitemap_groups():
    """Every sitemap URL, grouped by type: {"landing": [...], "trips": [...], ...}."""
    generated_lastmod = {}
    generated_order = []
    # Public trips only. Private ones are noindex and stay out of the sitemap.
    for item in generated_entries():
        slug = item.get("slug")
        if not slug or slug in generated_lastmod:
            continue
        generated_lastmod[slug] = item.get("created_at")
        generated_order.append(slug)

    dates_by_slug = {}
    created_lookup = dict(generated_lastmod)
    urls = []
    seen = set()
    # Curated pages, then legacy HTML. Redirect sources list their final URL once.
    for slug in list(curated_slugs()) + list(legacy_slugs()):
        slug = public_sitemap_slug(slug)
        if not slug or slug in seen:
            continue
        seen.add(slug)
        published, modified = trip_date_pair(slug)
        dates_by_slug[slug] = (published, modified)
        urls.append({
            "loc": f"{BASE_URL}/pages/{slug}.html",
            "lastmod": modified,
        })
    for slug in generated_order:
        if slug in seen or slug in redirects() or not disk_page(slug):
            continue
        seen.add(slug)
        published, modified = trip_date_pair(slug, created_at=generated_lastmod.get(slug))
        dates_by_slug[slug] = (published, modified)
        urls.append({
            "loc": f"{BASE_URL}/pages/{slug}.html",
            "lastmod": modified,
        })
    groups = destination_groups()
    hub_urls = []
    for token in trip_seo.hub_tokens(groups):
        trips = (groups.get(token) or {}).get("trips") or []
        slugs = [item.get("slug") for item in trips if item.get("slug")]
        hub_urls.append({
            "loc": f"{BASE_URL}/destinations/{token}",
            "lastmod": page_dates.latest_among(slugs, dates_by_slug, created_lookup),
        })
    all_slugs = list(dates_by_slug)
    site_lastmod = page_dates.latest_among(all_slugs, dates_by_slug, created_lookup)
    programmatic_urls = programmatic_sitemap_urls()
    return {
        "landing": [
            {"loc": f"{BASE_URL}/", "lastmod": site_lastmod},
            {"loc": f"{BASE_URL}/destinations", "lastmod": site_lastmod},
            {"loc": f"{BASE_URL}/flights", "lastmod": site_lastmod},
            {"loc": f"{BASE_URL}/about", "lastmod": page_dates.for_page("about")},
            {"loc": f"{BASE_URL}/contact", "lastmod": page_dates.for_page("contact")},
            {"loc": f"{BASE_URL}/privacy", "lastmod": page_dates.for_page("privacy")},
            {"loc": f"{BASE_URL}/ai-trip-planner", "lastmod": page_dates.for_page("ai-trip-planner")},
            {"loc": f"{BASE_URL}/itinerary-planner", "lastmod": page_dates.for_page("itinerary-planner")},
        ],
        "trips": urls,
        "hubs": hub_urls + programmatic_urls["hubs"],
        "best-places": programmatic_urls["best-places"],
        "between": programmatic_urls["between"],
        "where-to-stay": programmatic_urls["where-to-stay"],
        "places": programmatic_urls["places"],
    }


def _urlset(urls):
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for item in urls:
        loc = html.escape(item["loc"], quote=True)
        lastmod = item.get("lastmod")
        if lastmod:
            parts.append(f"  <url><loc>{loc}</loc><lastmod>{html.escape(str(lastmod))}</lastmod></url>")
        else:
            parts.append(f"  <url><loc>{loc}</loc></url>")
    parts.append("</urlset>")
    return Response(content="\n".join(parts) + "\n", media_type="application/xml")


@app.get("/flights", response_class=HTMLResponse)
async def flights_page(
    search: str = "",
    kind: str = "round",
    origin: str = Query("", alias="from"),
    to: str = "",
    depart: str = "",
    return_date: str = Query("", alias="return"),
    adults: str = "1",
    children: str = "0",
    infants: str = "0",
    cabin: str = "economy",
    flex: str = "exact",
    stops: str = "any",
    trip: str = "",
):
    raw = {
        "search": search, "kind": kind, "origin": origin, "to": to, "depart": depart,
        "return": return_date, "adults": adults, "children": children, "infants": infants,
        "cabin": cabin, "flex": flex, "stops": stops, "trip": trip,
    }
    body, _state, _errors = flights.page_body(raw)
    queried = any(str(value or "").strip() for value in (
        search, origin, to, depart, return_date, trip,
    ))
    description = (
        "Find the airports that serve a destination, how long the ride into town takes, "
        "and typical routes. Compare live fares on Google Flights."
    )
    url = html.escape(BASE_URL + "/flights", quote=True)
    flights_published, flights_modified = page_dates.for_page_pair("flights")
    head = (
        f'<link rel="canonical" href="{url}">\n'
        f'<meta name="description" content="{esc(description)}">\n'
        '<meta property="og:title" content="Search flights | TripAssembler">\n'
        f'<meta property="og:description" content="{esc(description)}">\n'
        f'<meta property="og:url" content="{url}">\n'
        '<meta property="og:type" content="website">\n'
        + page_dates_ld(BASE_URL + "/flights", "Search flights", flights_published, flights_modified)
    )
    return HTMLResponse(site_shell(
        "Search flights | TripAssembler",
        body,
        head_extra=head,
        script=flights.FORM_SCRIPT,
        active="flights",
        body_class="fs-page",
        robots="noindex" if queried else "",
    ))


@app.get("/sitemap.xml")
async def sitemap():
    """Sitemap index: one child sitemap per page type."""
    groups = sitemap_groups()
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for name in SITEMAP_PARTS:
        urls = groups.get(name) or []
        if not urls:
            continue
        lastmod = page_dates.max_iso([u.get("lastmod") for u in urls if u.get("lastmod")])
        loc = html.escape(f"{BASE_URL}/sitemaps/{name}.xml", quote=True)
        if lastmod:
            parts.append(f"  <sitemap><loc>{loc}</loc><lastmod>{html.escape(str(lastmod))}</lastmod></sitemap>")
        else:
            parts.append(f"  <sitemap><loc>{loc}</loc></sitemap>")
    parts.append("</sitemapindex>")
    return Response(content="\n".join(parts) + "\n", media_type="application/xml")


@app.get("/sitemaps/{name}.xml")
async def sitemap_part(name: str):
    if name not in SITEMAP_PARTS:
        return HTMLResponse(render_not_found(), status_code=404)
    return _urlset(sitemap_groups().get(name) or [])


@app.get("/robots.txt")
async def robots():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /assembling/\n"
        "Disallow: /api/\n"
        f"Sitemap: {BASE_URL}/sitemap.xml\n"
    )
    return Response(content=body, media_type="text/plain")


@app.get(indexnow.KEY_PATH)
async def indexnow_key():
    return Response(content=indexnow.key_body(), media_type="text/plain")


@app.get("/styles.css")
async def styles_css(v: str = ""):
    if not os.path.isfile(STYLES_PATH):
        return HTMLResponse(render_simple("Page not found", "That file is not here."), status_code=404)
    if v:
        cache = "public, max-age=31536000, immutable"
    else:
        cache = "public, max-age=86400"
    return FileResponse(STYLES_PATH, media_type="text/css", headers={"Cache-Control": cache})


@app.get("/site.css")
async def site_css(v: str = ""):
    if not os.path.isfile(SITE_CSS_PATH):
        return HTMLResponse(render_simple("Page not found", "That file is not here."), status_code=404)
    if v:
        cache = "public, max-age=31536000, immutable"
    else:
        cache = "public, max-age=86400"
    return FileResponse(SITE_CSS_PATH, media_type="text/css", headers={"Cache-Control": cache})


@app.get("/fonts/{filename}")
async def font_file(filename: str):
    if filename not in page_perf.FONT_FILES:
        return HTMLResponse(render_simple("Page not found", "That file is not here."), status_code=404)
    path = page_perf.font_path(filename)
    if not os.path.isfile(path):
        return HTMLResponse(render_simple("Page not found", "That file is not here."), status_code=404)
    return FileResponse(
        path,
        media_type="font/woff2",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.get("/trip.css")
async def trip_css(v: str = ""):
    if not os.path.isfile(TRIP_CSS_PATH):
        return HTMLResponse(render_simple("Page not found", "That file is not here."), status_code=404)
    if v:
        cache = "public, max-age=31536000, immutable"
    else:
        cache = "public, max-age=86400"
    return FileResponse(TRIP_CSS_PATH, media_type="text/css", headers={"Cache-Control": cache})


MAPLIBRE_DIR = os.path.join(STATIC_DIR, "vendor", "maplibre-gl-4.7.1")
MAPLIBRE_TYPES = {
    "maplibre-gl.js": "application/javascript; charset=utf-8",
    "maplibre-gl.css": "text/css; charset=utf-8",
}


@app.get("/vendor/maplibre-gl/{filename}")
async def maplibre_asset(filename: str):
    media = MAPLIBRE_TYPES.get(filename or "")
    if not media:
        return HTMLResponse(render_simple("Page not found", "That file is not here."), status_code=404)
    path = os.path.join(MAPLIBRE_DIR, filename)
    if not os.path.isfile(path) or not _inside(path, MAPLIBRE_DIR):
        return HTMLResponse(render_simple("Page not found", "That file is not here."), status_code=404)
    return FileResponse(
        path,
        media_type=media,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


# City -> (country, region) for legacy slugs, whose titles name a place but not a country.
PLACE_META = {
    "amsterdam": ("Netherlands", "Europe"),
    "athens": ("Greece", "Europe"),
    "bali": ("Indonesia", "Asia"),
    "banff": ("Canada", "North America"),
    "bangkok": ("Thailand", "Asia"),
    "barcelona": ("Spain", "Europe"),
    "budapest": ("Hungary", "Europe"),
    "cancun": ("Mexico", "North America"),
    "cape town": ("South Africa", "Africa"),
    "dubai": ("United Arab Emirates", "Middle East"),
    "dubrovnik": ("Croatia", "Europe"),
    "iceland": ("Iceland", "Europe"),
    "reykjavik": ("Iceland", "Europe"),
    "kyoto": ("Japan", "Asia"),
    "lisbon": ("Portugal", "Europe"),
    "london": ("United Kingdom", "Europe"),
    "los angeles": ("United States", "North America"),
    "maldives": ("Maldives", "Asia"),
    "marrakech": ("Morocco", "Africa"),
    "maui": ("United States", "North America"),
    "miami": ("United States", "North America"),
    "mykonos": ("Greece", "Europe"),
    "new york": ("United States", "North America"),
    "oahu": ("United States", "North America"),
    "osaka": ("Japan", "Asia"),
    "paris": ("France", "Europe"),
    "phuket": ("Thailand", "Asia"),
    "prague": ("Czechia", "Europe"),
    "rome": ("Italy", "Europe"),
    "santorini": ("Greece", "Europe"),
    "singapore": ("Singapore", "Asia"),
    "split": ("Croatia", "Europe"),
    "sydney": ("Australia", "Oceania"),
    "tokyo": ("Japan", "Asia"),
    "tulum": ("Mexico", "North America"),
    "vienna": ("Austria", "Europe"),
}
_PLACE_KEYS = tuple(sorted(PLACE_META, key=len, reverse=True))
_THEMES = (
    ("pet-friendly", ("pet-friendly", "pet friendly", "pets")),
    ("family", ("family", "kids")),
    ("budget", ("budget", "under-200", "under $200", "under 200")),
    ("beach", ("beach",)),
    ("luxury", ("luxury", "ocean view", "ocean-view")),
    ("pool", ("pool",)),
    ("walkable", ("walkable", "city center", "city-center")),
    ("romantic", ("romantic", "quiet")),
    ("nature", ("mountain", "nature")),
    ("kitchen", ("kitchen",)),
)
_GENERIC_DAY = re.compile(
    r"^(theme|explore|exploring|free day|arrival|departure|travel day|rest day|rest|day\s+\d+)$",
    re.I,
)
_PAGE_ICON_RE = re.compile(r"\s*<div class=\"page-icon\">.*?</div>", re.S | re.I)
_TITLE_BLOCK_RE = re.compile(
    r"<h2\b[^>]*>.*?</h2>(\s*<p\b[^>]*>.*?</p>)?",
    re.S | re.I,
)
_OLD_RELATED_RE = re.compile(
    r"\s*(?:<div class=\"card\">\s*)?<h2>\s*More trip assemblies\s*</h2>\s*<ul>.*?</ul>\s*(?:</div>)?",
    re.I | re.S,
)
# ---- SEO landing pages: /ai-trip-planner and /itinerary-planner ----------



def _planner_trip_links(slugs):
    items = []
    for slug in slugs:
        if not live_page(slug):
            continue
        data = load_curated(slug) or {}
        title = data.get("title") or slug.replace("-", " ").title()
        items.append(f'<li><a href="/pages/{esc(slug)}.html">{esc(title)}</a></li>')
    return f'<ul class="planner-links">{"".join(items)}</ul>' if items else ""


def _planner_hub_links(tokens):
    groups = destination_groups()
    items = []
    for token in tokens:
        bucket = groups.get(token) or {}
        if not bucket.get("hub"):
            continue
        display = bucket.get("display") or token
        items.append(f'<li><a href="/destinations/{esc(token)}">{esc(display)} itineraries</a></li>')
    return f'<ul class="planner-links planner-hubs">{"".join(items)}</ul>' if items else ""


def _planner_steps_html(steps):
    cards = []
    for index, (name, text) in enumerate(steps, start=1):
        cards.append(
            f'<li class="mini-card"><div class="step">{index}</div>'
            f"<strong>{esc(name)}</strong><span>{esc(text)}</span></li>"
        )
    return f'<ol class="mini-cards planner-steps">{"".join(cards)}</ol>'


def _planner_faqs_html(faqs):
    return "".join(
        f"<h3>{esc(item['question'])}</h3><p>{esc(item['answer'])}</p>" for item in faqs
    )


def _planner_json_ld(url, how_name, how_description, steps, faqs):
    how_to = {
        "@context": "https://schema.org",
        "@type": "HowTo",
        "name": how_name,
        "description": how_description,
        "step": [
            {
                "@type": "HowToStep",
                "position": index,
                "name": name,
                "text": text,
                "url": f"{url}#how-it-works",
            }
            for index, (name, text) in enumerate(steps, start=1)
        ],
    }
    faq_page = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["question"],
                "acceptedAnswer": {"@type": "Answer", "text": item["answer"]},
            }
            for item in faqs
        ],
    }
    return _json_ld_script(how_to) + _json_ld_script(faq_page)


def _planner_page(path, title_tag, description, crumb, eyebrow, heading, lede, cta_label,
                  how_heading, how_intro, steps, faqs, hubs, trips, examples_intro, aside):
    url = BASE_URL + path
    published, modified = page_dates.for_page_pair(path.strip("/"))
    crumbs = [("Home", "/"), (crumb, "")]
    plan_aria = {
        "/ai-trip-planner": "Plan my trip with AI",
        "/itinerary-planner": "Build my itinerary",
    }.get(path, "")
    aria_attr = f' aria-label="{html.escape(plan_aria, quote=True)}"' if plan_aria else ""
    plan_button = (
        f'<a class="btn-pill btn-accent" href="{PLAN_HREF}" style="text-decoration:none;color:#fff"{aria_attr}>'
        f"{esc(cta_label)}</a>"
    )
    body = (
        '<section class="text-hero"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + f'<p class="eyebrow">{esc(eyebrow)}</p>'
        + f"<h1>{esc(heading)}</h1>"
        + f'<p class="lede">{esc(lede)}</p>'
        + f'<p class="planner-cta">{plan_button}</p>'
        + "</div></section>"
        + '<div class="text-layout">'
        + _toc_html([
            ("how-it-works", "How it works"),
            ("examples", "Example trips"),
            ("destinations", "Destinations"),
            ("faq", "FAQ"),
        ])
        + '<article class="text-article">'
        + '<section id="how-it-works">'
        + f"<h2>{esc(how_heading)}</h2>"
        + f"<p>{esc(how_intro)}</p>"
        + _planner_steps_html(steps)
        + "</section>"
        + '<section id="examples">'
        + "<h2>Example trips</h2>"
        + f"<p>{esc(examples_intro)}</p>"
        + _planner_trip_links(trips)
        + "</section>"
        + '<section id="destinations">'
        + "<h2>Plan by destination</h2>"
        + "<p>Open a city guide for published itineraries, when to go, and where to stay.</p>"
        + _planner_hub_links(hubs)
        + '<p><a href="/destinations">See every destination →</a></p>'
        + "</section>"
        + '<section id="faq">'
        + "<h2>Frequently asked questions</h2>"
        + _planner_faqs_html(faqs)
        + "</section>"
        + '<section id="start" class="planner-start">'
        + "<h2>Start your trip</h2>"
        + f"<p>{plan_button}</p>"
        + "</section>"
        + "</article>"
        + f'<aside><div class="aside-stack">{aside}</div></aside>'
        + "</div>"
    )
    head = (
        _share_head(title_tag, description, url)
        + _planner_json_ld(url, how_heading, how_intro, steps, faqs)
        + page_dates_ld(url, heading, published, modified)
        + breadcrumb_script(crumbs)
        + "\n"
    )
    return site_shell(title_tag, body, head, TOC_SCRIPT)


def render_ai_trip_planner():
    steps = [
        ("Tell us your constraints",
         "Where you want to go, how long, who is coming, "
         "how you want to stay, and what matters."),
        ("AI builds a fresh plan",
         "The AI trip planner turns those details into a custom trip: how to get there, "
         "the neighborhoods that fit, a few places to stay, and a plan for each day."),
        ("Make it yours",
         "Use the plan as a starting point, change what you like, and check current prices "
         "before you book."),
    ]
    faqs = [
        {"question": "What is an AI trip planner?",
         "answer": "An AI trip planner turns a few details about your trip into a complete plan. "
                   "TripAssembler uses AI to build a fresh, custom day-by-day trip from your "
                   "constraints: how to get there, the neighborhoods that fit, places to stay, "
                   "and what to do each day."},
        {"question": "What do I need to enter?",
         "answer": "A destination, how long, who is coming, "
                   "how you want to stay, and what matters, such as no car, a private pool, or a quiet "
                   "place at night. A budget level is optional."},
        {"question": "Is each trip plan custom?",
         "answer": "Yes. Every plan is built fresh for the constraints you enter, so it fits "
                   "your trip rather than a one-size-fits-all template."},
        {"question": "Does the AI trip planner pick places to stay?",
         "answer": "Yes. Each plan names a few places to stay in neighborhoods that fit your "
                   "must-have, and every hotel links to its official site so you can check "
                   "rates and availability directly."},
        {"question": "Do I need an account?",
         "answer": "No. There is no account to create. You can save a trip in your browser "
                   "if you want to come back to it."},
        {"question": "Can I look at example trips first?",
         "answer": "Yes. Browse the example trips and destination guides on this page, then "
                   "use the form to build your own."},
    ]
    aside = (
        '<div class="aside-card is-dark"><small>AI trip planner</small>'
        "A few real constraints in, a fresh custom trip out."
        f'<a href="{PLAN_HREF}" style="color:#fff" aria-label="Assemble a trip">Plan trip →</a></div>'
        '<div class="aside-card"><strong>Itinerary planner</strong>'
        "<p>See how a day-by-day trip itinerary comes together.</p>"
        '<a href="/itinerary-planner">Trip itinerary planner →</a></div>'
    )
    return _planner_page(
        "/ai-trip-planner",
        "AI Trip Planner: Fresh, Custom Trips | TripAssembler",
        "Use the AI trip planner to turn a few real constraints into a fresh, custom "
        "day-by-day trip, with how to get there, places to stay, and each day planned.",
        "AI trip planner",
        "AI trip planner",
        "AI Trip Planner for Fresh, Custom Trips",
        "Tell us where you want to go and what matters. "
        "Our AI trip planner builds a fresh, custom day-by-day trip around your answers.",
        "Plan trip →",
        "How the AI trip planner works",
        "Three short steps from a few constraints to a custom trip plan.",
        steps,
        faqs,
        ("paris", "lisbon", "rome", "tokyo", "bali", "new-york"),
        ("kyoto-luxury-garden-hotels", "paris-on-foot-marais-pantheon",
         "lisbon-chiado-apartments", "tokyo-nishi-shinjuku-apartments"),
        "Each example is a finished trip built from real constraints. Open one to see "
        "what an AI-built plan looks like.",
        aside,
    )


def render_itinerary_planner():
    steps = [
        ("Set up your trip",
         "Enter where you're going, how long, who's coming, a budget level, and what matters."),
        ("Get a day-by-day itinerary",
         "Your trip itinerary is laid out day by day, with how to get there, the "
         "neighborhoods that fit, and a few places to stay."),
        ("Follow it and adjust",
         "Use the itinerary as a starting point, reorder or swap days to suit you, and "
         "confirm times and prices before you book."),
    ]
    faqs = [
        {"question": "What is an itinerary planner?",
         "answer": "An itinerary planner organizes a trip into a clear plan. TripAssembler "
                   "builds a day-by-day itinerary from your constraints, with each day, "
                   "how to get there, and places to stay in one place."},
        {"question": "What is a trip itinerary planner?",
         "answer": "A trip itinerary planner builds the full plan for one trip. "
                   "TripAssembler lays out how to get there, the neighborhoods that fit, "
                   "a few places to stay, a plan for each day, and practical tips."},
        {"question": "Is the itinerary planned day by day?",
         "answer": "Yes. Each day gets its own plan, so you can see what to do and where "
                   "to go from arrival to departure."},
        {"question": "Can I plan the itinerary around one must-have?",
         "answer": "Yes. Add one must-have, such as walking everywhere, a private pool, or "
                   "a published pet policy, and the itinerary is built around it."},
        {"question": "Does the itinerary planner book flights or hotels?",
         "answer": "No. It gives you a plan to work from. Every hotel links to its official "
                   "site, so you can check rates and book directly."},
        {"question": "Where can I see example itineraries?",
         "answer": "Open one of the example trips or destination guides on this page to see "
                   "a finished day-by-day itinerary."},
    ]
    aside = (
        '<div class="aside-card is-dark"><small>Itinerary planner</small>'
        "Your trip, laid out day by day."
        f'<a href="{PLAN_HREF}" style="color:#fff" aria-label="Build my itinerary">Plan trip →</a></div>'
        '<div class="aside-card"><strong>AI trip planner</strong>'
        "<p>How AI builds a fresh, custom trip from your constraints.</p>"
        '<a href="/ai-trip-planner">AI trip planner →</a></div>'
    )
    return _planner_page(
        "/itinerary-planner",
        "Trip Itinerary Planner: Day-by-Day Plans | TripAssembler",
        "Plan a trip itinerary day by day. The itinerary planner lays out how to get "
        "there, where to stay, and what to do each day, built around your constraints.",
        "Itinerary planner",
        "Itinerary planner",
        "Trip Itinerary Planner for Day-by-Day Plans",
        "Build a trip itinerary day by day. Tell us your constraints, and the itinerary "
        "planner lays out each day, plus how to get there and where to stay.",
        "Plan trip →",
        "How the itinerary planner works",
        "Three short steps from your trip details to a day-by-day itinerary.",
        steps,
        faqs,
        ("london", "amsterdam", "barcelona", "marrakech", "santorini", "bangkok"),
        ("amsterdam-canal-belt-walkable", "santorini-caldera-view-hotels",
         "marrakech-luxury-riad-hotels", "rome-campo-de-fiori-walkable"),
        "See how a finished itinerary reads, day by day, before you build your own.",
        aside,
    )


@app.get("/ai-trip-planner", response_class=HTMLResponse)
async def ai_trip_planner_page():
    return HTMLResponse(render_ai_trip_planner())


@app.get("/itinerary-planner", response_class=HTMLResponse)
async def itinerary_planner_page():
    return HTMLResponse(render_itinerary_planner())


# ---- Programmatic pages: best places by trip style, stops between two places, where to stay ----
# Data is built on the box (OpenStreetMap Nominatim + OSRM) and committed under
# content/programmatic/. No geocoding or routing happens at request time.

PG_INDEX = {
    "best-places": ("/best-places", "Best places to visit"),
    "between": ("/between", "Road trip stops"),
    "where-to-stay": ("/where-to-stay", "Where to stay"),
}
_PG_COUNTRY_ALIASES = {"czech republic": "czechia", "türkiye": "turkey"}
_PG_ROBOTS = "noindex, follow"
PG_OSM_CREDIT = (
    'Map data © <a href="https://www.openstreetmap.org/copyright" rel="noopener">OpenStreetMap contributors</a>. '
)

PG_MAP_SCRIPT = r"""<script id="pg-map-script">
(function () {
  var el = document.getElementById("pg-map");
  var dataEl = document.getElementById("pg-map-data");
  if (!el || !dataEl) return;
  var data;
  try { data = JSON.parse(dataEl.textContent || ""); } catch (e) { return; }
  var points = (data && data.points) || [];
  if (!points.length) return;
  var started = false;
  function draw() {
    var map = new maplibregl.Map({
      container: el,
      style: "https://tiles.openfreemap.org/styles/positron",
      center: [points[0].lng, points[0].lat],
      zoom: 6,
      attributionControl: { compact: true },
      cooperativeGestures: true
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "bottom-right");
    map.on("load", function () {
      if (data.line && data.line.length > 1) {
        map.addSource("pg-route", { type: "geojson", data: { type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: data.line } } });
        map.addLayer({ id: "pg-route-halo", type: "line", source: "pg-route", layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": "#fff", "line-width": 7 } });
        map.addLayer({ id: "pg-route", type: "line", source: "pg-route", layout: { "line-cap": "round", "line-join": "round" }, paint: { "line-color": "#D2512B", "line-width": 4 } });
      }
    });
    var bounds = new maplibregl.LngLatBounds([points[0].lng, points[0].lat], [points[0].lng, points[0].lat]);
    points.forEach(function (p) {
      var pin = document.createElement("div");
      pin.className = "pg-pin" + (p.end ? " is-end" : "");
      pin.textContent = p.label;
      pin.setAttribute("title", p.name);
      new maplibregl.Marker({ element: pin, anchor: "center" })
        .setLngLat([p.lng, p.lat])
        .setPopup(new maplibregl.Popup({ offset: 16, closeButton: false }).setText(p.name))
        .addTo(map);
      bounds.extend([p.lng, p.lat]);
    });
    map.fitBounds(bounds, { padding: 48, duration: 0, maxZoom: 11 });
  }
  function load() {
    if (started) return;
    started = true;
    if (window.maplibregl) { draw(); return; }
    var link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = "/vendor/maplibre-gl/maplibre-gl.css";
    document.head.appendChild(link);
    var script = document.createElement("script");
    script.src = "/vendor/maplibre-gl/maplibre-gl.js";
    script.async = true;
    script.onload = draw;
    document.head.appendChild(script);
  }
  function arm() {
    if ("IntersectionObserver" in window) {
      var io = new IntersectionObserver(function (entries) {
        if (entries.some(function (e) { return e.isIntersecting; })) { io.disconnect(); load(); }
      }, { rootMargin: "240px" });
      io.observe(el);
    } else {
      load();
    }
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
</script>"""


def _pg_norm_country(name):
    low = str(name or "").strip().lower()
    return _PG_COUNTRY_ALIASES.get(low, low)


def pg_plan_href(page):
    plan = {key: value for key, value in (page.get("plan") or {}).items() if value}
    return "/?" + urlencode(plan) + "#plan"


def _pg_link_list(items, css="planner-links"):
    if not items:
        return ""
    lis = "".join(f'<li><a href="{esc(href)}">{esc(label)}</a></li>' for href, label in items)
    return f'<ul class="{css}">{lis}</ul>'


def _pg_points(page):
    points = []
    if page.get("kind") == "best-places":
        for place in page.get("places") or []:
            points.append({"label": str(place["rank"]), "name": place["name"], "lat": place["lat"], "lng": place["lon"]})
        line = []
    elif page.get("kind") == "where-to-stay":
        for area in page.get("areas") or []:
            points.append({"label": str(area["rank"]), "name": area["name"], "lat": area["lat"], "lng": area["lon"]})
        line = []
    else:
        start, end = page.get("start") or {}, page.get("end") or {}
        points.append({"label": "A", "name": start.get("name"), "lat": start.get("lat"), "lng": start.get("lon"), "end": True})
        for stop in page.get("stops") or []:
            points.append({"label": str(stop["order"]), "name": stop["name"], "lat": stop["lat"], "lng": stop["lon"]})
        points.append({"label": "B", "name": end.get("name"), "lat": end.get("lat"), "lng": end.get("lon"), "end": True})
        line = list(((page.get("route") or {}).get("geometry")) or [])
    lngs = [p["lng"] for p in points if isinstance(p.get("lng"), (int, float))]
    if lngs and max(lngs) - min(lngs) > 180:
        # Keep pins on one side of the antimeridian so the map frames them together.
        for p in points:
            if p["lng"] < 0:
                p["lng"] += 360
        line = [[lng + 360 if lng < 0 else lng, lat] for lng, lat in line]
    return {"points": points, "line": line}


def pg_map_html(page, label):
    payload = json.dumps(_pg_points(page), ensure_ascii=True).replace("<", "\\u003c")
    router = " Driving routes from OSRM." if page.get("kind") == "between" else ""
    return (
        f'<div class="pg-map" id="pg-map" role="region" aria-label="{esc(label)}"></div>'
        f'<p class="pg-credit">{PG_OSM_CREDIT}Places geocoded with Nominatim.{router}</p>'
        f'<script type="application/json" id="pg-map-data">{payload}</script>'
    )


def _pg_place_ld(item):
    return {
        "@type": "Place",
        "name": item["name"],
        "geo": {"@type": "GeoCoordinates", "latitude": item["lat"], "longitude": item["lon"]},
    }


def pg_json_ld(page, url):
    if page.get("kind") == "best-places":
        elements = [
            {"@type": "ListItem", "position": place["rank"], "url": f"{url}#place-{place['rank']}",
             "item": _pg_place_ld(place)}
            for place in page.get("places") or []
        ]
    elif page.get("kind") == "where-to-stay":
        elements = [
            {"@type": "ListItem", "position": area["rank"], "url": f"{url}#area-{area['rank']}",
             "item": _pg_place_ld(area)}
            for area in page.get("areas") or []
        ]
    else:
        elements = [
            {"@type": "ListItem", "position": stop["order"], "url": f"{url}#stop-{stop['order']}",
             "item": _pg_place_ld(stop)}
            for stop in page.get("stops") or []
        ]
    item_list = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": page.get("h1"),
        "itemListOrder": "https://schema.org/ItemListOrderAscending",
        "numberOfItems": len(elements),
        "itemListElement": elements,
    }
    faq_page = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": item["question"],
             "acceptedAnswer": {"@type": "Answer", "text": item["answer"]}}
            for item in page.get("faqs") or []
        ],
    }
    return _json_ld_script(item_list) + _json_ld_script(faq_page)


def _pg_place_name(page, item):
    """The item's name, as a plain link to its place page when that page is indexable."""
    href = programmatic.place_link(page, item)
    name = esc(item.get("name"))
    return f'<a href="{esc(href)}">{name}</a>' if href else name


def _pg_best_places_html(page):
    noun = page.get("criterion_noun") or "this trip"
    items = []
    for place in page.get("places") or []:
        area = ", ".join(bit for bit in (place.get("area"), page.get("country")) if bit and bit != place.get("name"))
        items.append(
            f'<li class="pg-item" id="place-{place["rank"]}"><span class="pg-num" aria-hidden="true">{place["rank"]}</span>'
            f'<div><h3>{_pg_place_name(page, place)}</h3>'
            + (f'<p class="pg-area">{esc(area)}</p>' if area else "")
            + f'<p><strong>Why it fits {esc(noun)}:</strong> {esc(place["why"])}</p></div></li>'
        )
    return f'<ol class="pg-list">{"".join(items)}</ol>'


def _pg_hotel_line(hotel):
    source = hotel.get("source") or {}
    where = hotel.get("trip_area") or ""
    return (
        f'<a href="{esc(hotel["url"])}" rel="noopener">{esc(hotel["name"])}</a>'
        + (f" ({esc(where)})" if where else "")
        + (f' · in our trip <a href="{esc(source["path"])}">{esc(source.get("title") or "")}</a>' if source.get("path") else "")
    )


def _pg_stay_html(page):
    noun = page.get("criterion_noun") or "this trip"
    by_area = {}
    for hotel in page.get("hotels") or []:
        if hotel.get("area"):
            by_area.setdefault(hotel["area"], []).append(hotel)
    items = []
    for area in page.get("areas") or []:
        where = ", ".join(bit for bit in (area.get("area"), page.get("country")) if bit and bit != area.get("name"))
        hotels = by_area.get(area["name"]) or []
        hotel_html = ""
        if hotels:
            label = "Example hotel" if len(hotels) == 1 else "Example hotels"
            hotel_html = (f'<p class="pg-hotels"><strong>{label}:</strong> '
                          + "; ".join(_pg_hotel_line(h) for h in hotels) + "</p>")
        items.append(
            f'<li class="pg-item" id="area-{area["rank"]}"><span class="pg-num" aria-hidden="true">{area["rank"]}</span>'
            f'<div><h3>{esc(area["name"])}</h3>'
            + (f'<p class="pg-area">{esc(where)}</p>' if where else "")
            + f'<p><strong>Why it fits {esc(noun)}:</strong> {esc(area["why"])}</p>'
            + hotel_html
            + "</div></li>"
        )
    return f'<ol class="pg-list">{"".join(items)}</ol>'


def _pg_stay_hotels_html(page):
    hotels = page.get("hotels") or []
    if not hotels:
        return ""
    rows = "".join(f"<li>{_pg_hotel_line(h)}</li>" for h in hotels)
    return (
        '<section id="hotels"><h2>Example hotels</h2>'
        f'<ul class="planner-links pg-hotel-list">{rows}</ul>'
        '<p class="pg-note">These hotels come from TripAssembler trip pages for this destination. '
        "Check current rates, rooms and policies on each hotel's own site before you book.</p></section>"
    )


def _pg_route_html(page):
    route = page.get("route") or {}
    legs = route.get("legs") or []
    start, end = page.get("start") or {}, page.get("end") or {}
    rows = [
        f'<li class="pg-item is-end"><span class="pg-num" aria-hidden="true">A</span>'
        f'<div><h3>Start: {_pg_place_name(page, start)}</h3></div></li>'
    ]
    stops = page.get("stops") or []
    for index, stop in enumerate(stops):
        if index < len(legs):
            leg = legs[index]
            rows.append(
                f'<li class="pg-leg">{esc(programmatic.distance_text(leg["distance_m"]))} · '
                f'about {esc(programmatic.duration_text(leg["duration_s"]))}</li>'
            )
        area = ", ".join(bit for bit in (stop.get("area"),) if bit and bit != stop.get("name"))
        rows.append(
            f'<li class="pg-item" id="stop-{stop["order"]}"><span class="pg-num" aria-hidden="true">{stop["order"]}</span>'
            f'<div><h3>{_pg_place_name(page, stop)}</h3>'
            + (f'<p class="pg-area">{esc(area)}</p>' if area else "")
            + f'<p>{esc(stop["why"])}</p></div></li>'
        )
    if len(legs) > len(stops):
        leg = legs[len(stops)]
        rows.append(
            f'<li class="pg-leg">{esc(programmatic.distance_text(leg["distance_m"]))} · '
            f'about {esc(programmatic.duration_text(leg["duration_s"]))}</li>'
        )
    rows.append(
        f'<li class="pg-item is-end"><span class="pg-num" aria-hidden="true">B</span>'
        f'<div><h3>End: {_pg_place_name(page, end)}</h3></div></li>'
    )
    return f'<ol class="pg-list pg-route">{"".join(rows)}</ol>'


def _pg_route_summary(page):
    route = page.get("route") or {}
    if not route.get("legs"):
        return ""
    return (
        '<div class="mini-cards pg-totals">'
        f'<div class="mini-card"><b>{esc(programmatic.distance_text(route["distance_m"]))}</b>'
        '<span>Total with every stop</span></div>'
        f'<div class="mini-card"><b>{esc(programmatic.duration_text(route["duration_s"]))}</b>'
        '<span>Total driving time</span></div>'
        f'<div class="mini-card"><b>{esc(programmatic.distance_text(route["direct_distance_m"]))}</b>'
        '<span>Direct route, no stops</span></div>'
        "</div>"
    )


def _plan_anchor(href, label, css="btn-pill btn-accent", style="text-decoration:none;color:#fff", aria=""):
    """Plan buttons point at /?when=&where= variants. nofollow keeps them out of the crawl."""
    rel = ' rel="nofollow"' if str(href or "").startswith("/?") else ""
    style_attr = f' style="{style}"' if style else ""
    aria_attr = f' aria-label="{html.escape(aria, quote=True)}"' if aria else ""
    class_attr = f' class="{css}"' if css else ""
    return f'<a{class_attr} href="{html.escape(href, quote=True)}"{rel}{style_attr}{aria_attr}>{label}</a>'


TRIP_SEE_ALSO_LIMIT = 5


def _trip_see_also_html(assembly):
    """Contextual see_also sentences at the end of a trip page's Overview (up to 5)."""
    items = (assembly or {}).get("see_also") or []
    if not items or programmatic.see_also_problems(assembly, limit=TRIP_SEE_ALSO_LIMIT):
        return ""
    sentences = []
    for item in items[:TRIP_SEE_ALSO_LIMIT]:
        before, after = str(item.get("sentence") or "").split("{link}", 1)
        link = f'<a href="{esc(item.get("to") or "")}">{esc(item.get("anchor") or "")}</a>'
        sentences.append(esc(before) + link + esc(after))
    if not sentences:
        return ""
    return f'<p class="pg-seealso">{" ".join(sentences)}</p>'


def _see_also_html(record):
    items = record.get("see_also") or []
    if programmatic.see_also_problems(record):
        return ""
    sentences = []
    for item in items[:2]:
        before, after = str(item.get("sentence") or "").split("{link}", 1)
        link = f'<a href="{esc(item.get("to") or "")}">{esc(item.get("anchor") or "")}</a>'
        sentences.append(esc(before) + link + esc(after))
    if not sentences:
        return ""
    return f'<p class="pg-seealso">{" ".join(sentences)}</p>'


def _criterion_line(page):
    links = programmatic.criterion_links(page)
    if not links:
        return ""
    bits = " · ".join(f'<a href="{esc(path)}">{esc(label)}</a>' for path, label in links)
    return f'<p class="pg-note">{bits}</p>'


def _seasonal_shift_html(page):
    links = programmatic.seasonal_shift_links(page)
    if not links:
        return ""
    bits = [f'<a href="{esc(path)}">{esc(label)}</a>' for path, label in links]
    joined = bits[0] if len(bits) == 1 else " and ".join(bits)
    return f'<p class="pg-note">If the trip slips into the new year, see {joined}.</p>'


def _link_key(href):
    return str(href or "").split("#", 1)[0]


def _unseen_links(items, seen):
    """Keep the first occurrence of each href and record it in `seen`."""
    out = []
    for href, label in items or []:
        key = _link_key(href)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append((href, label))
    return out


def _hub_cross_html(hub, seen=None):
    """Place, route, stay and trip-style links that keep sitemap pages off a single hub."""
    if not hub:
        return ""
    seen = seen if seen is not None else set()
    sections = []
    places = _unseen_links(programmatic.hub_place_links(hub), seen)
    if places:
        sections.append(
            '<section id="place-guides"><h2>Place guides</h2>'
            + _pg_link_list(places, "planner-links pg-hub-list")
            + "</section>"
        )
    routes = _unseen_links(programmatic.hub_route_links(hub), seen)
    if routes:
        sections.append(
            '<section id="country-routes"><h2>Road trips</h2>'
            + _pg_link_list(routes, "planner-links pg-hub-list")
            + "</section>"
        )
    stays = _unseen_links(programmatic.hub_stay_links(hub), seen)
    if stays:
        sections.append(
            '<section id="country-stays"><h2>Where to stay</h2>'
            + _pg_link_list(stays, "planner-links pg-hub-list")
            + "</section>"
        )
    lists = _unseen_links(programmatic.hub_list_links(hub), seen)
    if lists:
        sections.append(
            '<section id="country-lists"><h2>Best places lists</h2>'
            + _pg_link_list(lists, "planner-links pg-hub-list")
            + "</section>"
        )
    styles = _unseen_links(programmatic.hub_style_links(hub), seen)
    if styles:
        sections.append(
            '<section id="trip-styles"><h2>Trip styles</h2>'
            + _pg_link_list(styles, "planner-links pg-hub-list")
            + "</section>"
        )
    return "".join(sections)


def _hub_intro_html(hub):
    text = programmatic.hub_intro_text(hub)
    parts = [f"<p>{esc(part)}</p>" for part in text.split("\n\n") if part.strip()]
    if not parts:
        return ""
    return '<div class="pg-intro">' + "".join(parts) + "</div>"


def _related_hubs_html(hub, seen=None):
    links = programmatic.related_hub_links(hub)
    if seen is not None:
        links = _unseen_links(links, seen)
    if not links:
        return ""
    return '<section id="related-hubs"><h2>Related hubs</h2>' + _pg_link_list(links, "planner-links pg-related") + "</section>"


def render_programmatic_page(page):
    kind = page["kind"]
    url = BASE_URL + page["path"]
    crumbs = programmatic.breadcrumbs(page)
    plan_href = pg_plan_href(page)
    plan_aria = "Plan this road trip" if kind == "between" else "Plan this trip"
    button = _plan_anchor(plan_href, "Plan trip →", aria=plan_aria)
    related = programmatic.related(page)
    merged_hub = None
    if kind == "best-places" and programmatic.is_verified(page):
        candidate = programmatic.get_hub("best-places", page["slug"])
        if candidate and candidate.get("merged") is not None and candidate["merged"]["path"] == page["path"]:
            merged_hub = candidate
    seen_links = {page["path"]}
    if merged_hub:
        seen_links.update(child["path"] for child in merged_hub.get("children") or [])
        for place in page.get("places") or []:
            href = programmatic.place_link(page, place)
            if href:
                seen_links.add(href)
    for path, _label in programmatic.criterion_links(page):
        seen_links.add(path)
    for item in page.get("see_also") or []:
        target = (item or {}).get("to") or ""
        if target:
            seen_links.add(_link_key(target))
    if kind == "where-to-stay":
        eyebrow = " · ".join(bit for bit in ("Where to stay", page.get("destination"), page.get("criterion_label")) if bit)
        toc = [("areas", "The areas"), ("map", "Map")]
        toc += [("hotels", "Example hotels")] if page.get("hotels") else []
        toc += [("when", "When to go"), ("more", "Related"), ("faq", "FAQ")]
        main = (
            '<section id="areas">'
            f"<h2>{esc(len(page.get('areas') or []))} areas to stay, ranked</h2>"
            + _pg_stay_html(page)
            + "</section>"
            + '<section id="map"><h2>Map</h2>'
            + pg_map_html(page, f"Map of {page['h1']}")
            + "</section>"
            + _pg_stay_hotels_html(page)
            + '<section id="when"><h2>When to go</h2>'
            + f"<p>{esc(page.get('best_season'))}</p></section>"
        )
    elif kind == "best-places":
        eyebrow = f"{page.get('destination')} · {page.get('criterion_label')}"
        toc = [("places", "The places"), ("map", "Map"), ("when", "When to go")]
        toc += [("all-lists", "Every list")] if merged_hub and merged_hub["children"] else []
        toc += [("more", "Related"), ("faq", "FAQ")]
        main = (
            '<section id="places">'
            f"<h2>{esc(len(page.get('places') or []))} places, ranked</h2>"
            + _pg_best_places_html(page)
            + "</section>"
            + '<section id="map"><h2>Map</h2>'
            + pg_map_html(page, f"Map of {page['h1']}")
            + "</section>"
            + '<section id="when"><h2>When to go</h2>'
            + f"<p>{esc(page.get('best_season'))}</p></section>"
        )
    else:
        start, end = page.get("start") or {}, page.get("end") or {}
        eyebrow = f"Road trip · {start.get('name')} to {end.get('name')}"
        toc = [("route", "The route"), ("map", "Map"), ("when", "When to go"), ("more", "Related"), ("faq", "FAQ")]
        main = (
            '<section id="route">'
            f"<h2>Stops from {esc(start.get('name'))} to {esc(end.get('name'))}, in order</h2>"
            + _pg_route_summary(page)
            + _pg_route_html(page)
            + '<p class="pg-note">Distances and drive times are road-routing estimates without traffic or breaks.</p>'
            + "</section>"
            + '<section id="map"><h2>Route map</h2>'
            + pg_map_html(page, f"Route map from {start.get('name')} to {end.get('name')}")
            + "</section>"
            + '<section id="when"><h2>When to go</h2>'
            + f"<p>{esc(page.get('best_season'))}</p></section>"
        )
    all_lists = ""
    if merged_hub and merged_hub["children"]:
        all_lists = (
            f'<section id="all-lists"><h2>Every {esc(merged_hub["crumb"])} list</h2>'
            + _pg_link_list([(p["path"], p["h1"]) for p in merged_hub["children"]], "planner-links pg-hub-list")
            + "</section>"
        )
    stay_places = programmatic.stay_place_links(page)
    if merged_hub:
        stay_places = _unseen_links(stay_places, seen_links)
    place_guides = ('<section id="place-guides"><h2>Place guides</h2>'
                    + _pg_link_list(stay_places, "planner-links pg-related") + "</section>") if stay_places else ""
    faqs = "".join(
        f"<h3>{esc(item['question'])}</h3><p>{esc(item['answer'])}</p>" for item in page.get("faqs") or []
    )
    body = (
        '<section class="text-hero"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + f'<p class="eyebrow">{esc(eyebrow)}</p>'
        + f"<h1>{esc(page['h1'])}</h1>"
        + (page_dates.created_line(page_dates.programmatic_pair(kind, page["slug"])[0])
           if programmatic.is_verified(page) else "")
        + f'<p class="lede">{esc(page.get("intro"))}</p>'
        + _see_also_html(page)
        + _criterion_line(page)
        + _seasonal_shift_html(page)
        + f'<p class="planner-cta">{button}</p>'
        + "</div></section>"
        + '<div class="text-layout pg-layout">'
        + _toc_html(toc)
        + '<article class="text-article">'
        + (_hub_intro_html(merged_hub) if merged_hub else "")
        + main
        + all_lists
        + place_guides
        + (_hub_cross_html(merged_hub, seen_links) if merged_hub else "")
        + (_related_hubs_html(merged_hub, seen_links) if merged_hub else "")
        + '<section id="more"><h2>Related</h2>' + _pg_link_list(
            _unseen_links(related, seen_links) if merged_hub else related, "planner-links pg-related"
        ) + "</section>"
        + '<section id="faq"><h2>Frequently asked questions</h2>' + faqs + "</section>"
        + '<section id="start" class="planner-start"><h2>Start your trip</h2>'
        + f"<p>{button}</p></section>"
        + "</article>"
        + '<aside><div class="aside-stack">'
        + '<div class="aside-card is-dark"><small>AI trip planner</small>'
        + "Turn this list into a fresh, custom day-by-day plan."
        + _plan_anchor(plan_href, "Plan trip →", css="", style="color:#fff", aria="Plan it") + "</div>"
        + "</div></aside>"
        + "</div>"
    )
    published, modified = page_dates.programmatic_pair(kind, page["slug"])
    head = (
        _share_head(page["title"], page.get("meta_description") or "", url)
        + pg_json_ld(page, url)
        + page_dates_ld(url, page["h1"], published, modified)
        + breadcrumb_script(crumbs)
        + "\n"
    )
    robots = "" if programmatic.is_verified(page) else _PG_ROBOTS
    return site_shell(page["title"], body, head, TOC_SCRIPT + PG_MAP_SCRIPT, robots=robots)



def _pg_hub_links(hub):
    """Links to every page of a hub, so paginated children stay two clicks from the index."""
    first, label = programmatic.hub_link(hub)
    out = [(first, label)]
    if hub.get("merged") is not None:
        return out  # the merged list page shows every child itself
    for number in range(2, hub["page_count"] + 1):
        out.append((programmatic.hub_page_path(hub, number), f"{label}, page {number}"))
    return out


def render_programmatic_index(kind):
    index_path, index_label = PG_INDEX[kind]
    url = BASE_URL + index_path
    crumbs = [("Home", "/"), (index_label, "")]
    hubs = programmatic.hubs(kind)
    country_hubs = [h for h in hubs if h["type"] == "country"]
    style_hubs = [h for h in hubs if h["type"] == "criterion"]
    # Pages whose country hub is thin are listed here directly, so nothing is more than 3 clicks deep.
    loose = [p for p in programmatic.pages(kind) if programmatic.hub_for_page(p) is None
             and not (kind == "best-places" and programmatic.get_hub(kind, p["slug"]) is not None
                      and programmatic.get_hub(kind, p["slug"]).get("merged") is not None)]
    sections = []
    if style_hubs:
        links = []
        for hub in sorted(style_hubs, key=lambda h: h["crumb"].lower()):
            links += _pg_hub_links(hub)
        sections.append('<h2 id="by-style">By trip style</h2>' + _pg_link_list(links, "planner-links pg-hub-list"))
    if country_hubs:
        links = []
        for hub in sorted(country_hubs, key=lambda h: h["crumb"].lower()):
            links += _pg_hub_links(hub)
        sections.append('<h2 id="by-country">By country</h2>' + _pg_link_list(links, "planner-links pg-hub-list"))
    if loose:
        sections.append(
            f'<h2 id="more-lists">More {_PG_NOUN[kind]}s</h2>'
            + _pg_link_list([(p["path"], p["h1"]) for p in sorted(loose, key=lambda p: p["h1"].lower())], "planner-links pg-hub-list")
        )
    listed = {path for path, _label in (
        [programmatic.hub_link(h) for h in style_hubs + country_hubs] + [(p["path"], p["h1"]) for p in loose]
    )}
    dest_countries = {
        _pg_norm_country(bucket.get("country"))
        for bucket in destination_groups().values()
        if bucket.get("hub")
    }
    singles = []
    for page in programmatic.pages(kind):
        if page["path"] in listed:
            continue
        parents = 0
        if kind == "between":
            for country in programmatic.page_countries(page):
                hub = programmatic.get_hub("between", programmatic.slugify(country))
                if hub and hub.get("indexable"):
                    parents += 1
        else:
            if programmatic.hub_for_page(page):
                parents += 1
            for part in programmatic.criterion_parts(page):
                info = programmatic.criterion_hub(part)
                if not info:
                    continue
                hub = programmatic.get_hub(kind, info[0])
                if hub and hub.get("indexable"):
                    parents += 1
                    break
        countries = programmatic.page_countries(page) or [page.get("country")]
        if parents > 1 or any(_pg_norm_country(country) in dest_countries for country in countries if country):
            continue
        if kind == "between":
            # Country best-places hubs already list these routes when that hub is indexable.
            if any((programmatic.get_hub("best-places", programmatic.slugify(country)) or {}).get("indexable")
                   for country in countries if country):
                continue
        singles.append(page)
    if singles:
        sections.append(
            f'<h2 id="single-hub">More {_PG_NOUN[kind]}s on one hub</h2>'
            + _pg_link_list(
                [(p["path"], p["h1"]) for p in sorted(singles, key=lambda p: p["h1"].lower())],
                "planner-links pg-hub-list",
            )
        )
    title = pg_index_title(kind)
    heading, lede = _pg_index_copy(kind)
    published, modified = page_dates.programmatic_span(kind)
    meta = pg_index_meta(kind)
    listed = [programmatic.hub_link(h) for h in style_hubs + country_hubs] + [(p["path"], p["h1"]) for p in loose]
    items = [
        {"@type": "ListItem", "position": index, "name": label, "url": BASE_URL + path}
        for index, (path, label) in enumerate(listed, start=1)
    ]
    body = (
        '<section class="text-hero"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + f'<p class="eyebrow">{esc(index_label)}</p>'
        + f"<h1>{esc(heading)}</h1>"
        + f'<p class="lede">{esc(lede)}</p>'
        + f'<p class="planner-cta"><a class="btn-pill btn-accent" href="{PLAN_HREF}" style="text-decoration:none;color:#fff" aria-label="Plan a trip">Plan trip →</a></p>'
        + "</div></section>"
        + '<div class="text-layout pg-index">'
        + '<article class="text-article"><section id="all">'
        + "".join(sections)
        + "</section>"
        + "</article></div>"
    )
    head = (
        _share_head(title, meta, url)
        + _json_ld_script({"@context": "https://schema.org", "@type": "ItemList", "name": heading,
                           "numberOfItems": len(items), "itemListElement": items})
        + page_dates_ld(url, heading, published, modified, "CollectionPage")
        + breadcrumb_script(crumbs)
        + "\n"
    )
    return site_shell(title, body, head)


_PG_NOUN = {"best-places": "list", "between": "route", "where-to-stay": "guide"}


def _pg_index_copy(kind):
    if kind == "where-to-stay":
        heading = "Where to Stay, by Trip Style"
        lede = ("The best areas and neighbourhoods to stay in, for first visits, families, couples and more, "
                "each with why it fits and a map. Browse by trip style or by country.")
    elif kind == "best-places":
        heading = "Best Places to Visit by Trip Style"
        lede = ("Ranked places for hiking, couples, kids, beaches, winter and more, each with why it fits "
                "and a map of every place. Browse by trip style or by country.")
    else:
        heading = "Road Trip Stops Between Cities"
        lede = "Stops between two places, in driving order, with the distance and drive time for every leg. Browse by country."
    return heading, lede


def pg_index_title(kind):
    if kind == "where-to-stay":
        heading = "Where to Stay: Best Areas by Trip Style"
    elif kind == "best-places":
        heading = "Best Places to Visit by Trip Style"
    else:
        heading = "Road Trip Stops Between Cities"
    return programmatic.fit_document_title(heading)


def pg_index_meta(kind):
    """Index meta. The visible lede stays as written; the meta drops a sentence when that lede is over the limit."""
    _heading, lede = _pg_index_copy(kind)
    shorter = lede.rsplit(". ", 1)[0] + "." if ". " in lede else lede
    return programmatic.fit_meta([lede, shorter])


def places_hub_title():
    return programmatic.fit_document_title("Places to Visit: When to Go and How to Get There")


def places_hub_meta():
    count = len(programmatic.places())
    full = (f"{count} places from our best-places lists and road trips, each with the best time to visit, "
            "nearest airports, road times and places to pair it with.")
    short = f"{count} places from our lists and road trips, with the best time to visit, airports and road times."
    return programmatic.fit_meta([full, short])


def pg_hub_title(hub, number=1):
    extra = f", Page {number}" if number > 1 else ""
    return programmatic.fit_document_title(hub["title"], extra=extra)


def pg_hub_meta(hub):
    kind = hub["kind"]
    count = len(hub["children"])
    noun = _PG_NOUN[kind]
    if kind == "where-to-stay":
        if hub["type"] == "criterion":
            lede = (f"{count} {noun}{'' if count == 1 else 's'} to the best areas to stay "
                    f"{hub['tail'][0].lower() + hub['tail'][1:]}, each with why every area fits and a map.")
        else:
            lede = f"{count} {noun}{'' if count == 1 else 's'} to the best areas to stay in {hub['crumb']}, by trip style, each with a map."
    elif hub["type"] == "criterion":
        lede = (f"{count} ranked {noun}{'' if count == 1 else 's'} of places {hub['tail'][0].lower() + hub['tail'][1:]}, "
                "each with why every place fits and a map.")
    elif kind == "best-places":
        lede = f"{count} ranked {noun}{'' if count == 1 else 's'} for {hub['crumb']}, by trip style, each with a map of every place."
    else:
        lede = f"{count} {noun}{'' if count == 1 else 's'} with stops in driving order, the distance and drive time for every leg."
    shorter = lede.rsplit(". ", 1)[0] + "." if ". " in lede else lede
    return programmatic.fit_meta([lede, shorter])


def _pg_pager(hub, number):
    if hub["page_count"] <= 1:
        return ""
    bits = []
    for n in range(1, hub["page_count"] + 1):
        href = programmatic.hub_page_path(hub, n)
        if n == number:
            bits.append(f'<span aria-current="page">{n}</span>')
        else:
            bits.append(f'<a href="{esc(href)}">{n}</a>')
    return '<nav class="pg-pager" aria-label="Pages">Page ' + " ".join(bits) + "</nav>"


def render_pg_hub(hub, number=1):
    kind = hub["kind"]
    path = programmatic.hub_page_path(hub, number)
    url = BASE_URL + path
    crumbs = programmatic.hub_breadcrumbs(hub, number)
    size = programmatic.HUB_PAGE_SIZE
    children = hub["children"][(number - 1) * size:number * size]
    heading = hub["heading"][0].upper() + hub["heading"][1:]
    title = pg_hub_title(hub, number)
    count = len(hub["children"])
    lede = pg_hub_meta(hub)
    published, modified = page_dates.programmatic_span(
        pages=[(kind, p["slug"]) for p in hub["children"]]
    )
    if kind == "between":
        rows = [(p["path"], p["h1"]) for p in children]
    else:
        rows = [(p["path"], p["h1"]) for p in children]
    extra = programmatic.hub_related(hub)
    seen_links = {hub.get("path") or path}
    seen_links.update(child["path"] for child in hub.get("children") or [])
    items = [
        {"@type": "ListItem", "position": (number - 1) * size + index, "name": label, "url": BASE_URL + href}
        for index, (href, label) in enumerate(rows, start=1)
    ]
    cross_html = ""
    related_hubs_html = ""
    if number == 1:
        cross_html = _hub_cross_html(hub, seen_links)
        related_hubs_html = _related_hubs_html(hub, seen_links)
        extra = _unseen_links(extra, seen_links)
    body = (
        '<section class="text-hero"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + f'<p class="eyebrow">{esc(PG_INDEX[kind][1])}</p>'
        + f"<h1>{esc(heading)}{esc(f' (page {number})') if number > 1 else ''}</h1>"
        + f'<p class="lede">{esc(lede)}</p>'
        + f'<p class="planner-cta"><a class="btn-pill btn-accent" href="{PLAN_HREF}" style="text-decoration:none;color:#fff" aria-label="Plan a trip">Plan trip →</a></p>'
        + "</div></section>"
        + '<div class="text-layout pg-index">'
        + '<article class="text-article"><section id="all">'
        + (_hub_intro_html(hub) if number == 1 else "")
        + _pg_link_list(rows, "planner-links pg-hub-list")
        + _pg_pager(hub, number)
        + "</section>"
        + cross_html
        + related_hubs_html
        + (('<section id="more"><h2>Related</h2>' + _pg_link_list(extra, "planner-links pg-related") + "</section>") if extra else "")
        + "</article></div>"
    )
    head_links = ""
    if number > 1:
        head_links += f'<link rel="prev" href="{esc(BASE_URL + programmatic.hub_page_path(hub, number - 1))}">\n'
    if number < hub["page_count"]:
        head_links += f'<link rel="next" href="{esc(BASE_URL + programmatic.hub_page_path(hub, number + 1))}">\n'
    head = (
        _share_head(title, lede, url)
        + head_links
        + _json_ld_script({"@context": "https://schema.org", "@type": "ItemList", "name": heading,
                           "numberOfItems": count, "itemListElement": items})
        + page_dates_ld(url, heading, published, modified, "CollectionPage")
        + breadcrumb_script(crumbs)
        + "\n"
    )
    return site_shell(title, body, head, robots="" if hub["indexable"] else _PG_ROBOTS)


DEST_HUB_LINK_CAP = 10
DEST_NEAR_KM = 200.0
_DEST_REGION_ALIASES = {
    "maui": frozenset({"hawaii", "maui"}),
    "oahu": frozenset({"hawaii", "oahu"}),
    "los-angeles": frozenset({"california", "los-angeles", "southern-california"}),
    "miami": frozenset({"florida", "miami"}),
    "new-york": frozenset({"new-york"}),
    "rome": frozenset({"rome", "lazio"}),
    "lisbon": frozenset({"lisbon"}),
    "london": frozenset({"london"}),
}


def _page_name_slugs(page):
    names = []
    for key in ("destination", "region"):
        if page.get(key):
            names.append(page.get(key))
    if page.get("kind") == "between":
        for side in ("start", "end"):
            names.append((page.get(side) or {}).get("name"))
        for stop in page.get("stops") or []:
            names.append(stop.get("name"))
    for key in ("places", "areas"):
        for item in page.get(key) or []:
            names.append(item.get("name"))
    return {programmatic.slugify(name) for name in names if name}


def _destination_aliases(token, display):
    aliases = {token, programmatic.slugify(display)}
    aliases |= set(_DEST_REGION_ALIASES.get(token) or ())
    return {alias for alias in aliases if alias}


def _destination_point(token, display):
    wanted = {token, programmatic.slugify(display)}
    place = programmatic.get_place(token)
    if place and place.get("lat") is not None and place.get("lon") is not None:
        return {"lat": place["lat"], "lon": place["lon"]}
    for place in programmatic.places(indexable_only=False):
        if place.get("slug") in wanted or programmatic.slugify(place.get("name")) in wanted:
            if place.get("lat") is not None and place.get("lon") is not None:
                return {"lat": place["lat"], "lon": place["lon"]}
    for page in programmatic.pages():
        for point in programmatic.page_points(page):
            if programmatic.slugify(point.get("name")) in wanted:
                return point
    return None


def _page_is_country_wide(page):
    dest = programmatic.slugify(page.get("destination"))
    country = programmatic.slugify(page.get("country"))
    return bool(dest and country and dest == country)


def _destination_page_rank(page, token, display, country, aliases, city_point):
    """(priority, distance) when the page belongs on this destination hub, else None.

    Priority 0 is a city match; priority 1 is a same-region or nearby match.
    Country-wide lists are kept only when they name the city.
    """
    names = _page_name_slugs(page)
    dest = programmatic.slugify(page.get("destination"))
    region = programmatic.slugify(page.get("region"))
    city_slugs = {token, programmatic.slugify(display)}
    slug = page.get("slug") or ""
    if dest in city_slugs or slug == token or slug.startswith(token + "-"):
        return (0, 0.0)
    if names & city_slugs:
        return (0, 1.0)
    if _page_is_country_wide(page):
        return None
    wanted = _pg_norm_country(country)
    same_country = bool(wanted) and _pg_norm_country(page.get("country")) == wanted
    if page.get("kind") == "between":
        same_country = same_country or any(_pg_norm_country(name) == wanted for name in programmatic.page_countries(page))
    if not same_country:
        return None
    distance = None
    if city_point:
        distance = programmatic._min_km([city_point], programmatic.page_points(page))
    if dest in aliases or region in aliases:
        return (1, distance if distance is not None else 0.0)
    if distance is not None and distance <= DEST_NEAR_KM:
        return (1, distance)
    return None


def destination_hub_links(token, display, country):
    """City/region programmatic links for a destination hub, city matches first, capped."""
    aliases = _destination_aliases(token, display)
    city_point = _destination_point(token, display)
    ranked = []
    for page in programmatic.pages():
        rank = _destination_page_rank(page, token, display, country, aliases, city_point)
        if rank is None:
            continue
        ranked.append((rank[0], rank[1], page["path"], page["h1"]))
    ranked.sort(key=lambda row: (row[0], row[1], row[2]))
    return [(path, label) for _priority, _distance, path, label in ranked[:DEST_HUB_LINK_CAP]]


def pg_hub_section(token, display, country):
    """Verified programmatic pages genuinely about this city or its region."""
    wanted = _pg_norm_country(country)
    items = destination_hub_links(token, display, country)
    place_items = []
    if wanted:
        for place in programmatic.places():
            if _pg_norm_country(place.get("country")) == wanted:
                place_items.append((place["path"], place["name"]))
        place_items.sort(key=lambda pair: pair[1].lower())
    if not items and not place_items:
        return ""
    heading = ("Best places, road trips and where to stay" if any(p.startswith("/where-to-stay/") for p, _ in items)
               else "Best places and road trips")
    blocks = []
    if items:
        blocks.append(
            '<section class="guide-section" id="ideas" aria-labelledby="ideas-title">'
            '<p class="eyebrow">Trip ideas</p>'
            f'<h2 class="section-title" id="ideas-title">{heading} near {esc(display)}</h2>'
            + _pg_link_list(items, "planner-links pg-hub-links")
            + "</section>"
        )
    if place_items:
        blocks.append(
            '<section class="guide-section" id="place-guides" aria-labelledby="place-guides-title">'
            '<p class="eyebrow">Places</p>'
            f'<h2 class="section-title" id="place-guides-title">Place guides in {esc(country or display)}</h2>'
            + _pg_link_list(place_items, "planner-links pg-hub-links")
            + "</section>"
        )
    return "".join(blocks)


def _pg_hub_response(hub, number):
    if number < 1 or number > hub["page_count"]:
        return HTMLResponse(render_not_found(), status_code=404)
    response = HTMLResponse(render_pg_hub(hub, number))
    if not hub["indexable"]:
        response.headers["X-Robots-Tag"] = _PG_ROBOTS
    return response


def _pg_response(kind, slug):
    lowered = slug.lower()
    target = programmatic.programmatic_redirects().get(f"{PG_INDEX[kind][0]}/{lowered}")
    if slug != lowered:
        return RedirectResponse(target or f"{PG_INDEX[kind][0]}/{lowered}", status_code=301)
    if target:
        return RedirectResponse(target, status_code=301)
    page = programmatic.get(kind, slug)
    hub = programmatic.get_hub(kind, slug)
    if page and (programmatic.is_verified(page) or not hub or not hub["children"]):
        response = HTMLResponse(render_programmatic_page(page))
        if not programmatic.is_verified(page):
            response.headers["X-Robots-Tag"] = _PG_ROBOTS
        return response
    if hub and hub["children"]:
        return _pg_hub_response(hub, 1)
    return HTMLResponse(render_not_found(), status_code=404)


def _pg_paged_response(kind, slug, number):
    if slug != slug.lower():
        return RedirectResponse(f"{PG_INDEX[kind][0]}/{slug.lower()}/page/{number}", status_code=301)
    hub = programmatic.get_hub(kind, slug)
    if not hub or not hub["children"] or (hub.get("merged") is not None):
        return HTMLResponse(render_not_found(), status_code=404)
    if number == 1:
        return RedirectResponse(hub["path"], status_code=301)
    return _pg_hub_response(hub, number)


@app.get("/best-places", response_class=HTMLResponse)
async def best_places_index():
    return HTMLResponse(render_programmatic_index("best-places"))


@app.get("/best-places/{slug}", response_class=HTMLResponse)
async def best_places_page(slug: str):
    return _pg_response("best-places", slug)


@app.get("/best-places/{slug}/page/{number:int}", response_class=HTMLResponse)
async def best_places_hub_page(slug: str, number: int):
    return _pg_paged_response("best-places", slug, number)


@app.get("/between", response_class=HTMLResponse)
async def between_index():
    return HTMLResponse(render_programmatic_index("between"))


@app.get("/between/{slug}", response_class=HTMLResponse)
async def between_page(slug: str):
    return _pg_response("between", slug)


@app.get("/between/{slug}/page/{number:int}", response_class=HTMLResponse)
async def between_hub_page(slug: str, number: int):
    return _pg_paged_response("between", slug, number)


@app.get("/where-to-stay", response_class=HTMLResponse)
async def where_to_stay_index():
    return HTMLResponse(render_programmatic_index("where-to-stay"))


@app.get("/where-to-stay/{slug}", response_class=HTMLResponse)
async def where_to_stay_page(slug: str):
    return _pg_response("where-to-stay", slug)


@app.get("/where-to-stay/{slug}/page/{number:int}", response_class=HTMLResponse)
async def where_to_stay_hub_page(slug: str, number: int):
    return _pg_paged_response("where-to-stay", slug, number)

# ---- Place pages: /places and /places/{slug} ------------------------------------------

PLACE_ROUTER_NOTE = "Road times are routing estimates from OSRM without traffic or breaks; airports are from OurAirports."

# Sourced nearest-airport answers for place pages that needed a clear getting-there paragraph.
# Distances and times are the published figures for these three places only.
PLACE_GETTING_THERE = {
    "galle": (
        "The nearest domestic airport is Koggala Airport (KCT), roughly 16 km (10 miles) southeast of Galle "
        "(about 20 minutes by car). The main international gateway is Bandaranaike International Airport (CMB) "
        "near Colombo, roughly 153 km (95 miles) north (about 2 hours by car via the Southern Expressway, or "
        "about 3.5–4 hours by bus or train). Mattala Rajapaksa International Airport (HRI) in Hambantota is "
        "about 128 km east by road (about 2 hours 10 minutes), though with much more limited scheduled flight "
        "connectivity than CMB."
    ),
    "ko-lanta": (
        "Koh Lanta has no airport. The main and fastest gateway is Krabi International Airport (KBV), roughly "
        "70–88 km away, typically 2 to 2.5 hours by shared minivan or private transfer, including the short car "
        "ferry from Hua Hin pier to Koh Lanta Noi and the Siri Lanta Bridge to Koh Lanta Yai (the car ferry "
        "operates roughly 6 AM to 10 PM). Alternatives include Trang Airport (TST) (about 2.5 to 3 hours by "
        "road and ferry, domestic flights) and Phuket International Airport (HKT) (wider international network, "
        "about 3.5 to 4 hours by road and ferry, or seasonal ferry or speedboat via Koh Phi Phi)."
    ),
    "chamonix": (
        "Chamonix has no airport and no direct train. The nearest major international airport is Geneva Airport "
        "(GVA), roughly 88–99 km northwest via the A40 Autoroute Blanche, about 1 hour 15 minutes to 1 hour "
        "30 minutes by car or private transfer (longer in peak winter traffic or snow), roughly 1 hour 40 minutes "
        "to 2 hours 10 minutes by scheduled coach, or about 2.5+ hours by train with changes (airport to Geneva "
        "Cornavin, Léman Express L3 to Saint-Gervais-les-Bains-Le Fayet, then the Mont-Blanc Express to Chamonix). "
        "Geneva Airport also has a French sector (Secteur France) for arrivals from France. Alternative airports "
        "include Chambéry (CMF) (about 145 km, about 1.5 hours by road, seasonal flights) and Lyon-Saint Exupéry "
        "(LYS) (about 220 km, about 2.5 hours by road)."
    ),
}


def place_plan_href(place):
    where = ", ".join(bit for bit in (place["name"], place.get("country")) if bit)
    return "/?" + urlencode({"where": where}) + "#plan"


def _trim_words(text, limit):
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit + 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-")


# Checked against each place's own airports, road times and best-time text.
PLACE_SEO_OVERRIDES = {
    "port-isaac": (
        "Port Isaac, Cornwall: When to Go and How to Get There",
        "Port Isaac, Cornwall: best time to visit (spring and autumn), Newquay as the nearest airport (about 35 min by road), and Padstow, Fowey and St Ives nearby.",
    ),
    "oeschinensee": (
        "Oeschinensee: Closest Airport, Getting There, Best Time",
        "Oeschinensee above Kandersteg: Bern (BRN) is the closest airport, about 55 min by road. Times from Interlaken, Zermatt, Lucerne. Best June to September.",
    ),
    "koh-rong": (
        "Koh Rong, Cambodia: Nearest Airports and When to Go",
        "Nearest airports to Koh Rong, Cambodia: Dara Sakor (DSY), Sihanouk International (KOS) and Phú Quốc (PQC), plus the best time to visit (Nov to Mar).",
    ),
    "voss": (
        "Voss, Vestland, Norway: Getting There and When to Go",
        "Voss in Vestland, Norway: road times from Bergen (1 h 55 min) and Flåm (1 h 10 min), nearest airport Bergen (BGO), best time June to September.",
    ),
}


def _place_title(place):
    override = PLACE_SEO_OVERRIDES.get(place.get("slug"))
    if override:
        return override[0]
    name = place.get("name") or ""
    country = place.get("country") or ""
    where = ", ".join(bit for bit in (name, country) if bit)
    has_airport = bool(place.get("airports"))
    tail = "Nearest Airport and When to Go" if has_airport else "How to Get There and When to Go"
    title = f"{where}: {tail}" if where else tail
    if len(title) > 60 and name:
        title = f"{name}: {tail}"
    if len(title) > 60 and name:
        short = "Nearest Airport" if has_airport else "How to Get There"
        title = f"{name}: {short}"
    return title


def _place_meta(place):
    override = PLACE_SEO_OVERRIDES.get(place.get("slug"))
    if override:
        return override[1]
    name = place.get("name") or ""
    country = place.get("country") or ""
    where = ", ".join(bit for bit in (name, country) if bit)
    codes = [a.get("iata") for a in (place.get("airports") or []) if a.get("iata")][:3]
    if codes:
        full = (f"{where}: nearest airports ({', '.join(codes)}), road times, "
                "the best time to visit and places to pair it with.")
        short = f"{where}: nearest airports ({', '.join(codes)}), road times and the best time to visit."
        shorter = f"{name}: nearest airports, road times and when to go."
    else:
        full = f"{where}: road times, the best time to visit and places to pair it with."
        short = f"{where}: road times and the best time to visit."
        shorter = f"{name}: road times and when to go."
    return programmatic.fit_meta([full, short, shorter, f"{name}: when to go and how to get there."])


def _place_points(place):
    points = [{"label": "A", "name": place["name"], "lat": place["lat"], "lng": place["lon"], "end": True}]
    for index, (_km, other) in enumerate(programmatic.nearby_places(place), start=1):
        points.append({"label": str(index), "name": other["name"], "lat": other["lat"], "lng": other["lon"]})
    lngs = [p["lng"] for p in points]
    if max(lngs) - min(lngs) > 180:
        for p in points:
            if p["lng"] < 0:
                p["lng"] += 360
    return {"points": points, "line": []}


def _place_map_html(place):
    payload = json.dumps(_place_points(place), ensure_ascii=True).replace("<", "\\u003c")
    return (
        f'<div class="pg-map" id="pg-map" role="region" aria-label="{esc("Map of " + place["name"])}"></div>'
        f'<p class="pg-credit">{PG_OSM_CREDIT}Places geocoded with Nominatim.</p>'
        f'<script type="application/json" id="pg-map-data">{payload}</script>'
    )


def _place_road(entry):
    if not entry.get("drive_s"):
        return ""
    return (f"about {programmatic.duration_text(entry['drive_s'])} by road, "
            f"{programmatic.distance_text(entry['drive_m'])}")


def _place_getting_there(place):
    parts = []
    sourced = PLACE_GETTING_THERE.get(place.get("slug") or "")
    if sourced:
        parts.append("<h3>Nearest airport / getting there</h3>" + f"<p>{esc(sourced)}</p>")
    airports = place.get("airports") or []
    if airports:
        items = []
        for a in airports:
            road = _place_road(a)
            line = f"<strong>{esc(a['name'])} ({esc(a['iata'])})</strong>, {esc(round(a['straight_km']))} km away in a straight line"
            line += f", {esc(road)}" if road else ", no road route found (an island or a water crossing)"
            items.append(f"<li>{line}</li>")
        parts.append("<h3>Nearest airports</h3>" + f'<ul class="pg-facts">{"".join(items)}</ul>')
    towns = [t for t in place.get("towns") or [] if t.get("drive_s")]
    if towns:
        items = "".join(f"<li><strong>From {esc(t['name'])}:</strong> {esc(_place_road(t))}</li>" for t in towns)
        parts.append("<h3>Road times from nearby towns</h3>" + f'<ul class="pg-facts">{items}</ul>')
    parts.append(f'<p class="pg-note">{esc(PLACE_ROUTER_NOTE)} Check bus and train timetables with the operator.</p>')
    return "".join(parts)


def place_json_ld(place, url):
    data = {
        "@context": "https://schema.org",
        "@type": "TouristDestination",
        "name": place["name"],
        "url": url,
        "geo": {"@type": "GeoCoordinates", "latitude": place["lat"], "longitude": place["lon"]},
    }
    if place.get("country"):
        data["containedInPlace"] = {"@type": "Country", "name": place["country"]}
    return _json_ld_script(data)


def render_place_page(place):
    url = BASE_URL + place["path"]
    crumbs = programmatic.place_breadcrumbs(place)
    plan_href = place_plan_href(place)
    button = _plan_anchor(plan_href, "Plan trip →", aria="Plan a trip here")
    mentions = programmatic.live_mentions(place)
    location = programmatic.place_location_line(place)
    where = programmatic.place_location_tail(place)
    paths = [m.get("path") or "" for m in mentions]
    if mentions and all(path.startswith("/between/") for path in paths):
        on_line = f"It is on {len(mentions)} of our road trips."
    else:
        on_line = f"It is on {len(mentions)} of our best-places lists and road trips."
    lede = (f"{location}. " if location else "") + (
        f"{on_line} Here is why, when to go, how to get there and what to pair it with."
    )
    blurbs = "".join(
        f'<li><a href="{esc(m["path"])}">{esc(m["h1"])}</a>: {esc(m["why"])}</li>' for m in mentions if m.get("why")
    )
    best_time = programmatic.place_best_time(place)["text"]
    best_time_html = f'<p class="pg-best-time">{esc(best_time)}</p>' if best_time else ""
    nearby = programmatic.nearby_places(place)
    nearby_html = "".join(
        f'<li><a href="{esc(other["path"])}">{esc(other["name"])}</a>, about {esc(round(km))} km away</li>'
        for km, other in nearby
    )
    on_pages = _pg_link_list([(m["path"], m["h1"]) for m in mentions] + programmatic.place_stay_links(place),
                            "planner-links pg-related")
    country_hub = programmatic.place_country_hub_link(place)
    country_html = ""
    if country_hub:
        country_html = f'<p><a href="{esc(country_hub[0])}">{esc(country_hub[1])}</a></p>'
    faqs = "".join(
        f"<h3>{esc(item.get('question') or '')}</h3><p>{esc(item.get('answer') or '')}</p>"
        for item in (place.get("faqs") or []) if item.get("question") and item.get("answer")
    )
    faq_html = f'<section id="faq"><h2>Frequently asked questions</h2>{faqs}</section>' if faqs else ""
    toc = [("about", "About"), ("map", "Map"), ("when", "When to go"), ("getting-there", "Getting there"),
           ("nearby", "Nearby"), ("lists", "On these pages")]
    body = (
        '<section class="text-hero"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + f'<p class="eyebrow">{esc(where or programmatic.PLACES_LABEL)}</p>'
        + f"<h1>{esc(place['name'])}</h1>"
        + f'<p class="lede">{esc(lede)}</p>'
        + f'<p class="planner-cta">{button}</p>'
        + "</div></section>"
        + '<div class="text-layout pg-layout">'
        + _toc_html(toc)
        + '<article class="text-article">'
        + f'<section id="about"><h2>Why it made our lists</h2><ul class="pg-facts">{blurbs}</ul>'
        + _see_also_html(place)
        + "</section>"
        + '<section id="map"><h2>Map</h2>' + _place_map_html(place) + "</section>"
        + '<section id="when"><h2>Best time to visit</h2>' + best_time_html + "</section>"
        + '<section id="getting-there"><h2>How to get there</h2>' + _place_getting_there(place) + "</section>"
        + f'<section id="nearby"><h2>Pair it with</h2><ul class="pg-facts">{nearby_html}</ul></section>'
        + '<section id="lists"><h2>' + ("On these lists, road trips and where-to-stay guides"
                                       if programmatic.place_stay_links(place) else "On these lists and road trips")
        + "</h2>" + country_html + on_pages + "</section>"
        + faq_html
        + '<section id="start" class="planner-start"><h2>Plan a trip here</h2>'
        + f"<p>{button}</p></section>"
        + "</article>"
        + '<aside><div class="aside-stack">'
        + '<div class="aside-card is-dark"><small>AI trip planner</small>'
        + f"Turn {esc(place['name'])} into a fresh, custom day-by-day plan."
        + _plan_anchor(plan_href, "Plan trip →", css="", style="color:#fff", aria="Plan it") + "</div>"
        + "</div></aside>"
        + "</div>"
    )
    head = (
        _share_head(_place_title(place), _place_meta(place), url)
        + place_json_ld(place, url)
        + page_dates_ld(url, place["name"], *page_dates.programmatic_pair("places", place["slug"]))
        + breadcrumb_script(crumbs)
        + "\n"
    )
    robots = "" if programmatic.place_indexable(place) else _PG_ROBOTS
    return site_shell(_place_title(place), body, head, TOC_SCRIPT + PG_MAP_SCRIPT, robots=robots)


def render_places_hub():
    url = BASE_URL + programmatic.PLACES_PATH
    crumbs = [("Home", "/"), (programmatic.PLACES_LABEL, "")]
    by_country = {}
    for place in programmatic.places():
        by_country.setdefault(place.get("country") or "Other", []).append((place["path"], place["name"]))
    sections = "".join(
        f'<h2 id="{esc(programmatic.slugify(country))}">{esc(country)}</h2>'
        + _pg_link_list(sorted(items, key=lambda pair: pair[1].lower()), "planner-links pg-hub-list")
        for country, items in sorted(by_country.items())
    )
    extra_lists = []
    for page in programmatic.pages("best-places"):
        hub = programmatic.get_hub("best-places", page["slug"])
        if hub and hub.get("merged") is not None and hub["merged"]["path"] == page["path"] and not hub.get("children"):
            extra_lists.append((page["path"], page["h1"]))
    if extra_lists:
        sections += (
            '<h2 id="country-lists">Country lists</h2>'
            + _pg_link_list(sorted(extra_lists, key=lambda pair: pair[1].lower()), "planner-links pg-hub-list")
        )
    title = places_hub_title()
    desc = places_hub_meta()
    published, modified = page_dates.programmatic_span("places")
    body = (
        '<section class="text-hero"><div class="wrap">'
        + breadcrumb_nav_from(crumbs)
        + '<p class="eyebrow">Places</p>'
        + f"<h1>{esc(programmatic.PLACES_LABEL)}</h1>"
        + f'<p class="lede">{esc(desc)}</p>'
        + "</div></section>"
        + '<div class="text-layout pg-layout"><article class="text-article">'
        + sections
        + "</article></div>"
    )
    head = (
        _share_head(title, desc, url)
        + page_dates_ld(url, programmatic.PLACES_LABEL, published, modified, "CollectionPage")
        + breadcrumb_script(crumbs)
        + "\n"
    )
    return site_shell(title, body, head)


@app.get("/places", response_class=HTMLResponse)
async def places_hub():
    return HTMLResponse(render_places_hub())


@app.get("/places/{slug}", response_class=HTMLResponse)
async def place_page(slug: str):
    if slug != slug.lower():
        return RedirectResponse(f"{programmatic.PLACES_PATH}/{slug.lower()}", status_code=301)
    place = programmatic.get_place(slug)
    if not place:
        return HTMLResponse(render_not_found(), status_code=404)
    response = HTMLResponse(render_place_page(place))
    if not programmatic.place_indexable(place):
        response.headers["X-Robots-Tag"] = _PG_ROBOTS
    return response


def plain_text(fragment):
    text = re.sub(r"<[^>]+>", " ", fragment or "")
    return " ".join(html.unescape(text).split())


def read_text(path):
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


def write_text_atomic(path, text):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=directory or ".", prefix=".page-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def sidecar_path(slug):
    return os.path.join(PAGES_DIR, ".enhanced", slug + ".html")


def apply_tagline(document):
    """Swap the old site tagline, and use the shared header on stored pages."""
    document = _OLD_TAGLINE_RE.sub(TAGLINE, document)
    return ensure_site_header(document)


def page_title_from_html(document):
    patterns = (
        r'<h1\b[^>]*class="[^"]*trip-title[^"]*"[^>]*>(.*?)</h1>',
        r"<h2\b[^>]*>(.*?)</h2>",
        r"<title>(.*?)</title>",
    )
    skip = {"tripassembler", "key constraints", "recommended options", "related trips", "route map"}
    for pattern in patterns:
        match = re.search(pattern, document or "", re.S | re.I)
        if not match:
            continue
        text = plain_text(match.group(1))
        text = re.sub(r"\s*\|\s*TripAssembler\s*$", "", text).strip()
        if text and text.casefold() not in skip:
            return text
    return ""


def normalize_trip_headings(document):
    """H1, then H2, then H3. Promote a lone title and a section that skipped H2."""
    if not document:
        return document
    header_end = 0
    match = re.search(r"</header>", document, re.I)
    if match:
        header_end = match.end()
    head, rest = document[:header_end], document[header_end:]
    if not re.search(r"<h1\b", rest, re.I):
        updated, count = re.subn(
            r"<h2\b([^>]*)>",
            r'<h1 class="trip-title"\1>',
            rest,
            count=1,
            flags=re.I,
        )
        if count:
            rest = re.sub(r"</h2>", "</h1>", updated, count=1, flags=re.I)
    headings = list(re.finditer(r"<h([1-3])\b", rest, re.I))
    if len(headings) >= 2 and headings[0].group(1) == "1" and headings[1].group(1) == "3":
        start = headings[1].start()
        rest = rest[:start] + re.sub(r"<h3\b", "<h2", rest[start:], count=1, flags=re.I)
        close = rest.lower().find("</h3>", start)
        if close != -1:
            rest = rest[:close] + "</h2>" + rest[close + 5:]
    return head + rest


_FOOTER_RE = re.compile(r"<footer\b[^>]*>.*?</footer>", re.I | re.S)


def ensure_footer(document):
    footer = site_footer_html()
    match = _FOOTER_RE.search(document or "")
    if not match:
        if "</body>" in (document or ""):
            return document.replace("</body>", footer + "\n</body>", 1)
        return (document or "") + footer
    current = match.group(0)
    if (
        'class="site-footer"' in current
        and 'href="/saved"' in current
        and 'href="/contact"' in current
        and "google-add-preferred-source-btn" in current
    ):
        return document
    return document[:match.start()] + footer + document[match.end():]


_LD_JSON_RE = re.compile(
    r'<script type="application/ld\+json">(.*?)</script>',
    re.I | re.S,
)


def trip_created_date(slug):
    """Visible Created date for an indexable catalog trip, or ''."""
    if not slug or is_listed_private(slug):
        return ""
    if not (load_curated(slug) or legacy_page(slug)):
        return ""
    published, _modified = trip_date_pair(slug)
    return published or ""


def trip_date_pair(slug, data=None, created_at=None):
    """Published and modified dates for a trip page, as YYYY-MM-DD or None."""
    if data is None:
        data = load_curated(slug)
    if created_at is None and not data:
        try:
            for entry in load_index() or []:
                if isinstance(entry, dict) and entry.get("slug") == slug:
                    created_at = entry.get("created_at")
                    break
        except (OSError, ValueError, TypeError):
            created_at = None
    return page_dates.for_trip(slug, data=data, created_at=created_at)


_MAPLIBRE_LINK_RE = re.compile(r"<link[^>]+maplibre-gl[^>]*>\s*", re.I)
_MAPLIBRE_SRC_RE = re.compile(
    r"<script[^>]+src=['\"][^'\"]*maplibre-gl[^'\"]*['\"][^>]*>\s*</script>\s*",
    re.I,
)


def ensure_lazy_map(document):
    """Drop blocking MapLibre tags on stored pages and attach the lazy loader."""
    if not document or 'id="trip-map-data"' not in document:
        return document
    document = _MAPLIBRE_LINK_RE.sub("", document)
    document = _MAPLIBRE_SRC_RE.sub("", document)
    loader = trip_view._MAP_SCRIPT + trip_view._MAP_LOADER + "\n"
    if 'id="trip-map-loader"' in document:
        document = re.sub(
            r'<script id="trip-map-loader">.*?</script>\s*',
            trip_view._MAP_LOADER.strip() + "\n",
            document,
            count=1,
            flags=re.S,
        )
        return document
    if "</body>" in document:
        document = document.replace("</body>", loader + "</body>", 1)
    else:
        document += loader
    return document


_VISIBLE_TRIP_DATE_RE = re.compile(
    r'<p class="(?:hero-updated|page-updated)">\s*'
    r'<time datetime="\d{4}-\d{2}-\d{2}">(?:Updated|Created) [^<]+</time>\s*</p>',
    re.I,
)


def ensure_trip_dates(document, slug):
    """Show Created on indexable catalog trips; keep Article JSON-LD dates."""
    published, modified = trip_date_pair(slug)
    document = _VISIBLE_TRIP_DATE_RE.sub("", document or "")
    created = trip_created_date(slug)
    if created:
        line = page_dates.created_line(created, css="hero-updated")
        document, n = re.subn(
            r'(<h1\b[^>]*class="[^"]*trip-title[^"]*"[^>]*>.*?</h1>)',
            r"\1" + line,
            document,
            count=1,
            flags=re.I | re.S,
        )
        if n == 0:
            document, _n = re.subn(
                r"(<h1\b[^>]*>.*?</h1>)",
                r"\1" + line,
                document,
                count=1,
                flags=re.I | re.S,
            )
    if not modified:
        return document

    def replacer(match):
        raw = match.group(1)
        try:
            data = json.loads(raw.strip().replace("<\\/", "</"))
        except ValueError:
            return match.group(0)
        nodes = data.get("@graph") if isinstance(data, dict) else None
        targets = nodes if isinstance(nodes, list) else ([data] if isinstance(data, dict) else [])
        changed = False
        for node in targets:
            if not (isinstance(node, dict) and node.get("@type") == "Article"):
                continue
            if published and node.get("datePublished") != published:
                node["datePublished"] = published
                changed = True
            if modified and node.get("dateModified") != modified:
                node["dateModified"] = modified
                changed = True
        if not changed:
            return match.group(0)
        payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
        return f'<script type="application/ld+json">{payload}</script>'

    return _LD_JSON_RE.sub(replacer, document)



def _strip_breadcrumb_scripts(document):
    """Drop BreadcrumbList nodes so a stored page cannot keep an unnamed trail."""
    def replacer(match):
        raw = match.group(1)
        try:
            data = json.loads(raw.strip().replace("<\\/", "</"))
        except ValueError:
            return match.group(0)
        if isinstance(data, dict) and data.get("@type") == "BreadcrumbList":
            return ""
        nodes = data.get("@graph") if isinstance(data, dict) else None
        if not isinstance(nodes, list):
            return match.group(0)
        kept = [
            node for node in nodes
            if not (isinstance(node, dict) and node.get("@type") == "BreadcrumbList")
        ]
        if len(kept) == len(nodes):
            return match.group(0)
        if not kept:
            return ""
        data = dict(data)
        data["@graph"] = kept
        payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
        return f'<script type="application/ld+json">{payload}</script>'

    return _LD_JSON_RE.sub(replacer, document or "")


def ensure_breadcrumb_jsonld(document, parts):
    document = _strip_breadcrumb_scripts(document)
    script = breadcrumb_script(parts)
    if "</head>" in (document or ""):
        return document.replace("</head>", script + "\n</head>", 1)
    return script + "\n" + (document or "")


def ensure_more_city(document, slug, location):
    more = more_city_html(slug, location)
    document = re.sub(r'\s*<p class="more-city">[\s\S]*?</p>', "", document or "", count=1)
    if not more:
        return document
    marker = '<section class="related-trips"'
    if marker in document:
        return document.replace(marker, more + "\n" + marker, 1)
    for needle in ('<div class="actions">', "<footer>", "<footer "):
        if needle in document:
            return document.replace(needle, more + "\n" + needle, 1)
    return document + "\n" + more


def ensure_breadcrumb(document, slug):
    document = document or ""
    title = page_title_from_html(document) or str(slug or "").replace("-", " ")
    location = location_from_html(document)
    parts = itinerary_crumbs(slug, title, location)
    nav = breadcrumb_nav_from(parts)
    if 'class="crumbs"' in document:
        document = re.sub(
            r'<nav class="crumbs"[\s\S]*?</nav>',
            lambda _match: nav,
            document,
            count=1,
        )
    else:
        needle = '<div class="container">'
        if needle in document:
            document = document.replace(needle, needle + "\n  " + nav, 1)
        else:
            document += nav
    document = ensure_more_city(document, slug, location)
    return ensure_breadcrumb_jsonld(document, parts)


def _stored_page_is_drive(document):
    return "Planned as a drive" in document


def _stored_page_origin(document):
    match = re.search(r'data-origin="([^"]*)"', document)
    return html.unescape(match.group(1)).strip() if match else ""


def _stored_arrival_airport(document):
    """First airport named in an old 'Getting there' airports list, as 'Name (CODE)'."""
    block = re.search(r"<h3>Airports</h3>\s*<ul>(.*?)</ul>", document, re.S)
    if not block:
        return ""
    item = re.search(r"<strong>(.*?)</strong>", block.group(1), re.S)
    if not item:
        return ""
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", item.group(1))).split())
    match = re.match(r"^([A-Z]{3})\s+(.+)$", text)
    if match:
        return f"{match.group(2)} ({match.group(1)})"
    return text


def _stored_route_stops(document):
    block = re.search(r'<ol class="stops">(.*?)</ol>', document, re.S)
    if not block:
        return []
    stops = []
    for query in re.findall(r'google\.com/maps/search/\?api=1(?:&amp;|&)query=([^"&]+)', block.group(1)):
        stops.append(unquote_plus(html.unescape(query)))
    return stops


def fix_stored_route_map(document):
    """Old stored trip pages (before the Nov 30 map redesign) embed a Google
    directions map. Some of them start that route at the traveler's From city.
    Unless the trip is a road trip, start it at the arrival airport, or at the
    first listed stop, and drop the 'starts at <From>' hint.
    """
    if not document or "maps/embed/v1/directions" not in document:
        return document
    origin = _stored_page_origin(document)
    if not origin or _stored_page_is_drive(document):
        return document
    origin_key = _norm_place(origin)

    def is_origin(value):
        return _norm_place(unquote_plus(html.unescape(value))) == origin_key

    starts_at_origin = False
    for value in re.findall(r"[?&](?:amp;)?origin=([^&\"\s]+)", document):
        if is_origin(value):
            starts_at_origin = True
            break
    if not starts_at_origin:
        return document
    replacement = _stored_arrival_airport(document)
    stops = [stop for stop in _stored_route_stops(document) if not is_origin(stop)]
    if not replacement and stops:
        replacement = stops[0]
    if not replacement:
        return document

    def swap(match):
        if is_origin(match.group(2)):
            return match.group(1) + encode_place(replacement)
        return match.group(0)

    document = re.sub(r"([?&](?:amp;)?origin=)([^&\"\s]+)", swap, document)
    document = re.sub(
        r'<p class="hint">The route map on this page starts at [^<]*</p>',
        "",
        document,
    )
    return document


def rewrite_stored_redirects(document):
    """Point stored-page hrefs at the current slug so a retired URL is not linked."""
    if not document or (
        'href="/pages/' not in document
        and 'href="/trip/' not in document
        and 'href="/trips/' not in document
        and 'href="/page/' not in document
    ):
        return document

    def replacer(match):
        slug = match.group(1)
        target = follow_redirect(slug)
        if target and target != slug and live_page(target):
            return f'href="/pages/{target}.html"'
        return match.group(0)

    document = re.sub(r'href="/pages/([a-z0-9-]+)\.html"', replacer, document)

    def trip_replacer(match):
        slug = match.group(2)
        target = follow_redirect(slug) or slug
        if live_page(target) or curated_or_disk(target) or legacy_page(target):
            return f'href="/pages/{target}.html"'
        return match.group(0)

    document = re.sub(r'href="/(trip|trips|page)/([a-z0-9-]+)(?:\.html)?"', trip_replacer, document)
    return re.sub(r'href="/pages/([a-z0-9-]+)"', replacer, document)


def finish_served_page(slug, document):
    import page_repairs
    document, _ = page_repairs.strip_prompt_example_leaks(
        document, location=location_from_html(document), slug=slug
    )
    document = rewrite_stored_redirects(document)
    document = fix_stored_route_map(document)
    document = apply_tagline(document)
    document = ensure_breadcrumb(document, slug)
    document = normalize_trip_headings(document)
    document = ensure_lazy_map(document)
    document = ensure_trip_dates(document, slug)
    document = fix_stored_foreign_map_pins(document)
    return ensure_footer(document)


_TRIP_MAP_DATA = re.compile(
    r'(<script type="application/json" id="trip-map-data">)(.*?)(</script>)', re.S
)


def _with_drive_origin_pin(points, kept, origin):
    """Put the drive's start pin back after the country filter.

    Only the first dropped pin that names the From city returns, in its
    original place. Every other out-of-country pin stays off the map.
    """
    if not origin:
        return kept
    kept_ids = {id(point) for point in kept}
    for point in points or []:
        if not isinstance(point, dict) or id(point) in kept_ids:
            continue
        if not _mentions_place(point.get("label"), origin):
            continue
        chosen = kept_ids | {id(point)}
        return [item for item in points if id(item) in chosen]
    return kept


def fix_stored_foreign_map_pins(document):
    """Stored trip pages keep the map pins they were saved with. Drop pins
    that fall outside every country the page's destination names, such as
    Palermo, Sicily on a Buenos Aires trip, then put a road trip's From
    city back. Idempotent."""
    if not document or 'id="trip-map-data"' not in document:
        return document
    location = location_from_html(document)
    codes = trip_geo.countries_in(location)
    codes = {code for code in codes if code in trip_geo.country_boxes()}
    if not codes:
        return document
    drive_origin = _stored_page_origin(document) if _stored_page_is_drive(document) else ""

    def swap(match):
        try:
            data = json.loads(match.group(2).replace("\u003c", "<"))
        except ValueError:
            return match.group(0)
        points = data.get("points") if isinstance(data, dict) else None
        if not isinstance(points, list):
            return match.group(0)
        kept = drop_foreign_map_points(points, codes)
        kept = _with_drive_origin_pin(points, kept, drive_origin)
        if len(kept) == len(points):
            return match.group(0)
        data["points"] = kept
        payload = json.dumps(data, ensure_ascii=True).replace("<", "\u003c")
        return match.group(1) + payload + match.group(3)

    return _TRIP_MAP_DATA.sub(swap, document)


def location_from_html(document):
    match = re.search(r"<strong>\s*Location:\s*</strong>\s*([^<]+)", document or "", re.I)
    if match:
        return plain_text(match.group(1))
    block = re.search(
        r'<script type="application/ld\+json">(.*?)</script>',
        document or "",
        re.S | re.I,
    )
    if not block:
        return ""
    try:
        data = json.loads(block.group(1).strip().replace("<\\/", "</"))
    except ValueError:
        return ""
    nodes = data.get("@graph") if isinstance(data, dict) else None
    if not isinstance(nodes, list):
        nodes = [data] if isinstance(data, dict) else []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        dest = node.get("touristDestination")
        if isinstance(dest, dict) and dest.get("name"):
            return str(dest["name"]).strip()
        if isinstance(dest, str) and dest.strip():
            return dest.strip()
    return ""


def city_from_title_or_slug(title, slug):
    match = re.search(r"\bin\s+(.+)$", title or "", re.I)
    if match:
        return match.group(1).strip(" .")
    spaced = (slug or "").replace("-", " ").casefold()
    for key in _PLACE_KEYS:
        if spaced == key or spaced.startswith(key + " "):
            return key.title()
    return ""


def popular_slugs():
    global _popular_slugs
    if _popular_slugs is None:
        _popular_slugs = set(HOME_TRIP_SLUGS)
    return _popular_slugs


def describe_trip(slug, title, location="", created_at=""):
    title = " ".join(str(title or "").split())
    location = " ".join(str(location or "").split())
    if location.lower() in {"see request", "travel"}:
        location = ""
    city = ""
    country = ""
    if location:
        bits = [bit.strip() for bit in location.split(",") if bit.strip()]
        if bits:
            city = bits[0]
        if len(bits) >= 2:
            country = bits[-1]
    if not city:
        city = city_from_title_or_slug(title, slug)
    meta = PLACE_META.get(city.casefold())
    region = ""
    if meta:
        if not country:
            country = meta[0]
        region = meta[1]
    blob = " ".join((slug.replace("-", " "), title, location, city)).casefold()
    themes = [name for name, words in _THEMES if any(word in blob for word in words)]
    if city and country and city.casefold() != country.casefold():
        query = f"{city}, {country}"
    elif location:
        query = location
    else:
        query = city or title
    return {
        "slug": slug,
        "title": title or (slug or "trip").replace("-", " ").title(),
        "location": location,
        "city": city,
        "country": country,
        "region": region.casefold(),
        "themes": themes,
        "created_at": created_at or "",
        "popular": slug in popular_slugs(),
        "query": query,
    }


def _date_rank(created_at):
    text = str(created_at or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return 0
    try:
        year, month, day = (int(part) for part in text.split("-"))
    except ValueError:
        return 0
    return year * 10000 + month * 100 + day


def _catalog_stamp():
    try:
        index_stat = os.stat(INDEX_FILE)
        index_key = (index_stat.st_mtime_ns, index_stat.st_size)
    except OSError:
        index_key = (0, 0)
    legacy_key = []
    for slug in legacy_slugs():
        path = os.path.join(LEGACY_DIR, slug + ".html")
        try:
            stat = os.stat(path)
        except OSError:
            continue
        legacy_key.append((slug, stat.st_mtime_ns, stat.st_size))
    content_key = []
    for slug in curated_slugs():
        path = curated_path(slug)
        try:
            stat = os.stat(path)
        except OSError:
            continue
        content_key.append((slug, stat.st_mtime_ns, stat.st_size))
    extra_key = []
    for path in (quality_meta_path(), gone_file_path()):
        try:
            stat = os.stat(path)
            extra_key.append((path, stat.st_mtime_ns, stat.st_size))
        except OSError:
            extra_key.append((path, 0, 0))
    return (LEGACY_DIR, CONTENT_DIR, index_key, tuple(legacy_key), tuple(content_key), tuple(extra_key))


def trip_catalog():
    """Legacy pages plus index.json, parsed once until those files change."""
    key = _catalog_stamp()
    if _catalog.get("key") == key and _catalog.get("items") is not None:
        return _catalog["items"]
    items = {}
    for slug in legacy_slugs():
        # Old URLs that 301 to a page we still publish should not be linked.
        # A same-named file in a test directory, with no target on disk, stays.
        if slug in redirects():
            target = follow_redirect(slug)
            if target != slug and (curated_or_disk(target) or legacy_page(target)):
                continue
        path = os.path.join(LEGACY_DIR, slug + ".html")
        try:
            title = page_title_from_html(read_text(path))
        except OSError:
            continue
        items[slug] = describe_trip(slug, title or slug.replace("-", " "))
    for slug in curated_slugs():
        data = load_curated(slug)
        if not data:
            continue
        _published, modified = trip_date_pair(slug, data)
        item = describe_trip(
            slug,
            str(data.get("title") or ""),
            str(data.get("location") or ""),
            created_at=modified or "",
        )
        item["hook"] = str(data.get("hook") or "")
        item["nights"] = data.get("nights") or ""
        budget = data.get("budget") if isinstance(data.get("budget"), dict) else {}
        item["budget_label"] = str(budget.get("lodging_per_night") or "")
        thumb = data.get("card_image") if isinstance(data.get("card_image"), dict) else None
        if thumb and safe_url(thumb.get("src")):
            item["thumb"] = thumb
        items[slug] = item
    try:
        index = generated_entries()
    except (OSError, ValueError):
        index = []
    if isinstance(index, list):
        for entry in index:
            if not isinstance(entry, dict):
                continue
            slug = str(entry.get("slug") or "")
            if not _SLUG_RE.fullmatch(slug) or not resolve_page_file(slug):
                continue
            title = str(entry.get("title") or "").strip()
            location = str(entry.get("location") or "").strip()
            created = str(entry.get("created_at") or "").strip()
            if not title:
                path = resolve_page_file(slug)
                try:
                    title = page_title_from_html(read_text(path)) if path else ""
                except OSError:
                    title = ""
            item = describe_trip(slug, title, location, created_at=created)
            item["generated"] = True
            items[slug] = item
    _catalog["key"] = key
    _catalog["items"] = list(items.values())
    return _catalog["items"]


def rank_related(current, pool, limit=RELATED_LIMIT):
    """Same place, then country, then region, then shared themes, then recent and popular."""
    city = (current.get("city") or "").casefold()
    country = (current.get("country") or "").casefold()
    region = (current.get("region") or "").casefold()
    themes = set(current.get("themes") or [])
    ranked = []
    for item in pool:
        slug = item.get("slug") or ""
        if not slug or slug == current.get("slug"):
            continue
        item_city = (item.get("city") or "").casefold()
        item_country = (item.get("country") or "").casefold()
        item_region = (item.get("region") or "").casefold()
        shared = len(themes & set(item.get("themes") or []))
        ranked.append((
            0 if city and item_city and city == item_city else 1,
            0 if country and item_country and country == item_country else 1,
            0 if region and item_region and region == item_region else 1,
            -shared,
            -_date_rank(item.get("created_at")),
            0 if item.get("popular") else 1,
            slug,
            item,
        ))
    ranked.sort(key=lambda row: row[:-1])
    # Visitor-generated trips are capped so a burst of new ones cannot flood a rail.
    picked = []
    generated = 0
    per_city = {}
    for row in ranked:
        item = row[-1]
        if item.get("generated"):
            city_key = (item.get("city") or "").casefold()
            if (
                generated >= trip_quality.GENERATED_PER_LIST
                or per_city.get(city_key, 0) >= trip_quality.GENERATED_PER_CITY
            ):
                continue
            generated += 1
            per_city[city_key] = per_city.get(city_key, 0) + 1
        picked.append(item)
        if len(picked) >= limit:
            break
    return picked


_THEME_HOOKS = {
    "walkable": "Walkable",
    "pet-friendly": "Pet-friendly",
    "budget": "Under $200/night",
    "beach": "Beach",
    "luxury": "Luxury",
    "pool": "Private pool",
    "romantic": "Quiet romantic",
    "nature": "Nature",
}


def theme_hook(item):
    """One line for a related-trip card: nights, budget, and theme."""
    if item.get("hook"):
        return str(item["hook"]).strip()
    bits = []
    try:
        nights = int(item.get("nights") or 0)
    except (TypeError, ValueError):
        nights = 0
    if nights:
        bits.append(trip_seo.plural(nights, "night"))
    if item.get("budget_label"):
        bits.append(str(item["budget_label"]))
    for theme in item.get("themes") or []:
        label = _THEME_HOOKS.get(theme)
        if label and label not in bits:
            bits.append(label)
    return " · ".join(bits[:3]) if bits else "Custom trip"


def content_thumb(item):
    """A thumbnail stored with this trip. City-pool photos are not used."""
    image = item.get("thumb") if isinstance(item.get("thumb"), dict) else None
    if not image or not safe_url(image.get("src")):
        return None
    return image


def related_card_html(item, avoid_files=None, page_city=""):
    href = html.escape(f"/pages/{item['slug']}.html", quote=True)
    title = esc(item.get("title") or "Trip")
    meta = item.get("city") or item.get("location") or ""
    meta_html = f"<small>{esc(meta)}</small>" if meta else ""
    hook = theme_hook(item)
    hook_html = f'<p class="related-hook">{esc(hook)}</p>' if hook else ""
    media = ""
    attr = ""
    image = content_thumb(item)
    item_city = str(item.get("city") or "")
    # A thumbnail has to belong to this card's city and to the page it is shown on.
    if image and page_city and item_city and item_city.casefold() != page_city.casefold():
        image = None
    if image:
        src = safe_url(image.get("src"))
        alt = esc(image.get("title") or item.get("title") or "Trip photo")
        try:
            width = int(image.get("width") or 640)
            height = int(image.get("height") or 480)
        except (TypeError, ValueError):
            width, height = 640, 480
        media = (
            f'<img class="related-thumb" src="{src}" width="{width}" height="{height}" alt="{alt}" '
            f'loading="lazy" decoding="async">'
        )
        page = safe_url(image.get("page"))
        if page:
            attr = (
                f'<p class="wiki-attr-line"><a href="{page}" target="_blank" '
                f'rel="noopener noreferrer">{esc(image.get("title") or "Source")}</a></p>'
            )
    return (
        '<article class="related-card">'
        f'<a class="related-link" href="{href}">{media}'
        f'<span class="related-title">{title}</span>{meta_html}{hook_html}</a>'
        f"{attr}</article>"
    )


def pinned_related(slug, pool, limit):
    """Slugs a curated page names first. Absent on every other trip."""
    data = load_curated(slug) if slug else None
    raw = data.get("related_slugs") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return []
    by_slug = {item.get("slug"): item for item in pool if item.get("slug")}
    picked = []
    seen = set()
    for name in raw:
        item = by_slug.get(str(name or ""))
        if not item or item["slug"] == slug or item["slug"] in seen:
            continue
        picked.append(item)
        seen.add(item["slug"])
        if len(picked) >= limit:
            break
    return picked


def related_section_html(slug, title, location, limit=RELATED_LIMIT):
    pool = trip_catalog()
    current = next((item for item in pool if item.get("slug") == slug), None)
    described = describe_trip(
        slug,
        title or (current or {}).get("title", ""),
        location or (current or {}).get("location", ""),
        created_at=(current or {}).get("created_at", ""),
    )
    if current:
        described["popular"] = current.get("popular")
        if not title and not location:
            described = current
    picks = pinned_related(slug, pool, limit)
    if len(picks) < limit:
        seen = {item.get("slug") for item in picks}
        for item in rank_related(described, pool, limit=limit):
            if item.get("slug") in seen:
                continue
            picks.append(item)
            seen.add(item.get("slug"))
            if len(picks) >= limit:
                break
    if not picks:
        return ""
    page_city = described.get("city") or ""
    cards = "".join(related_card_html(item, page_city=page_city) for item in picks)
    section = (
        '<section class="related-trips" id="related-trips">'
        "<h2>Related trips</h2>"
        f'<div class="related-grid">{cards}</div>'
        "</section>"
    )
    # persist_assembly fills PAGE_TEMPLATE with str.format.
    return section.replace("{", "&#123;").replace("}", "&#125;")


def context_for(slug, document):
    title = ""
    location = ""
    created = ""
    try:
        index = load_index()
    except (OSError, ValueError):
        index = []
    if isinstance(index, list):
        for entry in index:
            if isinstance(entry, dict) and entry.get("slug") == slug:
                title = str(entry.get("title") or "").strip()
                location = str(entry.get("location") or "").strip()
                created = str(entry.get("created_at") or "").strip()
                break
    if not title:
        title = page_title_from_html(document)
    if not location:
        location = location_from_html(document)
    return describe_trip(slug, title, location, created_at=created)


def stops_from_html(document):
    match = re.search(r'<ol class="stops">(.*?)</ol>', document or "", re.S | re.I)
    if not match:
        return []
    labels = []
    for li in re.findall(r"<li\b[^>]*>(.*?)</li>", match.group(1), re.S | re.I):
        if "stop-thumb" in li:
            labels.append(None)
            continue
        link = re.search(r"<a\b[^>]*>(.*?)</a>", li, re.S | re.I)
        label = plain_text(link.group(1) if link else li)
        labels.append(label or None)
    return labels


def days_from_html(document):
    days = []
    for body in re.findall(r'<div class="day">(.*?)</div>', document or "", re.S | re.I):
        if "day-photo" in body:
            days.append(None)
            continue
        heading = re.search(r"<h3\b[^>]*>(.*?)</h3>", body, re.S | re.I)
        title = plain_text(heading.group(1) if heading else "")
        title = re.sub(r"^Day\s+\d+\s*:\s*", "", title, flags=re.I).strip()
        days.append(title or None)
    return days


def day_is_identifiable(title, city):
    text = " ".join(str(title or "").split())
    if len(text) < 6 or _GENERIC_DAY.match(text):
        return False
    if city and text.casefold() == city.casefold():
        return False
    return True


def needs_image_lookup(document):
    # Only the current marker is final. An older hero is replaced.
    if ENHANCED_MARKER in (document or ""):
        return False
    return True


def inject_hero(document, image, alt):
    figure = photo_figure(image, alt, "hero-photo")
    if not figure or 'class="hero-photo"' in document:
        return document
    document = _PAGE_ICON_RE.sub("\n", document, count=1)
    match = _TITLE_BLOCK_RE.search(document)
    if not match:
        needle = '<div class="container">'
        if needle in document:
            return document.replace(needle, needle + "\n" + figure, 1)
        return figure + document
    return document[:match.end()] + "\n" + figure + document[match.end():]


def inject_stop_images(document, labels, found):
    match = re.search(r'(<ol class="stops">)(.*?)(</ol>)', document, re.S | re.I)
    if not match:
        return document
    body = match.group(2)
    lis = list(re.finditer(r"<li\b[^>]*>.*?</li>", body, re.S | re.I))
    pieces = []
    cursor = 0
    for index, li in enumerate(lis):
        pieces.append(body[cursor:li.start()])
        image = found.get(f"stop:{index}")
        label = labels[index] if index < len(labels) else None
        if image and label and "stop-thumb" not in li.group(0):
            pieces.append(stop_li_html(label, image))
        else:
            pieces.append(li.group(0))
        cursor = li.end()
    pieces.append(body[cursor:])
    return document[:match.start(2)] + "".join(pieces) + document[match.end(2):]


def inject_day_images(document, titles, found):
    matches = list(re.finditer(r'<div class="day">.*?</div>', document, re.S | re.I))
    if not matches:
        return document
    pieces = []
    cursor = 0
    for index, match in enumerate(matches):
        pieces.append(document[cursor:match.start()])
        block = match.group(0)
        image = found.get(f"day:{index}")
        title = titles[index] if index < len(titles) else ""
        if image and title and "day-photo" not in block:
            figure = photo_figure(image, title, "day-photo")
            block = block.replace('<div class="day">', '<div class="day">' + figure, 1)
        pieces.append(block)
        cursor = match.end()
    pieces.append(document[cursor:])
    return "".join(pieces)


def with_json_ld_image(document, image_url):
    if not image_url:
        return document
    match = re.search(
        r'(<script type="application/ld\+json">)(.*?)(</script>)',
        document,
        re.S | re.I,
    )
    if not match:
        return document
    try:
        data = json.loads(match.group(2).strip().replace("<\\/", "</"))
    except ValueError:
        return document
    nodes = data.get("@graph") if isinstance(data, dict) else None
    if not isinstance(nodes, list):
        return document
    changed = False
    for node in nodes:
        if isinstance(node, dict) and node.get("@type") == "TouristTrip" and not node.get("image"):
            node["image"] = image_url
            changed = True
            break
    if not changed:
        return document
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return document[:match.start(2)] + payload + document[match.end(2):]


def inject_related(document, section):
    if not section or 'id="related-trips"' in document:
        return document
    document = _OLD_RELATED_RE.sub("\n", document, count=1)
    for needle in ('<div class="actions">', "<footer>", "<footer "):
        if needle in document:
            return document.replace(needle, section + "\n" + needle, 1)
    if "</body>" in document:
        return document.replace("</body>", section + "\n</body>", 1)
    return document + "\n" + section


async def inject_images(document, info):
    stops = stops_from_html(document)
    days = days_from_html(document)
    specs = []
    city = info.get("city") or ""
    for index, label in enumerate(stops):
        if label and sum(1 for key, _, _ in specs if str(key).startswith("stop:")) < 6:
            specs.append((f"stop:{index}", "", label))
    for index, title in enumerate(days):
        if not title or not day_is_identifiable(title, city):
            continue
        if sum(1 for key, _, _ in specs if str(key).startswith("day:")) >= 3:
            break
        if city and city.casefold() not in title.casefold():
            day_query = f"{title}, {city}"
        else:
            day_query = title
        specs.append((f"day:{index}", "", day_query))
    started = time.monotonic()
    hero = None
    if info.get("slug") and location_key(info):
        hero = await assign_hero_image(info, timeout=ENHANCE_TIMEOUT)
    used = set()
    if hero:
        hero_key = hero.get("file") or photo_file_key(hero.get("src"))
        if hero_key:
            used.add(hero_key)
        alt = info.get("city") or info.get("title") or "Destination"
        document = inject_hero(document, hero, alt)
        src = str(hero.get("src") or "")
        if src.startswith("https://") and _wiki_host(src):
            document = with_json_ld_image(document, src)
    remaining = ENHANCE_TIMEOUT - (time.monotonic() - started)
    found = {}
    if specs and remaining > 0.2:
        found = await resolve_images(specs, timeout=remaining)
    hero_key = ""
    if hero:
        hero_key = hero.get("file") or photo_file_key(hero.get("src"))
    for key, image in list(found.items()):
        file_key = image.get("file") or photo_file_key(image.get("src")) if isinstance(image, dict) else ""
        if file_key and hero_key and file_key == hero_key:
            found.pop(key, None)
    if any(found.get(f"stop:{index}") for index in range(len(stops))):
        document = inject_stop_images(document, stops, found)
    if any(found.get(f"day:{index}") for index in range(len(days))):
        document = inject_day_images(document, days, found)
    if "wikimedia.org" in document and 'href="https://thumb.wikimedia.org"' not in document:
        if "</head>" in document:
            document = document.replace(
                "</head>",
                '<link rel="preconnect" href="https://thumb.wikimedia.org" crossorigin>\n</head>',
                1,
            )
    return document


def strip_generic_heroes(document):
    """Drop destination-wide hero photos. Day photos and the written copy stay."""
    document = re.sub(r"\s*<figure class=\"hero-photo\">.*?</figure>", "", document or "", flags=re.S)
    document = re.sub(r"\s*<meta property=\"og:image\"[^>]*>", "", document, flags=re.I)
    document = re.sub(r"\s*<meta name=\"twitter:image\"[^>]*>", "", document, flags=re.I)
    document = document.replace('content="summary_large_image"', 'content="summary"')
    match = re.search(
        r'(<script type="application/ld\+json">)(.*?)(</script>)',
        document,
        re.S | re.I,
    )
    if not match:
        return document
    try:
        data = json.loads(match.group(2).strip().replace("<\\/", "</"))
    except ValueError:
        return document
    nodes = data.get("@graph") if isinstance(data, dict) else None
    if not isinstance(nodes, list):
        return document
    changed = False
    for node in nodes:
        if isinstance(node, dict) and node.get("@type") == "TouristTrip" and node.get("image"):
            node.pop("image", None)
            changed = True
    if not changed:
        return document
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return document[:match.start(2)] + payload + document[match.end(2):]


def strip_enhanced_media(document):
    """Remove a previous hero and related-trips pass so related cards can be rebuilt."""
    document = strip_generic_heroes(document)
    document = re.sub(
        r"\s*<section class=\"related-trips\" id=\"related-trips\">.*?</section>",
        "",
        document,
        flags=re.S,
    )
    document = document.replace(ENHANCED_MARKER, "")
    document = document.replace("<!-- ta-enhanced v2 -->", "")
    document = document.replace("<!-- ta-enhanced -->", "")
    return document


def _enhancement_done(document):
    return (
        ENHANCED_MARKER in (document or "")
        and 'id="related-trips"' in document
        and 'class="hero-photo"' not in document
    )


async def enhance_document(slug, document):
    """Strip generic city heroes and refresh related trips. Leave the written plan alone."""
    if _enhancement_done(document):
        return finish_served_page(slug, document)
    document = strip_enhanced_media(document)
    document = apply_tagline(document)
    info = context_for(slug, document)
    if 'id="related-trips"' not in document:
        section = related_section_html(
            slug,
            info.get("title") or "",
            info.get("location") or "",
        )
        document = inject_related(document, section)
    if ENHANCED_MARKER not in document:
        if "</body>" in document:
            document = document.replace("</body>", ENHANCED_MARKER + "\n</body>", 1)
        else:
            document += "\n" + ENHANCED_MARKER + "\n"
    return finish_served_page(slug, document)


async def prepare_served_page(slug, path):
    lock = _page_locks.get(slug)
    if lock is None:
        lock = asyncio.Lock()
        _page_locks[slug] = lock
    async with lock:
        stat = os.stat(path)
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = _page_mem.get(slug)
        if cached and cached.get("stamp") == stamp:
            return cached["html"]
        document = read_text(path)
        if _enhancement_done(document):
            document = finish_served_page(slug, document)
            _page_mem[slug] = {"stamp": stamp, "html": document}
            return document
        side = sidecar_path(slug)
        on_disk = _inside(path, PAGES_DIR)
        if (
            not on_disk
            and os.path.isfile(side)
            and os.stat(side).st_mtime_ns >= stat.st_mtime_ns
        ):
            side_html = read_text(side)
            if _enhancement_done(side_html):
                side_html = finish_served_page(slug, side_html)
                _page_mem[slug] = {"stamp": stamp, "html": side_html}
                return side_html
        try:
            updated = await enhance_document(slug, document)
        except Exception:
            log.warning("could not enhance %s", slug, exc_info=True)
            updated = apply_tagline(document)
            _page_mem[slug] = {"stamp": stamp, "html": updated}
            return updated
        if updated != document:
            try:
                if on_disk:
                    write_text_atomic(path, updated)
                    stat = os.stat(path)
                    stamp = (stat.st_mtime_ns, stat.st_size)
                else:
                    write_text_atomic(side, updated)
            except OSError:
                log.warning("could not store enhanced html for %s", slug, exc_info=True)
        _page_mem[slug] = {"stamp": stamp, "html": updated}
        return updated


@app.exception_handler(404)
async def not_found(request, exc):
    return HTMLResponse(render_not_found(), status_code=404)


def render_budget():
    """Seconds a page view may spend on uncached geocoding and Unsplash calls."""
    raw = (os.getenv("TRIP_RENDER_BUDGET") or "").strip()
    try:
        return max(0.0, float(raw)) if raw else 3.0
    except ValueError:
        return 3.0


async def render_curated(curated, name, budget):
    """Render a curated trip. Returns (html, skipped lookups).

    Inside ``budget`` seconds the geocoder and Unsplash may call out; after
    that they answer from cache only. Blocking work runs in a thread so one
    slow page never stalls the server.
    """
    location = str(curated.get("location") or "")
    with net_budget.window(budget) as window:
        records = route_records(curated, _clean_records(curated.get("map_places"), location))
        await attach_images(curated, records, slug=name)
        await attach_coordinates(curated, records)
        html_out = await asyncio.to_thread(build_trip_html, curated, records, name)
    return html_out, list(window.skipped)


_warm_tasks = {}


def schedule_warm(name):
    """Finish a page's skipped lookups in the background, once per slug at a time."""
    task = _warm_tasks.get(name)
    if task is not None and not task.done():
        return task
    task = asyncio.get_running_loop().create_task(_warm_curated(name))
    _warm_tasks[name] = task
    task.add_done_callback(lambda done, key=name: _warm_tasks.pop(key, None) if _warm_tasks.get(key) is done else None)
    return task


async def _warm_curated(name):
    curated = load_curated(name)
    if not curated:
        return
    try:
        await render_curated(curated, name, None)
    except Exception:
        log.warning("background warm-up failed for %s", name, exc_info=True)
        return


@app.get("/pages/{slug}")
async def serve_page(slug: str, request: Request):
    raw_path = request.url.path or ""
    target = desired_path(raw_path)
    query = request.url.query
    suffix = ("?" + query) if query else ""
    if target:
        return RedirectResponse(f"{target}{suffix}", status_code=301)
    name = slug[:-5] if slug.lower().endswith(".html") else slug
    name = name.lower()
    if _SLUG_RE.fullmatch(name) and is_gone(name):
        return HTMLResponse(render_not_found(), status_code=410, headers={"X-Robots-Tag": "noindex"})
    resolved = resolve_page_slug(name) if _SLUG_RE.fullmatch(name) else None
    if not resolved:
        return HTMLResponse(render_not_found(), status_code=404)
    if resolved != name:
        return RedirectResponse(f"/pages/{resolved}.html{suffix}", status_code=301)
    name = resolved
    disk = os.path.join(PAGES_DIR, name + ".html")
    if disk_page(name):
        try:
            html_out = await prepare_served_page(name, disk)
        except Exception:
            log.exception("serve enhance failed for %s", name)
            try:
                html_out = apply_tagline(read_text(disk))
            except OSError:
                return HTMLResponse(render_not_found(), status_code=404)
        return trip_page_response(
            html_out, name, private=disk_page_visibility(name) != trip_quality.PUBLIC
        )
    curated = load_curated(name)
    if curated:
        try:
            html_out, skipped = await render_curated(curated, name, render_budget())
            # Lookups skipped for the time budget finish in the background.
            # Ones skipped for the Unsplash hourly limit wait for a later view.
            if any(item != "unsplash-quota" for item in skipped):
                schedule_warm(name)
            return trip_page_response(html_out, name)
        except Exception:
            log.exception("curated render failed for %s", name)
    path = resolve_page_file(name)
    if not path:
        return HTMLResponse(render_not_found(), status_code=404)
    try:
        html_out = await prepare_served_page(name, path)
    except Exception:
        log.exception("serve enhance failed for %s", name)
        try:
            html_out = apply_tagline(read_text(path))
        except OSError:
            return HTMLResponse(render_not_found(), status_code=404)
    return trip_page_response(html_out, name)
