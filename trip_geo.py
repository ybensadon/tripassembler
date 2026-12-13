"""Coordinates, walk estimates, golden hour, and geocoding for a trip page.

Walk times are straight-line haversine distance times 1.3, at 4.8 km/h.
``LegEstimator.measure`` is the only place that knows that. A routing
service can replace the method later; callers only read ``label``.

``Geocoder.locate_many`` is the only place that turns a name into
coordinates. ``NominatimGeocoder`` is the current implementation.
A paid geocoder can replace it; callers only read ``(lat, lng)`` or None.
"""

import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from datetime import date, datetime
from urllib.parse import urlencode

import httpx

import net_budget


WALK_DETOUR = 1.3
WALK_KMH = 4.8
# Shorter than this and the two stops are the same place.
MIN_LEG_KM = 0.05
# Above an hour, do not call the gap a walk.
WALK_MAX_MINUTES = 60


def lat_lng(obj):
    """(lat, lng) from a dict, or None when the values are missing or absurd."""
    if not isinstance(obj, dict):
        return None
    lat = obj.get("lat", obj.get("latitude"))
    lng = obj.get("lng", obj.get("lon", obj.get("longitude")))
    coords = obj.get("coordinates")
    if isinstance(coords, dict):
        if lat is None:
            lat = coords.get("lat", coords.get("latitude"))
        if lng is None:
            lng = coords.get("lng", coords.get("lon", coords.get("longitude")))
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(lat) or not math.isfinite(lng):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    if lat == 0.0 and lng == 0.0:
        return None
    return (lat, lng)


def haversine_km(origin, dest):
    """Great-circle kilometers between two (lat, lng) pairs."""
    radius = 6371.0
    lat1, lon1 = math.radians(origin[0]), math.radians(origin[1])
    lat2, lon2 = math.radians(dest[0]), math.radians(dest[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    half = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(half)))


def _km_text(km):
    if km < 10:
        return f"{km:.1f}"
    return str(int(round(km)))


class LegEstimator:
    """Approximate leg between two coordinates.

    ``measure`` returns None when either point is missing or the places are
    effectively the same. The label is always marked approximate.
    """

    source = "haversine"

    def measure(self, origin, dest):
        if not origin or not dest:
            return None
        adjusted = haversine_km(origin, dest) * WALK_DETOUR
        if adjusted < MIN_LEG_KM:
            return None
        minutes = max(1, int(round(adjusted / WALK_KMH * 60)))
        shown = _km_text(adjusted)
        if minutes <= WALK_MAX_MINUTES:
            label = f"~{minutes} min walk · {shown} km"
        else:
            label = f"~{shown} km apart"
        return {
            "km": round(adjusted, 2),
            "minutes": minutes,
            "label": label,
            "approximate": True,
            "source": self.source,
        }


def timezone_offset_hours(lng):
    """Whole-hour offset from longitude. No timezone database and no DST."""
    try:
        lng = float(lng)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(lng):
        return None
    return int(round(lng / 15.0))


def _solar_hour_angle(lat, lng, when, altitude_deg):
    """Local hour (0-24) when the sun is at ``altitude_deg`` in the afternoon.

    NOAA approximation. None when the sun does not reach that altitude.
    """
    n = when.timetuple().tm_yday
    lng_hour = lng / 15.0
    t = n + ((18.0 - lng_hour) / 24.0)
    mean = math.radians((0.9856 * t) - 3.289)
    ecliptic = math.degrees(mean) + (1.916 * math.sin(mean)) + (0.020 * math.sin(2 * mean)) + 282.634
    ecliptic %= 360.0
    right = math.degrees(math.atan(0.91764 * math.tan(math.radians(ecliptic))))
    right = (right + (math.floor(ecliptic / 90.0) * 90.0 - math.floor(right / 90.0) * 90.0)) % 360.0
    right_hours = right / 15.0
    sin_dec = 0.39782 * math.sin(math.radians(ecliptic))
    cos_dec = math.cos(math.asin(max(-1.0, min(1.0, sin_dec))))
    zenith = 90.0 - altitude_deg
    lat_r = math.radians(lat)
    cos_h = (math.cos(math.radians(zenith)) - sin_dec * math.sin(lat_r)) / (cos_dec * math.cos(lat_r))
    if cos_h > 1 or cos_h < -1:
        return None
    hour_angle = math.degrees(math.acos(max(-1.0, min(1.0, cos_h)))) / 15.0
    universal = (hour_angle + right_hours - (0.06571 * t) - 6.622 - lng_hour) % 24.0
    offset = timezone_offset_hours(lng)
    if offset is None:
        return None
    return (universal + offset) % 24.0


