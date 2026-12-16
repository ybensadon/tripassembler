"""Quality gate for visitor-generated trips.

Three tiers decide what happens to a trip a visitor assembles:

* ``rejected``  not built or saved. The form keeps what they typed.
* ``private``   saved and shareable, but ``noindex``, out of the sitemap and
                out of every hub, related and popular list.
* ``public``    indexable and eligible to be listed.

Everything here is pure (no app import, no network) so the same rules run at
submit time, after the model returns, and in the report-only scan script.
Reasons are short machine-readable strings, for example ``placeholder_location``.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import threading
import time
import unicodedata

REJECTED = "rejected"
PRIVATE = "private"
PUBLIC = "public"

# Limits. Each can be overridden with an environment variable (see README).
def _env_int(name, default):
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


MAX_NIGHTS = 60
MAX_BUDGET_PER_NIGHT = 5000
SHORT_SESSION_MS = 3000
FAST_SESSION_MS = 8000
GENERATED_PER_CITY = 3        # generated public trips shown per city in any related list
GENERATED_PER_LIST = 8        # generated public trips in any one listing module
WEAK_SIGNALS_TO_PRIVATE = 2

PLACEHOLDERS = frozenset({
    "test", "testing", "tester", "asdf", "qwer", "qwerty", "lorem", "ipsum", "dolor",
    "xxx", "xxxx", "hello", "hi", "foo", "bar", "baz", "dummy", "placeholder", "todo",
    "blah", "abc", "abcd", "na", "none", "unknown", "nothing", "idk", "sdf", "asd",
})
_KEY_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm", "1234567890")
_VOWELS = set("aeiouy")

_INJECTION_RE = re.compile(
    r"ignore (?:all |any |the |your |previous |prior |above )+|ignore previous|"
    r"disregard (?:all |any |the |your |previous |prior |above )+|system prompt|"
    r"you are now|\bact as\b|jailbreak|developer mode|new instructions|"
    r"reveal (?:your|the) (?:prompt|instructions)|as an ai\b",
    re.I,
)
_URL_RE = re.compile(r"https?://|www\.|mailto:|ftp://", re.I)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", re.I)
_DOMAIN_RE = re.compile(
    r"\b[a-z0-9][a-z0-9-]*\.(?:com|net|org|io|co|ru|cn|xyz|top|info|biz|app|me|ly|shop|site|"
    r"online|link|click|store|tk|ml|ga|cf|gq|vip|club|live|icu)\b",
    re.I,
)
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)|(?<!\d)\+\d[\d\s.-]{8,}\d"
)
_LEET = str.maketrans({"@": "a", "$": "s", "0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "!": "i"})
# Deliberately short. Whole-token matches avoid place names; the strong list
# also matches inside a token. Extend with QUALITY_EXTRA_DENYLIST (comma list).
_PROFANE_ANYWHERE = ("fuck", "nigger", "nigga", "faggot")
_PROFANE_TOKENS = frozenset({
    "shit", "shitty", "cunt", "bitch", "bitches", "asshole", "dick", "dicks", "cock", "pussy", "whore", "slut",
    "bastard", "retard", "retarded", "porn", "penis", "vagina", "twat", "wanker",
})
_OPEN_BUDGET_RE = re.compile(
    r"no budget|open budget|flexible|unlimited|no limit|any budget|total|trip|week|month|overall|whole|entire",
    re.I,
)
_NUMBER_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", re.I)
_NIGHTS_RE = re.compile(r"(\d{1,4})\s*[- ]?\s*(?:nights?|nts?)\b", re.I)
_DAYS_RE = re.compile(r"(\d{1,4})\s*[- ]?\s*days?\b", re.I)
_WEEKS_RE = re.compile(r"(\d{1,3})\s*[- ]?\s*weeks?\b", re.I)
_MONTHS_RE = re.compile(r"(\d{1,2})\s*[- ]?\s*months?\b", re.I)

REASON_TEXT = {
    "placeholder_location": "Add a real starting point and destination, like Boston to Lisbon.",
    "same_origin_destination": "Your starting point and destination are the same place. Pick two different places.",
    "not_a_place": "We couldn't read that as a place. Use a city or region, like Lisbon, Portugal.",
    "example_defaults": "That's our example trip. Change a few details to plan your own.",
    "unsafe_text": "We couldn't use some of that text. Describe your trip in plain words, without links or contact details.",
    "invalid_nights": "Check the trip length. We plan between 1 and 60 nights.",
    "invalid_budget": "Check the nightly budget. We plan stays between $1 and $5,000 a night.",
    "duplicate_trip": "A plan with these exact details already exists. Change a detail or two, or browse the destinations.",
    "repeat_submission": "You already planned this trip a moment ago. Change a detail to plan another.",
    "rate_limited": "You've started several trips in a short time. Wait a few minutes and try again.",
    "hourly_cap": "You've reached the hourly limit for new trips. Please try again later.",
}
RATE_LIMIT_REASONS = {"rate_limited", "hourly_cap"}


def result(tier, reasons=None, **extra):
    out = {"tier": tier, "reasons": list(dict.fromkeys(reasons or []))}
    out.update(extra)
    return out


# --- text helpers ---------------------------------------------------------------------

def fold(text):
    """Lowercase, strip accents and punctuation, single spaces."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def slug_text(text):
    return fold(text).replace(" ", "-")


