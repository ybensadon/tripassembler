"""Photos for a trip page.

Unsplash is used for city and area images when ``UNSPLASH_ACCESS_KEY`` is
set. Results are cached in SQLite. The download ping fires when a photo is
actually placed on the page.

``venue_photo`` is the hook for a later Google Places venue photo. It
returns None until that provider exists.

When the key is missing, or a photo is empty, tiny, or failed, callers
should use a good existing image or a card with no photo.
"""

import json
import os
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx


MIN_PHOTO_WIDTH = 400
UTM_QUERY = "utm_source=tripassembler&utm_medium=referral"
_CACHE_TTL = 7 * 24 * 3600
_MISS_TTL = 6 * 3600
_lock = threading.Lock()

# Tests replace these. Production uses httpx and never logs the key.
def _get_json(url, headers):
    with httpx.Client(timeout=httpx.Timeout(6.0, connect=3.0)) as client:
        response = client.get(url, headers=headers)
        if response.status_code != 200:
            return None
        return response.json()


def _download_fn(url):
    with httpx.Client(timeout=httpx.Timeout(4.0, connect=2.0)) as client:
        response = client.get(url)
        return response.status_code < 400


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
    return conn


def _cache_get(query):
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
    if age > (_MISS_TTL if missed else _CACHE_TTL):
        return None, False
    if missed:
        return None, True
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


def usable_photo(image):
    """True when this image is safe to put in an img tag.

    Empty sources and thumbnails under 400px are rejected. Unsplash hotlinks
    must come from images.unsplash.com and keep the ixid the API returned.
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
        if "ixid=" not in src:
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
    if "auto" not in have:
        extra.append(("auto", "format"))
    if "fit" not in have:
        extra.append(("fit", "crop"))
    if "q" not in have:
        extra.append(("q", "75"))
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


def search_photo(query):
    """One landscape photo for a city or area, or None.

    Cached, including misses, so a page of stops stays inside the demo
    rate limit. Returns None immediately when the key is unset.
    """
    key = access_key()
    text = " ".join(str(query or "").split())
    if not key or len(text) < 2:
        return None
    cache_key = text.casefold()
    cached, hit = _cache_get(cache_key)
    if hit:
        return cached
    url = "https://api.unsplash.com/search/photos?" + urlencode({
        "query": text,
        "per_page": "1",
        "orientation": "landscape",
        "content_filter": "high",
    })
    try:
        data = _get_json(url, {
            "Authorization": f"Client-ID {key}",
            "Accept-Version": "v1",
        })
    except Exception:
        data = None
    photo = None
    results = data.get("results") if isinstance(data, dict) else None
    if isinstance(results, list) and results:
        photo = _photo_from_result(results[0])
    _cache_put(cache_key, photo)
    return photo


def trigger_download(photo):
    """Ping Unsplash download_location. Failures do not affect the page."""
    if not isinstance(photo, dict) or photo.get("provider") != "unsplash":
        return False
    location = str(photo.get("download_location") or "").strip()
    key = access_key()
    if not location or not key:
        return False
    if not location.startswith("https://"):
        return False
    joiner = "&" if "?" in location else "?"
    url = location + joiner + urlencode({"client_id": key})
    try:
        return bool(_download_fn(url))
    except Exception:
        return False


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