def _clock(hour):
    hours = int(hour)
    minutes = int(round((hour - hours) * 60))
    if minutes == 60:
        hours = (hours + 1) % 24
        minutes = 0
    suffix = "AM" if hours < 12 else "PM"
    hour12 = hours % 12 or 12
    return f"{hour12}:{minutes:02d} {suffix}"


def golden_hour_label(lat, lng, when):
    """Afternoon golden hour, when the sun is about 6° up. None without a date.

    Example: ``Golden hour 4:06 PM``. The clock uses the longitude offset.
    """
    if not isinstance(when, date):
        return None
    try:
        lat = float(lat)
        lng = float(lng)
    except (TypeError, ValueError):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    local = _solar_hour_angle(lat, lng, when, 6.0)
    if local is None:
        return None
    return f"Golden hour {_clock(local)}"


_ISO_DATE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")


def parse_date(value):
    """A real calendar date, or None. A month name alone is not a date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    match = _ISO_DATE.search(str(value or ""))
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def trip_date(assembly):
    """The trip's own date when one was stored. Never a guessed month."""
    if not isinstance(assembly, dict):
        return None
    for key in ("start_date", "date", "trip_date"):
        found = parse_date(assembly.get(key))
        if found:
            return found
    when = assembly.get("when")
    if isinstance(when, dict):
        for key in ("start", "date", "from"):
            found = parse_date(when.get(key))
            if found:
                return found
        return None
    return parse_date(when)


# A stop that is the hotel, not a sight. These are not sent to the geocoder.
_GENERIC_HOTEL = re.compile(
    r"(?i)(\bback to( the)? hotel\b|\b(the|your) hotel\b|\bdinner (at|in) the hotel\b|"
    r"\bhotel again\b|\bin the hotel\b|\bhotel garden\b|^transfer\b|^return\b)"
)


def is_generic_hotel_stop(name, text=""):
    """True for 'Back to the hotel' and the same kind of line. Not for a named sight."""
    blob = " ".join(f"{name or ''} {text or ''}".split())
    if not blob:
        return False
    return _GENERIC_HOTEL.search(blob) is not None


_COUNTRY_CODES = {
    "japan": "jp",
    "portugal": "pt",
    "france": "fr",
    "iceland": "is",
    "italy": "it",
    "spain": "es",
    "greece": "gr",
    "croatia": "hr",
    "netherlands": "nl",
    "united kingdom": "gb",
    "uk": "gb",
    "england": "gb",
    "ireland": "ie",
    "germany": "de",
    "austria": "at",
    "switzerland": "ch",
    "czech republic": "cz",
    "czechia": "cz",
    "hungary": "hu",
    "poland": "pl",
    "turkey": "tr",
    "morocco": "ma",
    "egypt": "eg",
    "south africa": "za",
    "thailand": "th",
    "vietnam": "vn",
    "indonesia": "id",
    "singapore": "sg",
    "malaysia": "my",
    "maldives": "mv",
    "india": "in",
    "united arab emirates": "ae",
    "uae": "ae",
    "mexico": "mx",
    "canada": "ca",
    "united states": "us",
    "usa": "us",
    "australia": "au",
    "new zealand": "nz",
    "brazil": "br",
    "argentina": "ar",
    "peru": "pe",
    "chile": "cl",
    "jordan": "jo",
    "israel": "il",
}


def country_code(location):
    """ISO country from 'City, Country', or '' when we do not know the code."""
    parts = [part.strip() for part in str(location or "").split(",") if part.strip()]
    if not parts:
        return ""
    return _COUNTRY_CODES.get(parts[-1].casefold(), "")


