"""Read-only scan of visitor-generated trips, for a human to review.

Nothing in this module writes. ``scan`` returns rows; ``scripts/flag_test_trips.py``
prints them as CSV. ``plan_actions`` and ``apply_actions`` (used only by
``scripts/review_trips.py``) turn a *reviewed* CSV into edits to the gone list,
the redirects file and the quality record, and never delete a page file.
"""
from __future__ import annotations

import csv
import html as html_lib
import json
import os
import re

import trip_quality as tq

ROOT = os.path.dirname(os.path.abspath(__file__))
META_NAME = ".trip-quality.json"
_TITLE_RE = re.compile(r"<title>(.*?)</title>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.I | re.S)
_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,180}")
_TEST_SLUG_RE = re.compile(r"^(trip|test|asdf|xxx|qwerty)-\d{8,12}", re.I)
_OFF_BRIEF_RE = re.compile(r"(?:^|-)retreat(?:-|$)|\bretreats?\b", re.I)

HARD = {"placeholder_title", "placeholder_location", "unsafe_text", "test_slug"}
THIN_WORDS = 300

FIELDS = [
    "slug", "title", "location", "created_at", "in_index", "visibility_now",
    "reasons", "recommended", "target", "note",
]
ACTIONS = ("keep-public", "private", "gone-410")


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def _slugs(directory, suffix):
    if not os.path.isdir(directory):
        return set()
    return {n[: -len(suffix)] for n in os.listdir(directory) if n.endswith(suffix)}


