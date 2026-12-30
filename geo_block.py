"""Block visitors from configured countries before a page is rendered.

Country comes from a valid CF-IPCountry header when present, otherwise from a
local DB-IP Country Lite MMDB. Search crawlers are allowed only after an IP
range match or reverse-DNS verification. User-Agent strings are never trusted.
"""
from __future__ import annotations

import asyncio
import gzip
import ipaddress
import json
import logging
import os
import socket
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from fastapi.responses import Response

import trip_quality

log = logging.getLogger("tripassembler")

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT_DIR, "data")
DEFAULT_GZ = os.path.join(DATA_DIR, "dbip-country-lite.mmdb.gz")
DEFAULT_MMDB = os.path.join(DATA_DIR, "dbip-country-lite.mmdb")
CRAWLER_RANGES_FILE = os.path.join(DATA_DIR, "search-crawler-ranges.json")

BLOCK_BODY = "Access restricted in your region."
BLOCK_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex",
}
HEALTH_PATHS = frozenset({"/healthz", "/health", "/api/health"})
_INVALID_CF_COUNTRIES = frozenset({"XX", "T1"})
_GOOGLE_DNS_HOSTS = ("googlebot.com", "google.com")
_REJECTED_DNS_HOSTS = ("googleusercontent.com",)
_OTHER_DNS_HOSTS = (
    "search.msn.com",
    "duckduckgo.com",
    "applebot.apple.com",
    "crawl.yahoo.net",
)
_DNS_TIMEOUT = 1.5

_db_lock = threading.Lock()
_reader = None
_reader_failed = False
_crawler_networks = None
_crawler_cache = {}
_crawler_cache_lock = threading.Lock()
_dns_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="geo-dns")


def geo_block_enabled():
    value = (os.getenv("GEO_BLOCK_ENABLED", "1") or "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def blocked_countries():
    raw = os.getenv("BLOCKED_COUNTRIES", "CN,IN")
    if raw is None:
        raw = "CN,IN"
    codes = set()
    for chunk in str(raw).split(","):
        code = chunk.strip().upper()
        if len(code) == 2 and code.isalpha():
            codes.add(code)
    return codes


def blocked_response():
    return Response(
        content=BLOCK_BODY,
        status_code=403,
        media_type="text/plain",
        headers=dict(BLOCK_HEADERS),
    )


def parse_ip(value):
    text = (value or "").strip()
    if not text or text.lower() == "testclient":
        return None
    if text.startswith("[") and "]" in text:
        text = text[1:text.index("]")]
    elif text.count(":") == 1 and "." in text:
        text = text.split(":", 1)[0]
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def is_exempt_ip(value):
    """Loopback, private, reserved, and the Starlette TestClient peer."""
    text = (value or "").strip()
    if not text or text.lower() == "testclient":
        return True
    addr = parse_ip(text)
    if addr is None:
        return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_reserved
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
    )


def cf_country(headers):
    raw = ""
    if headers is not None:
        raw = headers.get("cf-ipcountry") or headers.get("CF-IPCountry") or ""
    code = str(raw).strip().upper()
    if len(code) == 2 and code.isalpha() and code not in _INVALID_CF_COUNTRIES:
        return code
    return ""


def _mmdb_path():
    override = (os.getenv("GEOIP_DB") or "").strip()
    if override:
        return override
    if os.path.isfile(DEFAULT_MMDB):
        return DEFAULT_MMDB
    gz_path = (os.getenv("GEOIP_DB_GZ") or "").strip() or DEFAULT_GZ
    if not os.path.isfile(gz_path):
        return ""
    dest = os.path.join(tempfile.gettempdir(), "tripassembler-dbip-country-lite.mmdb")
    try:
        gz_mtime = os.path.getmtime(gz_path)
        if os.path.isfile(dest) and os.path.getmtime(dest) >= gz_mtime and os.path.getsize(dest) > 0:
            return dest
        tmp_dest = dest + ".tmp"
        with gzip.open(gz_path, "rb") as src, open(tmp_dest, "wb") as out:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        os.replace(tmp_dest, dest)
        return dest
    except OSError:
        log.warning("geo country database could not be unpacked; allowing requests")
        return ""


def _open_reader():
    global _reader, _reader_failed
    if _reader is not None or _reader_failed:
        return _reader
    with _db_lock:
        if _reader is not None or _reader_failed:
            return _reader
        path = _mmdb_path()
        if not path or not os.path.isfile(path):
            _reader_failed = True
            return None
        try:
            import maxminddb
            _reader = maxminddb.open_database(path)
        except Exception:
            _reader_failed = True
            log.warning("geo country database could not be opened; allowing requests")
            return None
        return _reader