# --- Country check for map pins -------------------------------------------------
# Wikipedia coordinates are looked up by article title alone, so a bare name
# such as "Palermo" or "Little Venice" can land in another country (Sicily,
# London). Each country's outline is reduced to the bounding boxes of its
# polygons (country_boxes.json, from Natural Earth / geo-countries). A pin
# outside every box of every country the trip names is dropped from the map.
_BOX_PAD = 0.15  # degrees, about 15 km, for coastal pins and simplified outlines
_country_boxes = None


def country_boxes():
    global _country_boxes
    if _country_boxes is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "country_boxes.json")
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        _country_boxes = data if isinstance(data, dict) else {}
    return _country_boxes


def countries_in(*texts):
    """ISO codes of known countries named anywhere in the given labels."""
    found = set()
    for text in texts:
        for part in re.split(r"[,;/()|]", str(text or "")):
            code = _COUNTRY_CODES.get(part.strip().casefold())
            if code:
                found.add(code)
    return found


def trip_countries(assembly, records=None):
    texts = []
    if isinstance(assembly, dict):
        texts.append(assembly.get("location"))
    for record in records or []:
        if isinstance(record, dict):
            texts.append(record.get("label"))
    return {code for code in countries_in(*texts) if code in country_boxes()}


def _bias_codes(bias):
    code = str((bias or {}).get("country") or "").strip().lower()
    return {code} if code else set()


def in_countries(pair, codes):
    """True when (lat, lng) is inside a box of one of the countries, or when
    there is nothing to check against."""
    if not pair or not codes:
        return True
    lat, lng = pair
    boxes = country_boxes()
    checked = False
    for code in codes:
        for box in boxes.get(code) or []:
            checked = True
            south, north, west, east = box
            if south - _BOX_PAD <= lat <= north + _BOX_PAD and west - _BOX_PAD <= lng <= east + _BOX_PAD:
                return True
    return not checked


def bias_for(assembly):
    """Country and a loose viewbox so a geocoder prefers this destination."""
    location = ""
    pair = None
    if isinstance(assembly, dict):
        location = " ".join(str(assembly.get("location") or "").split())
        pair = lat_lng(assembly)
    bias = {"location": location, "country": country_code(location)}
    if pair:
        lat, lng = pair
        bias["viewbox"] = (lng - 0.55, lat + 0.4, lng + 0.55, lat - 0.4)
    return bias


class Geocoder:
    """Turn place names into coordinates.

    ``locate_many`` maps each query to ``(lat, lng)`` or None.
    Replace the active geocoder to use a paid service. Callers do not
    care which one ran.
    """

    source = "none"

    def locate_many(self, queries, bias=None):
        return {query: None for query in queries or []}


class NullGeocoder(Geocoder):
    """No network. Used by tests and when geocoding is turned off."""


NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
NOMINATIM_UA = "TripAssembler/1.0 (https://www.tripassembler.com; map geocoding)"


def geocode_db_path():
    override = (os.getenv("GEOCODE_CACHE") or "").strip()
    if override:
        return override
    pages = (os.getenv("PAGES_DIR") or "").strip()
    if pages:
        return os.path.join(pages, "geocode_cache.sqlite")
    return os.path.join("/tmp", "tripassembler_geocode.sqlite")


def _nominatim_fetch(params):
    url = NOMINATIM_URL + "?" + urlencode(params)
    with httpx.Client(timeout=httpx.Timeout(5.0, connect=3.0)) as client:
        response = client.get(url, headers={
            "User-Agent": NOMINATIM_UA,
            "Accept": "application/json",
        })
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


_FAILED = object()
_log = logging.getLogger("tripassembler.geo")


