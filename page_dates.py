"""Change dates for sitemap lastmod and visible Created lines.

Render deploys may not have a usable .git history, so dates are stored in
content/page_dates.json (generated from git). Trip JSON may also set
published / updated fields, which win when present.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from calendar import month_name
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
CONTENT_DIR = os.path.join(ROOT_DIR, "content", "trips")
LEGACY_DIR = os.path.join(ROOT_DIR, "legacy_pages")
MANIFEST_PATH = os.path.join(ROOT_DIR, "content", "page_dates.json")
PROGRAMMATIC_DIR = os.path.join(ROOT_DIR, "content", "programmatic")
PROGRAMMATIC_KINDS = ("best-places", "between", "where-to-stay", "places")
APP_PATH = os.path.join(ROOT_DIR, "app.py")
# Pages rendered from a template or module file: name -> path relative to the repo root.
PAGE_FILES = {
    "home": os.path.join("static", "home.html"),
    "flights": "flights.py",
}
TZ = ZoneInfo("America/Los_Angeles")

_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_DATE_KEYS_MOD = ("updated", "updated_at", "date_modified", "modified")
_DATE_KEYS_PUB = ("published", "published_at", "date_published")

# Source slices whose text hash is stored for About, Privacy, Contact, and the landing pages.
PAGE_FUNCTIONS = {
    "destinations": "render_destinations_index",
    "about": "render_about",
    "privacy": "render_privacy",
    "contact": "render_contact",
    "ai-trip-planner": "render_ai_trip_planner",
    "itinerary-planner": "render_itinerary_planner",
}


def today_iso():
    return datetime.now(TZ).date().isoformat()


def parse_iso(value):
    text = str(value or "").strip()
    match = _ISO.match(text)
    if not match:
        return None
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def max_iso(dates):
    found = [parse_iso(item) for item in dates]
    found = [item for item in found if item]
    return max(found) if found else None


def format_display(iso):
    iso = parse_iso(iso)
    if not iso:
        return ""
    year, month, day = iso.split("-")
    return f"{month_name[int(month)]} {int(day)}, {year}"


def updated_line(iso, css="page-updated"):
    """Legacy helper. Visible pages use created_line(); Updated is not shown."""
    iso = parse_iso(iso)
    if not iso:
        return ""
    label = format_display(iso)
    return (
        f'<p class="{css}"><time datetime="{iso}">Updated {label}</time></p>'
    )


def created_line(iso, css="page-updated"):
    """Visible first-publish line: Created <Month D, YYYY>."""
    iso = parse_iso(iso)
    if not iso:
        return ""
    label = format_display(iso)
    return (
        f'<p class="{css}"><time datetime="{iso}">Created {label}</time></p>'
    )


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, "rb") as handle:
        return sha256_bytes(handle.read())


def function_source(path, name):
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    match = re.search(
        rf"^def {re.escape(name)}\(.*?(?=^def |\Z)",
        text,
        re.M | re.S,
    )
    return match.group(0) if match else ""


def _git(*args, cwd=ROOT_DIR):
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def git_available():
    out = _git("rev-parse", "--is-inside-work-tree")
    return bool(out and out.strip() == "true")


def git_dates(path):
    """Return (published, modified) from git history, or None if git cannot tell."""
    if not path or not git_available():
        return None
    rel = os.path.relpath(path, ROOT_DIR)
    if rel.startswith(".."):
        return None
    # Author date is kept by git am; committer date is rewritten to "now".
    out = _git("log", "--follow", "--format=%as", "--", rel)
    if not out:
        return None
    days = [parse_iso(line) for line in out.splitlines()]
    days = [day for day in days if day]
    if not days:
        return None
    return days[-1], days[0]


def git_published(path):
    """First-commit date for a file, or None. Never today's date."""
    dates = git_dates(path)
    return dates[0] if dates else None


def git_published_for_page(name):
    """First-commit date for a static page source, or None."""
    rel_file = PAGE_FILES.get(name)
    if rel_file:
        return git_published(os.path.join(ROOT_DIR, rel_file))
    func = PAGE_FUNCTIONS.get(name)
    if func and git_available():
        out = _git("log", "-L", f":{func}:app.py", "--format=%as")
        if out:
            days = [parse_iso(line) for line in out.splitlines() if parse_iso(line)]
            if days:
                return days[-1]
    return git_published(APP_PATH)


def _from_mapping(data):
    if not isinstance(data, dict):
        return None, None
    published = None
    modified = None
    for key in _DATE_KEYS_PUB:
        published = parse_iso(data.get(key)) or published
    for key in _DATE_KEYS_MOD:
        modified = parse_iso(data.get(key)) or modified
    return published, modified