def _letters(text):
    return re.sub(r"[^a-z]", "", fold(text))


def keyboard_walk(token):
    token = re.sub(r"[^a-z0-9]", "", str(token or "").lower())
    if len(token) < 6:
        return False
    return any(token in row or token in row[::-1] for row in _KEY_ROWS)


def gibberish_token(token):
    token = re.sub(r"[^a-z]", "", fold(token))
    if len(token) < 6:
        return False
    vowels = sum(1 for ch in token if ch in _VOWELS)
    consonants = len(token) - vowels
    return vowels == 0 or consonants / vowels > 8


def is_placeholder(value):
    """True when the whole value (or its first comma part) is test text."""
    raw = str(value or "")
    for part in dict.fromkeys([raw, raw.split(",")[0]]):
        norm = fold(part)
        if not norm:
            continue
        tokens = norm.split()
        if norm.replace(" ", "") in PLACEHOLDERS or all(tok in PLACEHOLDERS for tok in tokens):
            return True
        if len(tokens) == 1:
            tok = tokens[0]
            if re.search(r"(.)\1{3,}", tok) or keyboard_walk(tok) or gibberish_token(tok):
                return True
    return False


def has_letters(value, minimum=2):
    return len(_letters(value)) >= minimum


def same_place(a, b):
    na, nb = fold(a), fold(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    pa = [fold(p) for p in str(a).split(",") if fold(p)]
    pb = [fold(p) for p in str(b).split(",") if fold(p)]
    if not pa or not pb or pa[0] != pb[0]:
        return False
    return len(pa) == 1 or len(pb) == 1


def _extra_denylist():
    raw = os.getenv("QUALITY_EXTRA_DENYLIST", "")
    return {fold(item) for item in raw.split(",") if fold(item)}


def text_flags(value):
    """Reasons a free-text value is not safe to build a page from."""
    text = str(value or "")
    if not text.strip():
        return []
    flags = []
    if _URL_RE.search(text) or _DOMAIN_RE.search(text):
        flags.append("link")
    if _EMAIL_RE.search(text) or _PHONE_RE.search(text):
        flags.append("contact")
    if _INJECTION_RE.search(text):
        flags.append("injection")
    leet = text.lower().translate(_LEET)
    squashed = re.sub(r"(.)\1{2,}", r"\1\1", re.sub(r"[^a-z\s]", "", leet))
    tokens = squashed.split()
    if (
        any(bad in squashed for bad in _PROFANE_ANYWHERE)
        or any(tok in _PROFANE_TOKENS for tok in tokens)
        or (_extra_denylist() & set(tokens))
    ):
        flags.append("profanity")
    return flags


# --- numbers --------------------------------------------------------------------------

def parse_nights(when):
    """Nights from free text. None when unclear, 0 for an explicit zero."""
    text = str(when or "")
    match = _NIGHTS_RE.search(text)
    if match:
        return int(match.group(1))
    match = _DAYS_RE.search(text)
    if match:
        return int(match.group(1))
    match = _WEEKS_RE.search(text)
    if match:
        return int(match.group(1)) * 7
    match = _MONTHS_RE.search(text)
    if match:
        return int(match.group(1)) * 30
    if re.search(r"weekend", text, re.I):
        return 2
    return None


def budget_numbers(text):
    numbers = []
    for raw, k in _NUMBER_RE.findall(str(text or "")):
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        numbers.append(value * 1000 if k else value)
    return numbers


def budget_problem(text):
    """'' or the reason a nightly budget cannot be real."""
    text = str(text or "")
    numbers = budget_numbers(text)
    if not numbers:
        return ""
    if max(numbers) <= 0:
        return "invalid_budget"
    if max(numbers) > MAX_BUDGET_PER_NIGHT and not _OPEN_BUDGET_RE.search(text):
        return "invalid_budget"
    return ""


# --- fingerprints ---------------------------------------------------------------------

def _nights_key(fields):
    nights = parse_nights((fields or {}).get("when"))
    return "" if nights is None else str(nights)


def fingerprint(fields):
    f = fields or {}
    return "|".join([
        slug_text(f.get("origin")), slug_text(f.get("where")), _nights_key(f),
        slug_text(f.get("budget")), slug_text(f.get("must")), str(f.get("travel_mode") or ""),
    ])


def near_fingerprint_of(fp):
    return str(fp or "").rsplit("|", 1)[0]


def near_fingerprint(fields):
    """The same trip ignoring how the traveler gets there."""
    return near_fingerprint_of(fingerprint(fields))


# --- example and thin forms -----------------------------------------------------------

_DETAIL_KEYS = ("budget", "who", "must", "when", "interests")


def matches_example(fields, example):
    f = {k: fold(v) for k, v in (fields or {}).items()}
    e = {k: fold(v) for k, v in (example or {}).items()}
    if not f.get("origin") or not f.get("where"):
        return False
    if f.get("origin") != e.get("origin") or f.get("where") != e.get("where"):
        return False
    filled = [k for k in _DETAIL_KEYS if f.get(k)]
    if any(f[k] != e.get(k) for k in filled):
        return False
    same = [k for k in _DETAIL_KEYS if f.get(k) and f[k] == e.get(k)]
    return len(same) >= 4


def thin_form(fields):
    """Nothing but a starting point and a destination (plus defaults)."""
    f = fields or {}
    return parse_nights(f.get("when")) is None and not any(
        str(f.get(k) or "").strip() for k in ("budget", "who", "must")
    )


# --- classification -------------------------------------------------------------------

def classify_fields(fields, context=None, example=None):
    """Tier for a submission before the model runs.

    ``context`` keys, all optional: engaged_ms, admin_ip, starts_10m (starts
    already seen from this visitor in the last 10 minutes), starts_hour,
    saved_hour, repeat_fingerprint (bool), public_fingerprints (set),
    public_near (set).
    """
    f = dict(fields or {})
    ctx = dict(context or {})
    where = str(f.get("where") or "")
    origin = str(f.get("origin") or "")

    # Rate limits first, so a flood costs nothing else.
    if ctx.get("saved_hour", 0) >= _env_int("ASSEMBLE_MAX_SAVED_PER_HOUR", 10):
        return result(REJECTED, ["hourly_cap"])
    if ctx.get("starts_10m", 0) >= _env_int("ASSEMBLE_MAX_PER_10_MIN", 5) or ctx.get("starts_hour", 0) >= _env_int(
        "ASSEMBLE_MAX_PER_HOUR", 15
    ):
        return result(REJECTED, ["rate_limited"])

    # Definitive tests: not saved. Origin is checked only when the traveler
    # sent one, or when the trip is a road trip that has to start somewhere.
    style = str(f.get("trip_style") or "")
    mode = str(f.get("travel_mode") or "")
    origin_required = style == "road_trip_home" or mode == "drive"
    place_fields = [where]
    if origin_required or origin.strip():
        place_fields.append(origin)
    for field in place_fields:
        if is_placeholder(field):
            return result(REJECTED, ["placeholder_location"])
        if not has_letters(field):
            return result(REJECTED, ["not_a_place"])
    if origin.strip() and same_place(origin, where):
        return result(REJECTED, ["same_origin_destination"])
    if example and matches_example(f, example):
        return result(REJECTED, ["example_defaults"])
    for key in ("origin", "where", "budget", "who", "must", "when", "interests", "request"):
        value = str(f.get(key) or "")
        flags = text_flags(value)
        if key in {"origin", "where"} and len(value) > 60 and re.search(r"\bwrite\b", value, re.I) and re.search(
            r"\bprompt\b", value, re.I
        ):
            flags.append("injection")
        if flags:
            return result(REJECTED, ["unsafe_text"], detail=[f"{key}:{flag}" for flag in flags])
    nights = parse_nights(f.get("when"))
    if nights is not None and (nights <= 0 or nights > MAX_NIGHTS):
        return result(REJECTED, ["invalid_nights"])
    if budget_problem(f.get("budget")):
        return result(REJECTED, ["invalid_budget"])
    fp = fingerprint(f)
    if fp in (ctx.get("public_fingerprints") or ()):
        return result(REJECTED, ["duplicate_trip"])
    if ctx.get("repeat_fingerprint"):
        return result(REJECTED, ["repeat_submission"])

    # Soft signals: private.
    private = []
    weak = []
    engaged = ctx.get("engaged_ms")
    if isinstance(engaged, (int, float)) and engaged >= 0:
        if engaged < SHORT_SESSION_MS:
            private.append("short_session")
        elif engaged < FAST_SESSION_MS:
            weak.append("fast_session")
    if ctx.get("starts_10m", 0) >= 2:
        private.append("repeat_ip")
    if ctx.get("admin_ip"):
        private.append("admin_ip")
    if near_fingerprint(f) in (ctx.get("public_near") or ()):
        private.append("near_duplicate")
    if thin_form(f):
        private.append("thin_form")
    if nights is None and not str(f.get("budget") or "").strip():
        weak.append("no_nights_or_budget")
    if not str(f.get("who") or "").strip() and not str(f.get("must") or "").strip():
        weak.append("no_who_or_must")
    if len(weak) >= WEAK_SIGNALS_TO_PRIVATE:
        private.append("multiple_soft_signals")
    if private:
        return result(PRIVATE, private + weak)
    return result(PUBLIC, weak)


def _destination_tokens(where):
    head = fold(str(where or "").split(",")[0])
    return [tok for tok in head.split() if len(tok) > 2 and tok not in {"the", "and", "city", "island", "islands"}]


def mentions_destination(assembly, where):
    tokens = _destination_tokens(where)
    if not tokens:
        return True
    a = assembly or {}
    haystack = fold(" ".join(str(a.get(k) or "") for k in ("location", "title", "summary")))
    return any(tok in haystack for tok in tokens)


def model_nights(assembly):
    a = assembly or {}
    raw = a.get("nights")
    try:
        return int(raw)
    except (TypeError, ValueError):
        pass
    return parse_nights(a.get("length_label"))


def has_substance(assembly):
    a = assembly or {}
    return any(isinstance(a.get(key), list) and a.get(key) for key in ("hotels", "itinerary", "attractions"))


def classify_trip(fields, assembly, field_result=None):
    """Tier after the model returned. Never upgrades a tier decided earlier."""
    start = field_result or classify_fields(fields)
    if start["tier"] == REJECTED:
        return start
    a = assembly if isinstance(assembly, dict) else {}
    reasons = list(start.get("reasons") or [])
    nights = model_nights(a)
    if nights is not None and (nights <= 0 or nights > MAX_NIGHTS):
        return result(REJECTED, reasons + ["invalid_nights"])
    if not has_substance(a):
        return result(REJECTED, reasons + ["empty_output"])
    private = []
    title = str(a.get("title") or "").strip()
    if not title or title.lower() == "your trip assembly":
        private.append("fallback_title")
    if not mentions_destination(a, (fields or {}).get("where")):
        private.append("destination_mismatch")
    if text_flags(title) or text_flags(a.get("location")):
        private.append("model_text_flag")
    if private:
        return result(PRIVATE, reasons + private)
    return result(start["tier"], reasons)


# --- request context ------------------------------------------------------------------

def client_ip(headers, peer=""):
    """Visitor address. Cloudflare's header first (not spoofable), then the first
    X-Forwarded-For hop, which Render sets to the real client, then the socket."""
    for name in ("cf-connecting-ip", "true-client-ip"):
        value = (headers.get(name) or "").strip()
        if value:
            return value
    forwarded = (headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return forwarded or peer or ""


def hash_value(secret_key, kind, value):
    """Keyed hash. Raw IPs and sessions are never stored or logged."""
    if not value:
        return ""
    return hmac.new(secret_key, f"{kind}|{value}".encode("utf-8"), hashlib.sha256).hexdigest()[:20]


def ip_in_cidrs(ip, cidr_text):
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for chunk in re.split(r"[,\s]+", cidr_text or ""):
        if not chunk:
            continue
        try:
            if addr in ipaddress.ip_network(chunk, strict=False):
                return True
        except ValueError:
            continue
    return False


class Limiter:
    """In-memory counters per hashed visitor. They reset on a restart."""

    def __init__(self):
        self._lock = threading.Lock()
        self._starts = {}
        self._saved = {}
        self._prints = {}

    def reset(self):
        with self._lock:
            self._starts.clear()
            self._saved.clear()
            self._prints.clear()

    @staticmethod
    def _recent(stamps, window, now):
        return [t for t in stamps if now - t < window]

    def snapshot(self, key, fp="", now=None):
        now = time.time() if now is None else now
        if not key:
            return {"starts_10m": 0, "starts_hour": 0, "saved_hour": 0, "repeat_fingerprint": False}
        with self._lock:
            starts = self._recent(self._starts.get(key, []), 3600, now)
            saved = self._recent(self._saved.get(key, []), 3600, now)
            prints = {p: t for p, t in self._prints.get(key, {}).items() if now - t < 86400}
        return {
            "starts_10m": len([t for t in starts if now - t < 600]),
            "starts_hour": len(starts),
            "saved_hour": len(saved),
            "repeat_fingerprint": bool(fp) and fp in prints,
        }

    def record_start(self, key, fp="", now=None):
        if not key:
            return
        now = time.time() if now is None else now
        with self._lock:
            self._starts[key] = self._recent(self._starts.get(key, []), 3600, now) + [now]
            if fp:
                prints = {p: t for p, t in self._prints.get(key, {}).items() if now - t < 86400}
                prints[fp] = now
                self._prints[key] = prints
            if len(self._starts) > 5000:
                for stale in [k for k, v in self._starts.items() if not self._recent(v, 3600, now)]:
                    self._starts.pop(stale, None)
                    self._saved.pop(stale, None)
                    self._prints.pop(stale, None)

    def record_saved(self, key, now=None):
        if not key:
            return
        now = time.time() if now is None else now
        with self._lock:
            self._saved[key] = self._recent(self._saved.get(key, []), 3600, now) + [now]


# --- stored visibility and the gone list ----------------------------------------------

def entry_visibility(entry):
    """public or private for an index entry. Entries from before this gate have no
    flag and stay public until a reviewed cleanup says otherwise."""
    value = str((entry or {}).get("visibility") or "").lower()
    return PRIVATE if value == PRIVATE else PUBLIC


def load_listed_slugs(path, key, protected=()):
    """Slugs from a repo JSON list. Curated slugs in the file are ignored."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return frozenset()
    items = data.get(key) if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = list(items)
    if not isinstance(items, list):
        return frozenset()
    protected = set(protected)
    return frozenset(
        str(item).strip().lower() for item in items
        if str(item).strip() and str(item).strip().lower() not in protected
    )


def load_gone(path, protected=()):
    """Slugs that answer 410. Curated slugs in the file are ignored."""
    return load_listed_slugs(path, "gone", protected)


def load_private(path, protected=()):
    """Slugs kept noindex and out of the sitemap, but still served at 200."""
    return load_listed_slugs(path, "private", protected)
