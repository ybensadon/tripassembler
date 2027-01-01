"""Photos for a trip page.

Unsplash is used for city and area images when ``UNSPLASH_ACCESS_KEY`` is
set. Results are cached in SQLite. The download ping fires once per photo,
the first time it is placed on a page.

Curated city photos (city_guides.PHOTOS) are hotlinked images.unsplash.com
URLs picked by hand. ``curated_photo`` turns one into the same photo dict.
When the key is set, each pick is looked up once by its 11-character
Unsplash id (``GET /photos/:id``). The ``download_location`` is cached
permanently and ``trigger_download`` pings it once. Failures are not
cached. Both calls respect the hourly limit and the render budget, and
finish in the background warm-up if a page view skips them.

A search that fails (non-200, timeout, bad JSON) is never cached. It logs
one warning line, without the key, and pauses searches for a while so a
rate-limited demo key is not hammered. Only a real empty result is cached
as a miss, for 24 hours.

``venue_photo`` is the hook for a later Google Places venue photo. It
returns None until that provider exists.

When the key is missing, or a photo is empty, tiny, or failed, callers
should use a good existing image or a card with no photo.
"""

import json
import logging
import os
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

import net_budget


MIN_PHOTO_WIDTH = 400
UTM_QUERY = "utm_source=tripassembler&utm_medium=referral"
_CACHE_TTL = 7 * 24 * 3600
_MISS_TTL = 24 * 3600
# Bump when cached rows written by older code must be ignored. v1 rows
# include misses that were really failed calls.
_CACHE_VERSION = "v2:"
# Pause after a failed call. A 401 means the key is wrong; 403/429 is the
# hourly rate limit, which resets on the hour.
_PAUSE_AUTH = 3600
_PAUSE_RATE = 15 * 60
_PAUSE_OTHER = 5 * 60
_lock = threading.Lock()
_state = {"paused_until": 0.0, "pinged": set(), "announced": False, "calls": [], "remaining": None}
# Searches for timeline stops keep this many API calls of the hourly limit
# free, so city heroes and download pings still fit.
STOP_RESERVE = 15


def hourly_limit():
    raw = (os.getenv("UNSPLASH_HOURLY_LIMIT") or "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else 50


def _count_call():
    now = time.time()
    _state["calls"] = [stamp for stamp in _state["calls"] if now - stamp < 3600] + [now]


def calls_left():
    """API calls left this hour: our own count, or Unsplash's header when lower."""
    now = time.time()
    used = len([stamp for stamp in _state["calls"] if now - stamp < 3600])
    left = hourly_limit() - used
    reported = _state.get("remaining")
    if reported and now - reported[1] < 3600:
        left = min(left, reported[0])
    return left
log = logging.getLogger("tripassembler.photos")
_UA = "TripAssembler/1.0 (+https://www.tripassembler.com)"


class UnsplashError(Exception):
    def __init__(self, status, remaining=""):
        super().__init__(f"status {status}")
        self.status = int(status or 0)
        self.remaining = str(remaining or "")


# Tests replace these. Production uses httpx and never logs the key.
def _get_json(url, headers):
    headers = dict(headers or {})
    headers.setdefault("User-Agent", _UA)
    with httpx.Client(timeout=httpx.Timeout(6.0, connect=3.0)) as client:
        response = client.get(url, headers=headers)
        _note_remaining(response)
        if response.status_code != 200:
            raise UnsplashError(response.status_code, response.headers.get("X-Ratelimit-Remaining"))
        return response.json()


def _note_remaining(response):
    value = str(response.headers.get("X-Ratelimit-Remaining") or "").strip()
    if value.isdigit():
        _state["remaining"] = (int(value), time.time())


def _download_fn(url):
    with httpx.Client(timeout=httpx.Timeout(4.0, connect=2.0)) as client:
        response = client.get(url, headers={"User-Agent": _UA, "Accept-Version": "v1"})
        _note_remaining(response)
        if response.status_code >= 400:
            raise UnsplashError(response.status_code, response.headers.get("X-Ratelimit-Remaining"))
        return True


def _announce(key):
    """One line per process saying whether Unsplash is on. Never the key."""
    if _state["announced"]:
        return
    _state["announced"] = True
    if key:
        log.warning("Unsplash: UNSPLASH_ACCESS_KEY is set; searching for trip photos.")
    else:
        log.warning("Unsplash: UNSPLASH_ACCESS_KEY is not set; using curated and existing photos only.")


def paused():
    return time.time() < _state["paused_until"]


def _fail(reason, query, status=0, remaining=""):
    """Log one warning line and pause searches. The key never appears."""
    if status == 401:
        pause = _PAUSE_AUTH
    elif status in (403, 429):
        pause = _PAUSE_RATE
    else:
        pause = _PAUSE_OTHER
    _state["paused_until"] = time.time() + pause
    extra = f", rate limit remaining {remaining}" if remaining else ""
    log.warning(
        "Unsplash search failed (%s%s) for %r; not cached, pausing searches %d min.",
        reason, extra, query, pause // 60,
    )


def access_key():
    return (os.getenv("UNSPLASH_ACCESS_KEY") or "").strip()


def cache_path():
    override = (os.getenv("UNSPLASH_CACHE") or "").strip()
    if override:
        return override
    pages = (os.getenv("PAGES_DIR") or "").strip()
    if pages and os.path.isdir(pages):
        return os.path.join(pages, "unsplash_cache.sqlite")
    parent = os.path.dirname(pages) if pages else ""
    if parent and os.path.isdir(parent):
        return os.path.join(parent, "unsplash_cache.sqlite")
    return os.path.join("/tmp", "tripassembler_unsplash.sqlite")


def _connect():
    path = cache_path()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS photos ("
        "query TEXT PRIMARY KEY, payload TEXT NOT NULL, stored_at REAL NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS pings ("
        "photo TEXT PRIMARY KEY, pinged_at REAL NOT NULL)"
    )
    return conn


def _pinged(photo_key):
    if photo_key in _state["pinged"]:
        return True
    try:
        with _lock:
            conn = _connect()
            try:
                row = conn.execute("SELECT 1 FROM pings WHERE photo = ?", (photo_key,)).fetchone()
            finally:
                conn.close()
    except sqlite3.Error:
        return False
    if row:
        _state["pinged"].add(photo_key)
    return bool(row)


def _mark_pinged(photo_key):
    _state["pinged"].add(photo_key)
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO pings (photo, pinged_at) VALUES (?, ?)",
                    (photo_key, time.time()),
                )
                conn.commit()
            finally:
                conn.close()
    except sqlite3.Error:
        return