@lru_cache(maxsize=1)
def load_manifest():
    if not os.path.isfile(MANIFEST_PATH):
        return {"trips": {}, "pages": {}, "programmatic": {}}
    with open(MANIFEST_PATH, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        return {"trips": {}, "pages": {}, "programmatic": {}}
    data.setdefault("trips", {})
    data.setdefault("pages", {})
    data.setdefault("programmatic", {})
    return data


def clear_manifest_cache():
    load_manifest.cache_clear()


def _pair(published, modified, fallback=None):
    published = parse_iso(published) or parse_iso(fallback)
    modified = parse_iso(modified) or parse_iso(fallback) or published
    if published and modified and published > modified:
        published = modified
    if not published:
        published = modified
    return published, modified


def trip_source_path(slug):
    if not slug:
        return None
    curated = os.path.join(CONTENT_DIR, slug + ".json")
    if os.path.isfile(curated):
        return curated
    legacy = os.path.join(LEGACY_DIR, slug + ".html")
    if os.path.isfile(legacy):
        return legacy
    return None


def for_trip(slug, data=None, created_at=None):
    """Return (published, modified) as YYYY-MM-DD, or (None, None)."""
    explicit_pub, explicit_mod = _from_mapping(data)
    manifest = load_manifest().get("trips") or {}
    entry = manifest.get(slug) if isinstance(manifest, dict) else None
    man_pub = man_mod = None
    if isinstance(entry, dict):
        man_pub = parse_iso(entry.get("published"))
        man_mod = parse_iso(entry.get("modified"))
    published = explicit_pub or man_pub
    if not published:
        published = git_published(trip_source_path(slug))
    fallback = parse_iso(created_at)
    return _pair(published, explicit_mod or man_mod, fallback)


def for_page(name):
    entry = (load_manifest().get("pages") or {}).get(name) or {}
    if not isinstance(entry, dict):
        return None
    return parse_iso(entry.get("modified"))


def for_page_pair(name):
    """(published, modified) for a static page from the manifest; published may be None."""
    entry = (load_manifest().get("pages") or {}).get(name) or {}
    if not isinstance(entry, dict):
        entry = {}
    modified = parse_iso(entry.get("modified"))
    published = parse_iso(entry.get("published")) or git_published_for_page(name)
    if published and modified and published > modified:
        published = modified
    return published, modified


def programmatic_pair(kind, slug):
    """(published, modified) for a programmatic page, from the manifest."""
    entry = (load_manifest().get("programmatic") or {}).get(f"{kind}/{slug}") or {}
    if not isinstance(entry, dict):
        entry = {}
    modified = parse_iso(entry.get("modified"))
    published = parse_iso(entry.get("published"))
    if not published:
        published = git_published(os.path.join(PROGRAMMATIC_DIR, kind, f"{slug}.json"))
    published = published or modified
    if published and modified and published > modified:
        published = modified
    if not modified:
        modified = published
    return published, modified


def span_of(pairs):
    """(earliest published, latest modified) across (published, modified) pairs."""
    pairs = list(pairs or [])
    published = [parse_iso(p) or parse_iso(m) for p, m in pairs]
    published = [d for d in published if d]
    modified = [parse_iso(m) or parse_iso(p) for p, m in pairs]
    modified = [d for d in modified if d]
    return (min(published) if published else None), (max(modified) if modified else None)


def programmatic_span(kind=None, pages=None):
    """Date span of programmatic pages: one kind, or the given [(kind, slug)] list."""
    manifest = load_manifest().get("programmatic") or {}
    if pages is None:
        keys = [k for k in manifest if kind is None or k.startswith(f"{kind}/")]
    else:
        keys = [f"{k}/{s}" for k, s in pages]
    return span_of(programmatic_pair(*key.split("/", 1)) for key in keys if key in manifest)


def for_programmatic(kind, slug):
    """modified date (YYYY-MM-DD) for a programmatic page, from the manifest."""
    entry = (load_manifest().get("programmatic") or {}).get(f"{kind}/{slug}") or {}
    if not isinstance(entry, dict):
        return None
    return parse_iso(entry.get("modified"))


def latest_among(slugs, dates_by_slug=None, created_at=None):
    created_at = created_at or {}
    found = []
    for slug in slugs or []:
        if dates_by_slug and slug in dates_by_slug:
            _pub, modified = dates_by_slug[slug]
        else:
            _pub, modified = for_trip(slug, created_at=created_at.get(slug))
        if modified:
            found.append(modified)
    return max_iso(found)


def _trip_payload(path):
    published, modified = git_dates(path) or (None, None)
    if not modified:
        modified = today_iso()
    if not published:
        published = modified
    return {
        "published": published,
        "modified": modified,
        "sha256": sha256_file(path),
    }


def _page_payload(name, previous=None):
    previous = previous if isinstance(previous, dict) else {}
    func = PAGE_FUNCTIONS.get(name)
    rel_file = PAGE_FILES.get(name)
    source = function_source(APP_PATH, func) if func else ""
    if rel_file:
        digest = sha256_file(os.path.join(ROOT_DIR, rel_file))
    else:
        digest = sha256_bytes(source.encode("utf-8")) if source else sha256_file(APP_PATH)
    dates = git_dates(APP_PATH) if not func else None
    if rel_file:
        dates = git_dates(os.path.join(ROOT_DIR, rel_file))
    # Prefer a function-level git history when we can get it.
    if func and git_available():
        out = _git("log", "-L", f":{func}:app.py", "--format=%cs")
        if out:
            days = [parse_iso(line) for line in out.splitlines() if parse_iso(line)]
            if days:
                dates = (days[-1], days[0])
    modified = (dates[1] if dates else None) or parse_iso(previous.get("modified"))
    if previous.get("sha256") == digest and parse_iso(previous.get("modified")):
        modified = parse_iso(previous.get("modified"))
    elif previous.get("sha256") and previous.get("sha256") != digest:
        modified = today_iso()
    elif not modified:
        modified = today_iso()
    # First commit that added the page source. Kept once stored, so a later
    # regeneration without git history cannot lose it.
    published = parse_iso(previous.get("published")) or (dates[0] if dates else None)
    payload = {"modified": modified, "sha256": digest}
    if published:
        payload["published"] = min(published, modified)
    return payload


def build_manifest(previous=None):
    previous = previous if isinstance(previous, dict) else load_manifest()
    trips = {}
    seen = set()
    for folder in (CONTENT_DIR, LEGACY_DIR):
        if not os.path.isdir(folder):
            continue
        suffix = ".json" if folder == CONTENT_DIR else ".html"
        for name in sorted(os.listdir(folder)):
            if not name.endswith(suffix):
                continue
            slug = name[: -len(suffix)]
            if slug in seen:
                continue
            path = os.path.join(folder, name)
            # Curated JSON wins over a leftover legacy file with the same slug.
            seen.add(slug)
            trips[slug] = _trip_payload(path)
    pages = {}
    prev_pages = previous.get("pages") or {}
    for name in list(PAGE_FUNCTIONS) + list(PAGE_FILES):
        pages[name] = _page_payload(name, prev_pages.get(name))
    programmatic = {}
    for kind in PROGRAMMATIC_KINDS:
        folder = os.path.join(PROGRAMMATIC_DIR, kind)
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if name.endswith(".json"):
                programmatic[f"{kind}/{name[:-5]}"] = _trip_payload(os.path.join(folder, name))
    return {"trips": trips, "pages": pages, "programmatic": programmatic}


def write_manifest(manifest=None, path=None):
    manifest = manifest or build_manifest()
    path = path or MANIFEST_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, sort_keys=True)
        handle.write("\n")
    clear_manifest_cache()
    return manifest