class NominatimGeocoder(Geocoder):
    """OpenStreetMap Nominatim. At most one request a second, cached forever.

    Negative lookups are cached too, so a curated page does not ask again
    on the next view. ``fetch`` is the HTTP call; tests replace it.
    """

    source = "nominatim"
    min_interval = 1.0
    pause_after_failure = 300.0

    def __init__(self, fetch=None):
        self._fetch = fetch or _nominatim_fetch
        self._lock = threading.Lock()
        self._next_at = 0.0
        self._paused_until = 0.0

    def _connect(self):
        path = geocode_db_path()
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        conn = sqlite3.connect(path, timeout=10)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS geocodes ("
            "query TEXT PRIMARY KEY, lat REAL, lng REAL, found INTEGER NOT NULL)"
        )
        return conn

    def _cached(self, query):
        try:
            with self._lock:
                conn = self._connect()
                try:
                    row = conn.execute(
                        "SELECT lat, lng, found FROM geocodes WHERE query = ?",
                        (query,),
                    ).fetchone()
                finally:
                    conn.close()
        except sqlite3.Error:
            return None, False
        if row is None:
            return None, False
        lat, lng, found = row
        if not found:
            return None, True
        pair = lat_lng({"lat": lat, "lng": lng})
        return pair, True

    def _store(self, query, pair):
        try:
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute(
                        "INSERT INTO geocodes (query, lat, lng, found) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT(query) DO UPDATE SET lat = excluded.lat, "
                        "lng = excluded.lng, found = excluded.found",
                        (query, pair[0] if pair else None, pair[1] if pair else None, 1 if pair else 0),
                    )
                    conn.commit()
                finally:
                    conn.close()
        except sqlite3.Error:
            return

    def _failed(self, reason):
        """Pause lookups for a while and log one line. Nothing is cached."""
        self._paused_until = time.monotonic() + self.pause_after_failure
        _log.warning(
            "Nominatim lookup failed (%s); not cached, pausing geocoding %d min.",
            reason, int(self.pause_after_failure // 60),
        )
        return _FAILED

    def _pace(self):
        with self._lock:
            now = time.monotonic()
            wait = self._next_at - now
            if wait > 0:
                time.sleep(wait)
            self._next_at = time.monotonic() + self.min_interval

    def _search(self, query, bias):
        params = {"q": query, "format": "jsonv2", "limit": "1"}
        bias = bias or {}
        country = bias.get("country") or ""
        if country:
            params["countrycodes"] = country
        viewbox = bias.get("viewbox")
        if viewbox and len(viewbox) == 4:
            min_lon, max_lat, max_lon, min_lat = viewbox
            params["viewbox"] = f"{min_lon},{max_lat},{max_lon},{min_lat}"
            params["bounded"] = "0"
        if time.monotonic() < self._paused_until:
            return _FAILED
        self._pace()
        try:
            data = self._fetch(params)
        except Exception as exc:
            # Timeouts and refusals are not "no such place"; do not cache them.
            return self._failed(type(exc).__name__)
        if data is None:
            return self._failed("refused")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            return None
        return lat_lng({"lat": data[0].get("lat"), "lng": data[0].get("lon")})

    def locate_many(self, queries, bias=None):
        found = {}
        codes = _bias_codes(bias)
        for query in queries or []:
            text = " ".join(str(query or "").split())
            if not text:
                continue
            key = text.casefold()
            cached, hit = self._cached(key)
            # A stored hit outside the requested country is ignored. "Palermo"
            # cached as Sicily must not pin a Buenos Aires lookup.
            if hit and cached and not in_countries(cached, codes):
                hit = False
            if hit:
                found[text] = cached
                continue
            # Each lookup waits up to a second for the rate limit. Past the
            # page's time budget, leave it for the background warm-up.
            if not net_budget.allowed(self.min_interval):
                net_budget.skip("geocode")
                found[text] = None
                continue
            pair = self._search(text, bias)
            if pair is _FAILED:
                found[text] = None
                continue
            if pair and not in_countries(pair, codes):
                pair = None
            self._store(key, pair)
            found[text] = pair
        return found


_geocoder = NominatimGeocoder()


def active_geocoder():
    return _geocoder


def use_geocoder(geocoder):
    """Swap the process-wide geocoder. Tests pass a NullGeocoder."""
    global _geocoder
    _geocoder = geocoder if geocoder is not None else NullGeocoder()