def _cache_get(query, ttl=_CACHE_TTL):
    """Return (payload, hit). ``ttl`` is None for a payload that never expires.

    Misses still expire after ``_MISS_TTL``. Failures are not stored here.
    """
    try:
        with _lock:
            conn = _connect()
            try:
                row = conn.execute(
                    "SELECT payload, stored_at FROM photos WHERE query = ?", (query,)
                ).fetchone()
            finally:
                conn.close()
    except sqlite3.Error:
        return None, False
    if not row:
        return None, False
    payload, stored = row
    age = time.time() - float(stored)
    missed = payload == "null"
    if missed:
        if age > _MISS_TTL:
            return None, False
        return None, True
    if ttl is not None and age > ttl:
        return None, False
    try:
        data = json.loads(payload)
    except ValueError:
        return None, False
    return data if isinstance(data, dict) else None, True


def _cache_put(query, photo):
    payload = json.dumps(photo) if photo else "null"
    try:
        with _lock:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT INTO photos (query, payload, stored_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(query) DO UPDATE SET payload = excluded.payload, stored_at = excluded.stored_at",
                    (query, payload, time.time()),
                )
                conn.commit()
            finally:
                conn.close()
    except sqlite3.Error:
        return


def _width_in_url(src):
    text = str(src or "")
    match = re.search(r"/(\d{2,4})px-", text)
    if match:
        return int(match.group(1))
    parsed = urlparse(text)
    for key, value in parse_qsl(parsed.query):
        if key in {"w", "width"} and value.isdigit():
            return int(value)
    return 0


def declared_width(image):
    """Smaller of the stored width and a size baked into the URL."""
    if not isinstance(image, dict):
        return 0
    try:
        width = int(image.get("width") or 0)
    except (TypeError, ValueError):
        width = 0
    hinted = _width_in_url(image.get("src"))
    if width and hinted:
        return min(width, hinted)
    return width or hinted