def reset_runtime_state():
    """Close the MMDB reader. Tests use this after swapping GEOIP_DB."""
    global _reader, _reader_failed, _crawler_networks
    with _db_lock:
        if _reader is not None:
            try:
                _reader.close()
            except Exception:
                pass
        _reader = None
        _reader_failed = False
        _crawler_networks = None
    with _crawler_cache_lock:
        _crawler_cache.clear()


def country_for_ip(ip):
    addr = parse_ip(ip)
    if addr is None:
        return ""
    reader = _open_reader()
    if reader is None:
        return ""
    try:
        record = reader.get(str(addr))
    except Exception:
        return ""
    if not isinstance(record, dict):
        return ""
    country = record.get("country") or record.get("registered_country") or {}
    if not isinstance(country, dict):
        return ""
    code = str(country.get("iso_code") or "").strip().upper()
    if len(code) == 2 and code.isalpha():
        return code
    return ""


def visitor_country(headers, ip):
    header_country = cf_country(headers)
    if header_country:
        return header_country
    return country_for_ip(ip)


def _load_crawler_networks():
    global _crawler_networks
    if _crawler_networks is not None:
        return _crawler_networks
    networks = []
    path = (os.getenv("SEARCH_CRAWLER_RANGES") or "").strip() or CRAWLER_RANGES_FILE
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
        for item in payload.get("prefixes") or []:
            try:
                networks.append(ipaddress.ip_network(str(item), strict=False))
            except ValueError:
                continue
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        networks = []
    _crawler_networks = networks
    return _crawler_networks


def ip_in_crawler_ranges(ip):
    addr = parse_ip(ip)
    if addr is None:
        return False
    for network in _load_crawler_networks():
        if addr in network:
            return True
    return False


def _host_matches_domain(name, domain):
    """True when name is domain or a subdomain, using DNS label boundaries."""
    return name == domain or name.endswith("." + domain)


def _dns_hostname_ok(host):
    name = (host or "").rstrip(".").lower()
    if not name:
        return False
    if any(_host_matches_domain(name, domain) for domain in _REJECTED_DNS_HOSTS):
        return False
    if any(_host_matches_domain(name, domain) for domain in _GOOGLE_DNS_HOSTS):
        return True
    return any(_host_matches_domain(name, domain) for domain in _OTHER_DNS_HOSTS)


def _reverse_dns_verified(ip):
    addr = parse_ip(ip)
    if addr is None:
        return False
    text = str(addr)
    try:
        host, _aliases, _addrs = socket.gethostbyaddr(text)
    except (socket.herror, socket.gaierror, OSError, TimeoutError):
        return False
    if not _dns_hostname_ok(host):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, OSError, TimeoutError):
        return False
    resolved = set()
    for info in infos:
        sockaddr = info[4]
        if sockaddr:
            resolved.add(sockaddr[0])
    return text in resolved


def verify_search_crawler(ip):
    """True only for published crawler ranges or confirmed reverse DNS."""
    addr = parse_ip(ip)
    if addr is None:
        return False
    text = str(addr)
    with _crawler_cache_lock:
        cached = _crawler_cache.get(text)
        if cached is not None:
            return cached
    verified = ip_in_crawler_ranges(text)
    if not verified:
        try:
            verified = _dns_pool.submit(_reverse_dns_verified, text).result(timeout=_DNS_TIMEOUT)
        except (FutureTimeout, Exception):
            verified = False
    with _crawler_cache_lock:
        if len(_crawler_cache) > 4096:
            _crawler_cache.clear()
        _crawler_cache[text] = bool(verified)
    return bool(verified)


def request_client_ip(request):
    peer = request.client.host if request.client else ""
    return trip_quality.client_ip(request.headers, peer), peer


def should_block(request):
    if not geo_block_enabled():
        return False
    path = request.url.path or "/"
    if path in HEALTH_PATHS:
        return False
    ip, peer = request_client_ip(request)
    # Use the forwarded visitor address. Render's socket peer is private, so it
    # must not exempt a public CF-Connecting-IP / X-Forwarded-For client.
    if not ip:
        ip = peer
    if is_exempt_ip(ip) or parse_ip(ip) is None:
        return False
    country = visitor_country(request.headers, ip)
    if not country or country not in blocked_countries():
        return False
    if verify_search_crawler(ip):
        return False
    return True


async def maybe_block(request):
    blocked = await asyncio.to_thread(should_block, request)
    if blocked:
        return blocked_response()
    return None
