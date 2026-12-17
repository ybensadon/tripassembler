"""Notify search engines of new or updated public TripAssembler URLs via IndexNow.

The key is public by design: it is also served at /{INDEXNOW_KEY}.txt.
Automatic pings run when a public trip is saved on Render, or when
INDEXNOW_ENABLED is on. Programmatic pages (best-places, between,
where-to-stay, places, and their hubs) are committed with a deploy, so a
Render boot compares the programmatic sitemap URLs and lastmod values with
the snapshot of the last boot (on the persistent pages disk) and pings only
the URLs that are new or updated. That check runs in a background thread and
never delays startup. They never run during the unit tests. A manual
CLI is available as `python3 -m indexnow`. This module never raises to
its callers, and it does not submit URLs for any other host.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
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


# ---- Programmatic pages: diff the sitemap on boot ---------------------------

SNAPSHOT_NAME = "indexnow_programmatic.json"
SNAPSHOT_VERSION = 1
# Give the new instance time to be the one serving /{key}.txt before IndexNow fetches it.
STARTUP_DELAY_SECONDS = 60
_PROGRAMMATIC_PREFIXES = ("/best-places", "/between", "/where-to-stay", "/places")


def snapshot_path(pages_dir):
    return os.path.join(pages_dir, SNAPSHOT_NAME)


def programmatic_url_map(groups):
    """{absolute URL: lastmod} for the programmatic sitemap groups only.

    ``groups`` is app.sitemap_groups(). Those groups list only verified,
    indexable, canonical programmatic URLs (unverified pages, thin hubs and
    redirect sources are left out), so every URL here may be pinged.
    """
    current = {}
    for name in ("best-places", "between", "where-to-stay", "places", "hubs"):
        for item in (groups or {}).get(name) or []:
            url = absolute_url((item or {}).get("loc"))
            if not url:
                continue
            path = urlparse(url).path
            if name == "hubs" and not path.startswith(_PROGRAMMATIC_PREFIXES):
                continue  # destination hubs are not programmatic pages
            current[url] = str(item.get("lastmod") or "")
    return current


def load_snapshot(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    urls = data.get("urls") if isinstance(data, dict) else None
    return urls if isinstance(urls, dict) else None


def save_snapshot(path, urls):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"version": SNAPSHOT_VERSION, "urls": dict(sorted(urls.items()))}, handle, indent=1)
        handle.write("\n")
    os.replace(tmp, path)


def changed_urls(previous, current):
    """URLs that are new or whose lastmod changed. Removed URLs are not pinged."""
    return [url for url, lastmod in current.items() if previous.get(url) != lastmod]


def notify_programmatic_changes(current, path, client=None, enabled=None):
    """Ping IndexNow for new or updated programmatic URLs since the saved snapshot.

    The first run (no snapshot yet) only records the snapshot, so a deploy never
    mass-pings the whole programmatic catalog. Never raises.
    """
    try:
        if enabled is None:
            enabled = is_enabled()
        if not enabled:
            return {"ok": False, "reason": "disabled"}
        if not current:
            return {"ok": False, "reason": "no-urls"}
        previous = load_snapshot(path)
        if previous is None:
            save_snapshot(path, current)
            log.info("IndexNow: recorded %d programmatic URLs; nothing pinged on the first run", len(current))
            return {"ok": True, "reason": "baseline", "count": 0}
        changed = changed_urls(previous, current)
        if not changed:
            if previous != current:
                save_snapshot(path, current)  # only removals
            return {"ok": True, "reason": "unchanged", "count": 0}
        result = ping(changed, client=client)
        if result.get("ok"):
            save_snapshot(path, current)
            log.info("IndexNow: pinged %d new or updated programmatic URL(s)", len(changed))
        else:
            log.warning("IndexNow: programmatic ping failed (%s); will retry on the next boot",
                        result.get("status") or result.get("reason"))
        result = dict(result)
        result["urls"] = changed
        return result
    except Exception:
        log.exception("IndexNow programmatic check failed")
        return {"ok": False, "reason": "error"}


def start_programmatic_notify(current_fn, path, delay=STARTUP_DELAY_SECONDS, client=None):
    """Run the programmatic IndexNow diff in a daemon thread. Returns 'disabled' or 'started'."""
    if not is_enabled():
        return "disabled"

    def run():
        try:
            if delay:
                time.sleep(delay)
            notify_programmatic_changes(current_fn(), path, client=client)
        except Exception:
            log.exception("IndexNow programmatic check failed")

    threading.Thread(target=run, name="indexnow-programmatic", daemon=True).start()
    return "started"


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