def manifest_is_current():
    """True when committed hashes still match the files on disk."""
    current = load_manifest()
    built = build_manifest(previous=current)
    for slug, entry in built["trips"].items():
        stored = (current.get("trips") or {}).get(slug) or {}
        if stored.get("sha256") != entry.get("sha256"):
            return False
        if stored.get("modified") != entry.get("modified"):
            return False
        if stored.get("published") != entry.get("published"):
            return False
    for name, entry in built["pages"].items():
        stored = (current.get("pages") or {}).get(name) or {}
        if stored.get("sha256") != entry.get("sha256"):
            return False
        if stored.get("modified") != entry.get("modified"):
            return False
        if stored.get("published") != entry.get("published"):
            return False
    if set(current.get("pages") or {}) != set(built["pages"]):
        return False
    extra = set(current.get("trips") or {}) - set(built["trips"])
    if extra:
        return False
    stored_pg = current.get("programmatic") or {}
    if set(stored_pg) != set(built["programmatic"]):
        return False
    for key, entry in built["programmatic"].items():
        stored = stored_pg.get(key) or {}
        for field in ("sha256", "modified", "published"):
            if stored.get(field) != entry.get(field):
                return False
    return True


if __name__ == "__main__":
    write_manifest()
    print(f"wrote {MANIFEST_PATH}")
