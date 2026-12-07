"""Admin review of visitor-generated trips.

The pieces here have no dependency on the app, so they can be tested alone:

* ``AuthGate``        constant-time bearer check with a per-IP lockout.
* review state          ``pages/.trip-review.json``, next to ``.trip-quality.json`` on the
                        persistent disk. One record per reviewed slug, with a UTC
                        timestamp. A ``delete`` record is a tombstone: the site answers
                        410 for that slug and drops it from the sitemap and every list.
                        No page file is ever removed.
* flag reasons          reuse the heuristics in ``trip_quality`` and ``trip_scan``, the
                        same ones scripts/flag_test_trips.py prints.

Nothing in this module logs or stores a token.
"""
from __future__ import annotations

import hashlib
import hmac
import html as html_lib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone

import trip_quality as tq
import trip_scan

REVIEW_NAME = ".trip-review.json"
DECISIONS = ("publish", "keep_private", "delete")
MAX_BAD_TOKENS = 8
LOCKOUT_SECONDS = 600
SCOPES = ("attention", "all")
DEFAULT_LIMIT = 50
MAX_LIMIT = 500
EXCERPT_CHARS = 280
INPUT_KEYS = ("origin", "where", "budget", "who", "must", "when", "interests", "request")
INPUT_MAX_CHARS = 400

_ROBOTS_META_RE = re.compile(r"[ \t]*<meta\s+[^>]*name=[\"']robots[\"'][^>]*>[ \t]*\n?", re.I)
_STOP_RE = re.compile(r'<li\s+class="stop"', re.I)
_TITLE_H1_RE = re.compile(r'<h1\b[^>]*class="[^"]*trip-title[^"]*"[^>]*>', re.I)
_BODY_RE = re.compile(r"<body\b[^>]*>", re.I)
_SCRIPT_RE = re.compile(r"<(script|style|nav|header|footer)\b.*?</\1>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")

# Reasons that describe where a trip is stored, not a problem with its content.
INFO_ONLY = {"already_private", "orphan_no_record"}


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# --- auth -------------------------------------------------------------------------------

class AuthGate:
    """Bearer-token check. ``secret`` is read per call so a changed env var applies
    at once. After MAX_BAD_TOKENS wrong tokens from one IP, that IP gets 429 for
    LOCKOUT_SECONDS, even with the right token. Counters live in memory."""

    def __init__(self, max_bad=MAX_BAD_TOKENS, lockout=LOCKOUT_SECONDS):
        self.max_bad = max_bad
        self.lockout = lockout
        self._lock = threading.Lock()
        self._bad = {}
        self._locked = {}

    def reset(self):
        with self._lock:
            self._bad.clear()
            self._locked.clear()

    @staticmethod
    def bearer(header):
        parts = str(header or "").strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
        return ""

    @staticmethod
    def matches(token, secret):
        # Hash first so the compare is constant-time whatever the token length.
        want = hashlib.sha256(secret.encode("utf-8")).digest()
        got = hashlib.sha256(str(token or "").encode("utf-8")).digest()
        return hmac.compare_digest(want, got) and bool(token)

    def check(self, secret, header, ip, now=None):
        """Returns (status, retry_after). status is 'ok', 'disabled' (no secret
        configured: answer 404), 'unauthorized' (401) or 'locked' (429)."""
        if not secret:
            return "disabled", 0
        now = time.time() if now is None else now
        key = ip or "unknown"
        with self._lock:
            until = self._locked.get(key, 0)
            if until > now:
                return "locked", int(until - now) + 1
            if until:
                self._locked.pop(key, None)
                self._bad.pop(key, None)
        if self.matches(self.bearer(header), secret):
            with self._lock:
                self._bad.pop(key, None)
            return "ok", 0
        with self._lock:
            stamps = [t for t in self._bad.get(key, []) if now - t < self.lockout] + [now]
            self._bad[key] = stamps
            if len(stamps) >= self.max_bad:
                self._locked[key] = now + self.lockout
                self._bad.pop(key, None)
            if len(self._bad) > 5000:
                for stale in [k for k, v in self._bad.items() if not [t for t in v if now - t < self.lockout]]:
                    self._bad.pop(stale, None)
        return "unauthorized", 0


# --- review state ------------------------------------------------------------------------

def review_path(pages_dir):
    return os.path.join(pages_dir, REVIEW_NAME)


