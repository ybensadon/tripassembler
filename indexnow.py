"""Notify search engines of new or updated public TripAssembler URLs via IndexNow.

The key is public by design: it is also served at /{INDEXNOW_KEY}.txt.
Automatic pings run when a public trip is saved on Render, or when
INDEXNOW_ENABLED is on. They never run during the unit tests. A manual
CLI is available as `python3 -m indexnow`. This module never raises to
its callers, and it does not submit URLs for any other host.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)

# 32 hex characters, hosted at the site root as required by IndexNow.
INDEXNOW_KEY = "5ed195cbefcc1f4b155dee2d24681830"
HOST = "www.tripassembler.com"
ORIGIN = f"https://{HOST}"
ENDPOINT = "https://api.indexnow.org/indexnow"
KEY_PATH = f"/{INDEXNOW_KEY}.txt"
KEY_LOCATION = f"{ORIGIN}{KEY_PATH}"
TIMEOUT_SECONDS = 10
MAX_URLS = 10000
_ALLOWED_HOSTS = {HOST, "tripassembler.com"}


def key_body():
    return INDEXNOW_KEY + "\n"


def is_enabled():
    """Automatic pings are on for Render, or when INDEXNOW_ENABLED is set.

    The unit tests set OPENAI_API_KEY=test-key, so they stay silent even if
    a RENDER variable is present on the machine.
    """
    flag = (os.environ.get("INDEXNOW_ENABLED") or "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    if (os.environ.get("OPENAI_API_KEY") or "") == "test-key":
        return False
    if flag in {"1", "true", "yes", "on"}:
        return True
    return bool((os.environ.get("RENDER") or "").strip())


def absolute_url(value):
    """Turn a slug, path, or URL into an https://www.tripassembler.com URL."""
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        if text.startswith("/"):
            return ORIGIN + text
        slug = text[:-5] if text.lower().endswith(".html") else text
        return f"{ORIGIN}/pages/{slug}.html"
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_HOSTS:
        return ""
    path = parsed.path or "/"
    return f"{ORIGIN}{path}"


def filter_urls(urls):
    """Keep unique, absolute TripAssembler URLs, in order, up to the protocol cap."""
    found = []
    seen = set()
    for item in urls or []:
        url = absolute_url(item)
        if not url or url in seen:
            continue
        seen.add(url)
        found.append(url)
        if len(found) >= MAX_URLS:
            break
    return found


def ping(urls, client=None, timeout=TIMEOUT_SECONDS):
    """POST absolute TripAssembler URLs to IndexNow. Never raises."""
    try:
        cleaned = filter_urls(urls)
        if not cleaned:
            return {"ok": False, "reason": "no-urls"}
        payload = {
            "host": HOST,
            "key": INDEXNOW_KEY,
            "keyLocation": KEY_LOCATION,
            "urlList": cleaned,
        }
        close = False
        if client is None:
            client = httpx.Client(timeout=timeout)
            close = True
        try:
            response = client.post(
                ENDPOINT,
                json=payload,
                headers={"Content-Type": "application/json; charset=utf-8"},
            )
        finally:
            if close:
                client.close()
        status = getattr(response, "status_code", None)
        return {"ok": status in {200, 202}, "status": status, "count": len(cleaned)}
    except Exception:
        log.exception("IndexNow ping failed")
        return {"ok": False, "reason": "error"}


def notify_published(slug, public=True):
    """Best-effort ping for a saved trip page. No-op when disabled or private."""
    if not public:
        return {"ok": False, "reason": "private"}
    if not is_enabled():
        return {"ok": False, "reason": "disabled"}
    return ping([slug])


def main(argv=None, client=None):
    parser = argparse.ArgumentParser(
        description="Ping IndexNow for public TripAssembler URLs or slugs.",
    )
    parser.add_argument("urls", nargs="+", help="Absolute URLs, /paths, or trip slugs")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the payload and do not POST",
    )
    args = parser.parse_args(argv)
    cleaned = filter_urls(args.urls)
    if not cleaned:
        print("No valid TripAssembler URLs to submit.", file=sys.stderr)
        return 2
    payload = {
        "host": HOST,
        "key": INDEXNOW_KEY,
        "keyLocation": KEY_LOCATION,
        "urlList": cleaned,
    }
    if args.dry_run:
        import json
        print(json.dumps(payload, indent=2))
        return 0
    result = ping(cleaned, client=client)
    if result.get("ok"):
        print(f"IndexNow accepted {result.get('count', len(cleaned))} URL(s).")
        return 0
    reason = result.get("status") or result.get("reason") or "error"
    print(f"IndexNow ping failed: {reason}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