_CDN_PATH = re.compile(r"/photo-\d{10,}-[0-9a-f]{6,}")
_PHOTO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def usable_photo(image):
    """True when this image is safe to put in an img tag.

    Empty sources and thumbnails under 400px are rejected. Unsplash hotlinks
    must come from images.unsplash.com and either keep the ixid the API
    returned or be a plain CDN photo path (/photo-<id>), which is how the
    hand-picked city photos are hotlinked.
    """
    if not isinstance(image, dict):
        return False
    src = str(image.get("src") or "").strip()
    if not (src.startswith("https://") or src.startswith("http://")):
        return False
    if src.startswith("http://"):
        return False
    host = (urlparse(src).hostname or "").lower()
    if host == "images.unsplash.com":
        if "ixid=" not in src and not _CDN_PATH.fullmatch(urlparse(src).path or ""):
            return False
    width = declared_width(image)
    if width and width < MIN_PHOTO_WIDTH:
        return False
    if not width and host != "images.unsplash.com":
        return False
    return True


def with_utm(url):
    url = str(url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key not in {"utm_source", "utm_medium"}]
    query.append(("utm_source", "tripassembler"))
    query.append(("utm_medium", "referral"))
    return urlunparse(parsed._replace(query=urlencode(query)))


def hotlink(raw, width=1600, height=0):
    """API raw URL plus size params. The ixid from Unsplash is kept."""
    raw = str(raw or "").strip()
    if "images.unsplash.com" not in raw or "ixid=" not in raw:
        return ""
    parsed = urlparse(raw)
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)]
    have = {key for key, _value in query}
    extra = []
    if "fm" not in have and "auto" not in have:
        extra.append(("fm", "avif"))
    if "fit" not in have:
        extra.append(("fit", "crop"))
    if "q" not in have:
        extra.append(("q", "65"))
    if "w" not in have and width:
        extra.append(("w", str(int(width))))
    if height and "h" not in have:
        extra.append(("h", str(int(height))))
    return urlunparse(parsed._replace(query=urlencode(query + extra)))


def _photo_from_result(item):
    if not isinstance(item, dict):
        return None
    urls = item.get("urls") if isinstance(item.get("urls"), dict) else {}
    user = item.get("user") if isinstance(item.get("user"), dict) else {}
    links = item.get("links") if isinstance(item.get("links"), dict) else {}
    user_links = user.get("links") if isinstance(user.get("links"), dict) else {}
    src = hotlink(urls.get("raw") or "", width=1600)
    if not src:
        return None
    try:
        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)
    except (TypeError, ValueError):
        width, height = 0, 0
    if width and width < MIN_PHOTO_WIDTH:
        return None
    name = " ".join(str(user.get("name") or "").split())
    if not name:
        return None
    photo = {
        "provider": "unsplash",
        "src": src,
        "width": width or 1600,
        "height": height or 1067,
        "alt": " ".join(str(item.get("alt_description") or item.get("description") or "").split()),
        "photographer": name,
        "photographer_url": with_utm(user_links.get("html") or ""),
        "unsplash_url": with_utm("https://unsplash.com/"),
        "download_location": str(links.get("download_location") or "").strip(),
        "photo_id": str(item.get("id") or "").strip(),
    }
    if not usable_photo(photo):
        return None
    return photo


def search_photo(query, reserve=0):
    """One landscape photo for a city or area, or None.

    Results and real empty results are cached so a page of stops stays
    inside the demo rate limit. Failed calls are not cached. Returns None
    immediately when the key is unset, searches are paused, the page's
    network budget is spent, or fewer than ``reserve`` API calls are left
    this hour. Skipped searches are retried on a later render.
    """
    key = access_key()
    _announce(key)
    text = " ".join(str(query or "").split())
    if not key or len(text) < 2:
        return None
    cache_key = _CACHE_VERSION + text.casefold()
    cached, hit = _cache_get(cache_key)
    if hit:
        return cached
    if paused():
        return None
    if calls_left() <= reserve:
        net_budget.skip("unsplash-quota")
        return None
    if not net_budget.allowed(0.5):
        net_budget.skip("unsplash")
        return None
    url = "https://api.unsplash.com/search/photos?" + urlencode({
        "query": text,
        "per_page": "1",
        "orientation": "landscape",
        "content_filter": "high",
    })
    _count_call()
    try:
        data = _get_json(url, {
            "Authorization": f"Client-ID {key}",
            "Accept-Version": "v1",
        })
    except UnsplashError as exc:
        _fail(f"HTTP {exc.status}", text, exc.status, exc.remaining)
        return None
    except Exception as exc:
        _fail(type(exc).__name__, text)
        return None
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        _fail("unexpected response", text)
        return None
    photo = None
    results = data["results"]
    if results:
        photo = _photo_from_result(results[0])
    _cache_put(cache_key, photo)
    return photo