def _page_facts(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return {"title": "", "words": 0, "noindex": False}
    match = _TITLE_RE.search(text)
    title = html_lib.unescape(_TAG_RE.sub("", match.group(1))).strip() if match else ""
    body = _TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", text))
    return {
        "title": title,
        "words": len(body.split()),
        "noindex": bool(re.search(r'<meta[^>]+name=["\']robots["\'][^>]*noindex', text, re.I)),
    }


def collect(pages_dir, index_path, content_dir=None, legacy_dir=None):
    """Generated pages that are not curated or legacy: index entries, quality
    records, and orphan HTML files on the disk. Read-only."""
    content_dir = content_dir or os.path.join(ROOT, "content", "trips")
    legacy_dir = legacy_dir or os.path.join(ROOT, "legacy_pages")
    protected = _slugs(content_dir, ".json") | _slugs(legacy_dir, ".html")
    index = _read_json(index_path, [])
    meta = _read_json(os.path.join(pages_dir, META_NAME), {})
    entries = {}
    for item in index if isinstance(index, list) else []:
        if isinstance(item, dict) and item.get("slug") and item["slug"] not in entries:
            entries[item["slug"]] = {**item, "in_index": True}
    for slug, record in (meta.items() if isinstance(meta, dict) else []):
        if isinstance(record, dict):
            base = entries.get(slug, {"slug": slug, "in_index": False})
            entries[slug] = {**base, **{k: v for k, v in record.items() if v not in (None, "")}}
    files = _slugs(pages_dir, ".html") if os.path.isdir(pages_dir) else set()
    for slug in files:
        if slug.startswith("."):
            continue
        entries.setdefault(slug, {"slug": slug, "in_index": False, "orphan": True})
    out = []
    for slug, entry in entries.items():
        if slug in protected or not _SLUG_RE.fullmatch(slug):
            continue
        path = os.path.join(pages_dir, slug + ".html")
        entry["on_disk"] = slug in files
        entry["facts"] = _page_facts(path) if entry["on_disk"] else {"title": "", "words": 0, "noindex": False}
        out.append(entry)
    return out, protected


def _curated_titles(content_dir):
    titles = {}
    for slug in sorted(_slugs(content_dir, ".json")):
        data = _read_json(os.path.join(content_dir, slug + ".json"), {})
        if isinstance(data, dict) and data.get("title"):
            titles.setdefault(tq.fold(data["title"]), slug)
    return titles


def reasons_for(entry):
    reasons = []
    title = str(entry.get("title") or entry["facts"]["title"] or "")
    title = re.sub(r"\s*[|\u2013-]\s*TripAssembler\s*$", "", title)
    location = str(entry.get("location") or "")
    slug = entry["slug"]
    if title and tq.is_placeholder(title):
        reasons.append("placeholder_title")
    if location and (tq.is_placeholder(location) or not tq.has_letters(location)):
        reasons.append("placeholder_location")
    if not title or tq.fold(title) == "your trip assembly":
        reasons.append("fallback_title")
    stem = re.sub(r"-\d{8,12}-[0-9a-f]{4}$", "", slug)
    if _TEST_SLUG_RE.match(slug) or (stem != slug and tq.is_placeholder(stem.replace("-", " "))):
        reasons.append("test_slug")
    if tq.text_flags(title) or tq.text_flags(location):
        reasons.append("unsafe_text")
    if _OFF_BRIEF_RE.search(stem) or _OFF_BRIEF_RE.search(title):
        reasons.append("off_brief")
    if entry["on_disk"] and entry["facts"]["words"] < THIN_WORDS:
        reasons.append("thin_page")
    if not entry["on_disk"]:
        reasons.append("no_page_file")
    if entry.get("orphan"):
        reasons.append("orphan_no_record")
    if entry.get("visibility") == "private":
        reasons.append("already_private")
    return reasons


def scan(pages_dir, index_path, content_dir=None, legacy_dir=None, redirects=None, gone=()):
    """Rows for the review CSV, oldest first. Never writes anything."""
    content_dir = content_dir or os.path.join(ROOT, "content", "trips")
    entries, protected = collect(pages_dir, index_path, content_dir, legacy_dir)
    redirects = redirects or {}
    curated = _curated_titles(content_dir)
    entries.sort(key=lambda e: (str(e.get("created_at") or ""), e["slug"]))
    seen = {}
    rows = []
    for entry in entries:
        slug = entry["slug"]
        title = str(entry.get("title") or entry["facts"]["title"] or "")
        location = str(entry.get("location") or "")
        reasons = reasons_for(entry)
        target = ""
        note = ""
        key = (tq.fold(title), tq.fold(location))
        if title and tq.fold(re.sub(r"\s*\|\s*TripAssembler\s*$", "", title)) in curated:
            target = curated[tq.fold(re.sub(r"\s*\|\s*TripAssembler\s*$", "", title))]
            reasons.append("duplicate_of_curated")
        elif title and key in seen:
            reasons.append("near_duplicate")
            note = f"same title and location as {seen[key]}"
        else:
            seen.setdefault(key, slug)
        if slug in gone:
            reasons = ["already_gone"]
        if slug in redirects:
            reasons = ["already_redirected"]
        hard = [r for r in reasons if r in HARD]
        if reasons == ["already_gone"]:
            action = "gone-410"
        elif reasons == ["already_redirected"]:
            action = "301-to-" + redirects[slug]
            target = redirects[slug]
        elif "duplicate_of_curated" in reasons and target and not hard:
            action = f"301-to-{target}"
        elif hard:
            action = "gone-410"
        elif [r for r in reasons if r not in ("already_private", "orphan_no_record")]:
            action = "private"
        elif entry.get("orphan"):
            action = "keep-public"
            note = (note + " orphan: no index entry, not in the sitemap; private until reviewed").strip()
        else:
            action = "keep-public"
        visibility = entry.get("visibility") or ("private" if entry.get("orphan") else "public (no flag)")
        rows.append({
            "slug": slug, "title": title, "location": location,
            "created_at": entry.get("created_at") or "",
            "in_index": "yes" if entry.get("in_index") else "no",
            "visibility_now": visibility,
            "reasons": ";".join(dict.fromkeys(reasons)),
            "recommended": action, "target": target, "note": note,
        })
    return rows


def write_csv(rows, handle):
    writer = csv.DictWriter(handle, fieldnames=FIELDS)
    writer.writeheader()
    for row in rows:
        writer.writerow(row)


def summarize(rows):
    counts = {}
    for row in rows:
        key = "301-to-<slug>" if row["recommended"].startswith("301-to-") else row["recommended"]
        counts[key] = counts.get(key, 0) + 1
    return counts


# --- reviewed CSV -> edits (review_trips.py only) -------------------------------------

def read_reviewed(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return [row for row in csv.DictReader(handle) if (row.get("slug") or "").strip()]


def plan_actions(reviewed, protected, redirects, gone, live_targets):
    """Validate a reviewed CSV. Returns (actions, problems); changes nothing."""
    actions, problems = [], []
    for row in reviewed:
        slug = (row.get("slug") or "").strip().lower()
        action = (row.get("action") or row.get("recommended") or "").strip()
        if not _SLUG_RE.fullmatch(slug):
            problems.append(f"{slug!r}: not a valid slug")
        elif slug in protected:
            problems.append(f"{slug}: curated or legacy page, never touched")
        elif action in ("public", "keep-public"):
            actions.append((slug, "public", ""))
        elif action == "private":
            actions.append((slug, "private", ""))
        elif action == "gone-410":
            actions.append((slug, "gone", ""))
        elif action.startswith("301-to-"):
            target = action[len("301-to-"):]
            if target == slug:
                problems.append(f"{slug}: redirect to itself")
            elif target not in live_targets:
                problems.append(f"{slug}: 301 target {target} is not a live curated or public page")
            elif target in redirects or target in gone:
                problems.append(f"{slug}: 301 target {target} is itself redirected or gone (would chain)")
            else:
                actions.append((slug, "redirect", target))
        else:
            problems.append(f"{slug}: unknown action {action!r}")
    return actions, problems


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(tmp, path)


def apply_actions(actions, pages_dir, index_path, gone_path, redirects_path, now=None):
    """Write the reviewed decisions. Page files are never deleted or edited.

    gone      -> slug added to content/gone.json (the site then answers 410)
    redirect  -> slug added to content/redirects.json (301, no chains)
    public / private -> visibility set in the quality record and the index
    Returns a list of log lines.
    """
    log = []
    stamp = now or ""
    gone_raw = _read_json(gone_path, {})
    gone = set(gone_raw.get("gone", []) if isinstance(gone_raw, dict) else gone_raw)
    redirects = _read_json(redirects_path, {})
    index = _read_json(index_path, [])
    index = index if isinstance(index, list) else []
    meta_path = os.path.join(pages_dir, META_NAME)
    meta = _read_json(meta_path, {})
    meta = meta if isinstance(meta, dict) else {}
    by_slug = {item.get("slug"): item for item in index if isinstance(item, dict)}
    changed_gone = changed_redirects = changed_meta = changed_index = False
    for slug, kind, target in actions:
        if kind == "gone":
            if any(value == slug for value in redirects.values()):
                log.append(f"SKIP {slug}: a redirect points at it; repoint that redirect first")
                continue
            gone.add(slug)
            changed_gone = True
            log.append(f"gone-410 {slug}")
        elif kind == "redirect":
            if any(value == slug for value in redirects.values()):
                log.append(f"SKIP {slug}: a redirect points at it (would chain)")
                continue
            redirects[slug] = target
            changed_redirects = True
            log.append(f"301 {slug} -> {target}")
        else:
            record = dict(by_slug.get(slug) or meta.get(slug) or {"slug": slug})
            if isinstance(meta.get(slug), dict) and meta[slug].get("inputs"):
                record.setdefault("inputs", meta[slug]["inputs"])  # keep what the visitor typed
            record["visibility"] = kind
            record["reviewed"] = stamp or True
            meta[slug] = record
            changed_meta = True
            if slug in by_slug:
                by_slug[slug]["visibility"] = kind
                changed_index = True
            log.append(f"{kind} {slug}")
    if changed_gone:
        _write_json(gone_path, {"gone": sorted(gone)})
    if changed_redirects:
        _write_json(redirects_path, redirects)
    if changed_meta:
        os.makedirs(pages_dir, exist_ok=True)
        _write_json(meta_path, meta)
    if changed_index:
        _write_json(index_path, index)
    return log
