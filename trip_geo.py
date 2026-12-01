"""Coordinates, walk estimates, and golden hour for a trip page.

Walk times are straight-line haversine distance times 1.3, at 4.8 km/h.
``LegEstimator.measure`` is the only place that knows that. A routing
service can replace the method later; callers only read ``label``.

There is no geocoding client in this module. Coordinates come from the
trip data, or from whatever the caller already resolved.
"""

import math
import re
from datetime import date, datetime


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