def load_decisions(pages_dir):
    try:
        with open(review_path(pages_dir), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    if isinstance(data, dict) and isinstance(data.get("decisions"), dict):
        data = data["decisions"]
    if not isinstance(data, dict):
        return {}
    return {
        str(slug): rec for slug, rec in data.items()
        if isinstance(rec, dict) and rec.get("decision") in DECISIONS
    }


def deleted_slugs(pages_dir):
    return frozenset(slug for slug, rec in load_decisions(pages_dir).items() if rec["decision"] == "delete")


def record_decision(pages_dir, slug, decision, write_atomic, now=None):
    """Store one decision with its UTC timestamp. Returns the record."""
    record = {"decision": decision, "at": now or utc_now()}
    data = load_decisions(pages_dir)
    data[slug] = record
    os.makedirs(pages_dir, exist_ok=True)
    write_atomic(review_path(pages_dir), json.dumps({"decisions": data}, indent=1, sort_keys=True))
    return record


# --- page helpers ------------------------------------------------------------------------

def strip_noindex(document):
    """Remove robots meta tags that say noindex. Other robots tags stay."""
    def drop(match):
        return "" if "noindex" in match.group(0).lower() else match.group(0)
    return _ROBOTS_META_RE.sub(drop, document or "")


def page_facts(path, chars=EXCERPT_CHARS):
    """(stop_count, excerpt) for a saved page. Empty when it cannot be read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return 0, ""
    stops = len(_STOP_RE.findall(text))
    start = _TITLE_H1_RE.search(text)
    body = _BODY_RE.search(text)
    text = text[start.start():] if start else (text[body.end():] if body else text)
    plain = html_lib.unescape(_TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", text)))
    plain = " ".join(plain.split())
    if len(plain) > chars:
        plain = plain[: chars - 1].rstrip() + "\u2026"
    return stops, plain


def clean_inputs(fields, request_text=""):
    """The visitor's form inputs, trimmed, for the review record."""
    out = {}
    source = dict(fields or {})
    source["request"] = request_text
    for key in INPUT_KEYS:
        value = " ".join(str(source.get(key) or "").split())
        if value:
            out[key] = value[:INPUT_MAX_CHARS]
    return out


def input_reasons(inputs, title=""):
    """Extra flags from what the visitor typed: test-like and gibberish text."""
    reasons = []
    inputs = inputs or {}
    for key in ("origin", "where"):
        value = inputs.get(key)
        if value and (tq.is_placeholder(value) or not tq.has_letters(value)):
            reasons.append("test_like")
    for value in list(inputs.values()) + [title]:
        tokens = tq.fold(value).split()
        if any(tq.gibberish_token(tok) or tq.keyboard_walk(tok) for tok in tokens):
            reasons.append("gibberish")
            break
    for key, value in inputs.items():
        if tq.text_flags(value):
            reasons.append("unsafe_text")
            break
    return reasons


def build_rows(pages_dir, index_path, redirects, gone, visibility_of, meta_of):
    """Every visitor-generated trip with its flags. Read-only.

    ``visibility_of(slug)`` gives 'public' or 'private'; ``meta_of(slug)`` the stored
    record (index merged with .trip-quality.json). Curated and legacy slugs are
    never returned (trip_scan.collect skips them). Deleted, redirected and gone
    slugs are skipped.
    """
    scanned = trip_scan.scan(pages_dir, index_path, redirects=redirects, gone=gone)
    decisions = load_decisions(pages_dir)
    rows = []
    for row in scanned:
        slug = row["slug"]
        if slug in gone or slug in redirects or decisions.get(slug, {}).get("decision") == "delete":
            continue
        meta = meta_of(slug) or {}
        reasons = [r for r in row["reasons"].split(";") if r]
        reasons += [str(r) for r in (meta.get("reasons") or []) if r]
        inputs = meta.get("inputs") if isinstance(meta.get("inputs"), dict) else None
        typed = input_reasons(inputs, row["title"])
        reasons = list(dict.fromkeys(reasons + typed))
        tier = visibility_of(slug)
        flagged = tier == tq.PRIVATE or row["recommended"] != "keep-public" or bool(typed)
        rows.append({
            "slug": slug,
            "tier": tier,
            "reasons": reasons,
            "scan_recommended": row["recommended"],
            "scan_note": row["note"],
            "created_at": row["created_at"] or str(meta.get("created_at") or ""),
            "created_ts": meta.get("created_ts"),
            "title": row["title"],
            "location": row["location"],
            "inputs": inputs,
            "decision": decisions.get(slug),
            "needs_attention": bool(flagged) and slug not in decisions,
        })
    return rows


def select(rows, scope="attention", limit=DEFAULT_LIMIT):
    if scope == "attention":
        rows = [r for r in rows if r["needs_attention"]]
    rows = sorted(
        rows, key=lambda r: (str(r["created_at"] or ""), r["created_ts"] or 0, r["slug"]), reverse=True
    )
    return rows[: max(1, min(int(limit), MAX_LIMIT))], len(rows)