def photo_id_from_page(page):
    """The 11-character Unsplash id at the end of a photo page URL, or ""."""
    text = str(page or "").rstrip("/")
    if not text.startswith("https://unsplash.com/photos/"):
        return ""
    tail = text.rsplit("/", 1)[-1]
    return tail[-11:] if len(tail) >= 11 and _PHOTO_ID.fullmatch(tail[-11:]) else ""


def lookup_download_location(photo_id):
    """Cached ``download_location`` for a known Unsplash photo id, or "".

    A successful lookup is stored permanently in the versioned cache, so
    each photo is fetched at most once. Failures are not cached and are
    retried after the usual pause. Respects the hourly limit, the pause,
    and ``net_budget``; skipped lookups finish on a later render or in
    the background warm-up.
    """
    photo_id = str(photo_id or "").strip()
    if not photo_id or not _PHOTO_ID.fullmatch(photo_id):
        return ""
    key = access_key()
    _announce(key)
    if not key:
        return ""
    cache_key = _CACHE_VERSION + "id:" + photo_id
    cached, hit = _cache_get(cache_key, ttl=None)
    if hit:
        if not cached:
            return ""
        location = str(cached.get("download_location") or "").strip()
        return location if location.startswith("https://api.unsplash.com/") else ""
    if paused():
        return ""
    if calls_left() <= 0:
        net_budget.skip("unsplash-quota")
        return ""
    if not net_budget.allowed(0.5):
        net_budget.skip("unsplash")
        return ""
    url = "https://api.unsplash.com/photos/" + photo_id
    _count_call()
    try:
        data = _get_json(url, {
            "Authorization": f"Client-ID {key}",
            "Accept-Version": "v1",
        })
    except UnsplashError as exc:
        _fail(f"HTTP {exc.status}", f"photo {photo_id}", exc.status, exc.remaining)
        return ""
    except Exception as exc:
        _fail(type(exc).__name__, f"photo {photo_id}")
        return ""
    links = data.get("links") if isinstance(data, dict) else None
    location = ""
    if isinstance(links, dict):
        location = str(links.get("download_location") or "").strip()
    if location.startswith("https://api.unsplash.com/"):
        _cache_put(cache_key, {"download_location": location, "photo_id": photo_id})
        return location
    if isinstance(data, dict):
        # The photo existed but had no usable download_location. Remember
        # the miss for a day; do not pause other Unsplash calls.
        _cache_put(cache_key, None)
        return ""
    _fail("unexpected response", f"photo {photo_id}")
    return ""


def curated_photo(item, src, photographer_url, unsplash_url):
    """Photo dict for a hand-picked city photo from city_guides.PHOTOS.

    ``src`` is the hotlinked images.unsplash.com URL, kept as-is so the
    chosen crop stays in place. When the key is set, the 11-character
    id from ``item['page']`` is looked up so ``trigger_download`` can
    ping the official ``download_location``.
    """
    if not isinstance(item, dict) or not src:
        return None
    name = " ".join(str(item.get("name") or "").split())
    if not name:
        return None
    photo_id = photo_id_from_page(item.get("page"))
    photo = {
        "provider": "unsplash",
        "curated": True,
        "src": src,
        "width": 1600,
        "height": 1067,
        "alt": " ".join(str(item.get("alt") or "").split()),
        "photographer": name,
        "photographer_url": with_utm(photographer_url),
        "unsplash_url": with_utm(unsplash_url or "https://unsplash.com/"),
        "download_location": lookup_download_location(photo_id) if photo_id else "",
        "photo_id": photo_id,
    }
    return photo if usable_photo(photo) else None


def trigger_download(photo):
    """Ping Unsplash download_location once per photo.

    The photo is "used" when it is first placed on a page; later views are
    counted by the hotlink itself. Pinging on every render would spend the
    hourly API limit. Failures do not affect the page and are retried on a
    later render.
    """
    if not isinstance(photo, dict) or photo.get("provider") != "unsplash":
        return False
    location = str(photo.get("download_location") or "").strip()
    key = access_key()
    if not location or not key:
        return False
    if not location.startswith("https://api.unsplash.com/"):
        return False
    photo_key = str(photo.get("photo_id") or "").strip() or location
    if _pinged(photo_key) or paused() or calls_left() <= 0:
        return False
    if not net_budget.allowed(0.5):
        net_budget.skip("unsplash-ping")
        return False
    joiner = "&" if "?" in location else "?"
    url = location + joiner + urlencode({"client_id": key})
    _count_call()
    try:
        ok = bool(_download_fn(url))
    except UnsplashError as exc:
        if exc.status in (401, 403, 429):
            _state["paused_until"] = time.time() + (_PAUSE_AUTH if exc.status == 401 else _PAUSE_RATE)
        extra = f", rate limit remaining {exc.remaining}" if exc.remaining else ""
        log.warning("Unsplash download ping failed (HTTP %s%s) for photo %s.", exc.status, extra, photo_key)
        return False
    except Exception as exc:
        log.warning("Unsplash download ping failed (%s) for photo %s.", type(exc).__name__, photo_key)
        return False
    if ok:
        _mark_pinged(photo_key)
    else:
        log.warning("Unsplash download ping was refused for photo %s.", photo_key)
    return ok


# Hand-picked city photos are shown on the homepage, city guides, and trip
# cards, not only as a trip hero. Each one is "used" the first time a page
# shows it, so those pages queue it here. A single background thread looks up
# the download_location (cached) and pings it once, inside the hourly limit,
# so a page view never waits on Unsplash. Tests switch the thread off.
BACKGROUND_TRACKING = True
_track = {"pending": {}, "skip": set(), "running": False}
_track_lock = threading.Lock()


def track_display(item):
    """Queue the one-time download ping for a curated city photo that a page shows."""
    if not BACKGROUND_TRACKING or not isinstance(item, dict) or not access_key():
        return False
    photo_id = photo_id_from_page(item.get("page"))
    if not photo_id or photo_id in _state["pinged"] or photo_id in _track["skip"]:
        return False
    if paused() or calls_left() <= STOP_RESERVE:
        return False
    with _track_lock:
        _track["pending"][photo_id] = item
        if _track["running"]:
            return True
        _track["running"] = True
    try:
        threading.Thread(target=_track_worker, name="unsplash-download-pings", daemon=True).start()
    except RuntimeError:
        with _track_lock:
            _track["running"] = False
        return False
    return True


def _track_worker():
    try:
        drain_tracking()
    except Exception as exc:
        log.warning("Unsplash download tracking stopped (%s).", type(exc).__name__)
    finally:
        with _track_lock:
            _track["running"] = False


def drain_tracking():
    """Ping every queued photo once. Stops, keeping the rest queued, when the limit is near."""
    done = 0
    while True:
        with _track_lock:
            if not _track["pending"]:
                return done
            photo_id = next(iter(_track["pending"]))
        if paused() or calls_left() <= STOP_RESERVE:
            return done
        if _pinged(photo_id):
            with _track_lock:
                _track["pending"].pop(photo_id, None)
            continue
        location = lookup_download_location(photo_id)
        if not location:
            if paused():
                return done
            # No usable download_location (photo gone, or lookup failed): do not retry every render.
            with _track_lock:
                _track["pending"].pop(photo_id, None)
                _track["skip"].add(photo_id)
            continue
        if calls_left() <= STOP_RESERVE:
            return done
        ok = trigger_download({"provider": "unsplash", "download_location": location, "photo_id": photo_id})
        if not ok and not _pinged(photo_id):
            return done
        with _track_lock:
            _track["pending"].pop(photo_id, None)
        done += 1


def venue_photo(stop):
    """Hook for a future Google Places venue photo.

    ``stop`` is a dict with name, text, and optional lat/lng. Return a
    usable photo dict (src, width, height, alt) or None. Not implemented.
    """
    return None


def attribution_html(photo, escape):
    """Unsplash credit with utm on both links, or a Wikipedia credit."""
    if not isinstance(photo, dict):
        return ""
    if photo.get("provider") == "unsplash":
        name = escape(photo.get("photographer") or "")
        photographer = photo.get("photographer_url") or ""
        home = photo.get("unsplash_url") or with_utm("https://unsplash.com/")
        if not name or not photographer.startswith("https://"):
            return ""
        return (
            f'Photo by <a href="{escape(photographer)}">{name}</a>'
            f' on <a href="{escape(home)}">Unsplash</a>'
        )
    page = str(photo.get("page") or "")
    title = escape(photo.get("title") or photo.get("alt") or "Photo")
    if page.startswith("https://"):
        return f'<a href="{escape(page)}">{title}</a> · Wikipedia'
    return ""
