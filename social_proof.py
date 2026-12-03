"""Saved, shared, and sent trip counts.

One row per visitor per trip per day. The number on the page is the count of
distinct visitors. The anonymous ID is salted and hashed before it is stored.
Raw IPs are never written.
"""
import hashlib
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

# The label is hidden until a trip reaches this many distinct travelers.
# Override with the SOCIAL_PROOF_MIN environment variable. This is the only
# place the default is defined.
SOCIAL_PROOF_MIN = 50
SOCIAL_PROOF_CACHE_SECONDS = 180
SOCIAL_PROOF_RETENTION_DAYS = 400
RATE_PER_MINUTE = 30
RATE_PER_DAY = 120

ACTIONS = {
    "save": frozenset({"save"}),
    "share": frozenset({"native", "copy"}),
    "send": frozenset({"gmail", "whatsapp", "sms", "messenger", "pinterest"}),
}

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,80}$")
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BOT_RE = re.compile(
    r"(googlebot|bingbot|baiduspider|yandexbot|duckduckbot|slurp|"
    r"facebookexternalhit|facebot|twitterbot|linkedinbot|slackbot|telegrambot|"
    r"discordbot|applebot|gptbot|chatgpt-user|claudebot|amazonbot|bytespider|"
    r"petalbot|ahrefsbot|semrushbot|mj12bot|dotbot|rogerbot|embedly|"
    r"pinterestbot|ia_archiver|archive\.org_bot|ccbot|diffbot|screaming frog|"
    r"headlesschrome|phantomjs|selenium|scrapy|python-requests|python-urllib|"
    r"curl/|wget/|httpx/|libwww|go-http-client|"
    r"\bbot\b|\bspider\b|\bcrawler\b)",
    re.I,
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
    slug TEXT NOT NULL,
    visitor_hash TEXT NOT NULL,
    day TEXT NOT NULL,
    action TEXT NOT NULL,
    channel TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (slug, visitor_hash, day)
);
CREATE INDEX IF NOT EXISTS actions_slug ON actions(slug);
CREATE INDEX IF NOT EXISTS actions_day ON actions(day);
"""

_lock = threading.Lock()
_conn = None
_conn_path = None
_rates = {}
_last_prune = 0.0
_cache_lock = threading.Lock()
_cache = {"expires": 0.0, "counts": {}}


def minimum():
    """Effective threshold. SOCIAL_PROOF_MIN overrides the default when it is an integer."""
    raw = os.getenv("SOCIAL_PROOF_MIN")
    if raw is None or not str(raw).strip():
        return SOCIAL_PROOF_MIN
    try:
        value = int(str(raw).strip())
    except ValueError:
        return SOCIAL_PROOF_MIN
    if value < 0:
        return SOCIAL_PROOF_MIN
    return value


def label_visible(count):
    return count > 0 and count >= minimum()


_DEFAULT_PAGES_DIR = "/opt/render/project/src/pages"


def db_path():
    """SQLite file on the persistent pages disk, unless SOCIAL_PROOF_DB is set."""
    override = (os.getenv("SOCIAL_PROOF_DB") or "").strip()
    if override:
        return override
    pages = (os.getenv("PAGES_DIR") or "").strip() or _DEFAULT_PAGES_DIR
    if pages:
        return os.path.join(pages, "social_proof.sqlite")
    return os.path.join(tempfile.gettempdir(), "social_proof.sqlite")


def _salt_path():
    return db_path() + ".salt"


def _salt():
    env = (os.getenv("SOCIAL_PROOF_SALT") or "").strip()
    if env:
        return env
    path = _salt_path()
    try:
        with open(path, encoding="utf-8") as handle:
            stored = handle.read().strip()
        if stored:
            return stored
    except OSError:
        pass
    value = secrets.token_hex(32)
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=directory or ".", prefix=".salt-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return value


def valid_id(value):
    return bool(_ID_RE.fullmatch(str(value or "").strip()))


def is_bot(user_agent):
    """Missing, tiny, or crawler user agents. In-app browsers that identify as Mozilla stay."""
    ua = (user_agent or "").strip()
    if len(ua) < 10:
        return True
    if _BOT_RE.search(ua):
        return True
    # Link-preview fetchers. A WhatsApp in-app browser also sends Mozilla.
    if re.search(r"WhatsApp/\d", ua, re.I) and "mozilla" not in ua.lower():
        return True
    return False


def hash_id(anon_id):
    material = (_salt() + ":" + str(anon_id).strip()).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _connect():
    global _conn, _conn_path
    path = db_path()
    if _conn is not None and _conn_path == path:
        return _conn
    if _conn is not None:
        try:
            _conn.close()
        except sqlite3.Error:
            pass
        _conn = None
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5, check_same_thread=False, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(_SCHEMA)
    _conn = conn
    _conn_path = path
    return conn


def _invalidate():
    with _cache_lock:
        _cache["expires"] = 0.0
        _cache["counts"] = {}


def _limited(visitor_hash):
    now = time.monotonic()
    window = [stamp for stamp in _rates.get(visitor_hash, []) if now - stamp < 86400]
    recent = sum(1 for stamp in window if now - stamp < 60)
    if recent >= RATE_PER_MINUTE or len(window) >= RATE_PER_DAY:
        _rates[visitor_hash] = window
        return True
    window.append(now)
    _rates[visitor_hash] = window
    if len(_rates) > 5000:
        stale = [key for key, stamps in _rates.items() if not stamps or now - stamps[-1] > 86400]
        for key in stale:
            _rates.pop(key, None)
    return False


def _maybe_prune(conn):
    global _last_prune
    now = time.monotonic()
    if now - _last_prune < 3600:
        return
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=SOCIAL_PROOF_RETENTION_DAYS)).isoformat()
    conn.execute("DELETE FROM actions WHERE day < ?", (cutoff,))
    _last_prune = now


def _count(conn, slug):
    row = conn.execute(
        "SELECT COUNT(DISTINCT visitor_hash) FROM actions WHERE slug = ?",
        (slug,),
    ).fetchone()
    return int(row[0] if row else 0)


def record(slug, anon_id, action, channel, day=None):
    """Store one action. counted is true only when this visitor is new for this trip today."""
    action = str(action or "").strip().lower()
    channel = str(channel or "").strip().lower()
    if action not in ACTIONS or channel not in ACTIONS[action]:
        return {"counted": False, "reason": "bad_request", "travelers": 0}
    if not valid_id(anon_id):
        return {"counted": False, "reason": "missing_id", "travelers": 0}
    if day is None:
        day = datetime.now(timezone.utc).date().isoformat()
    elif not _DAY_RE.fullmatch(day):
        return {"counted": False, "reason": "bad_request", "travelers": 0}
    visitor = hash_id(anon_id)
    with _lock:
        conn = _connect()
        if _limited(visitor):
            return {"counted": False, "reason": "rate_limited", "travelers": _count(conn, slug)}
        try:
            conn.execute("BEGIN IMMEDIATE")
            _maybe_prune(conn)
            cursor = conn.execute(
                "INSERT OR IGNORE INTO actions (slug, visitor_hash, day, action, channel, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (slug, visitor, day, action, channel, int(time.time())),
            )
            inserted = cursor.rowcount == 1
            travelers = _count(conn, slug)
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    if inserted:
        _invalidate()
    return {
        "counted": inserted,
        "reason": "recorded" if inserted else "duplicate",
        "travelers": travelers,
    }


def all_counts():
    """Distinct travelers per slug. Cached in memory for a few minutes."""
    now = time.monotonic()
    with _cache_lock:
        if now < _cache["expires"]:
            return dict(_cache["counts"])
    with _lock:
        conn = _connect()
        rows = conn.execute(
            "SELECT slug, COUNT(DISTINCT visitor_hash) FROM actions GROUP BY slug"
        ).fetchall()
    counts = {row[0]: int(row[1]) for row in rows}
    with _cache_lock:
        _cache["counts"] = counts
        _cache["expires"] = time.monotonic() + SOCIAL_PROOF_CACHE_SECONDS
    return dict(counts)


def traveler_count(slug):
    return int(all_counts().get(slug) or 0)


def reset():
    """Drop stored actions and the in-memory cache. Used by tests."""
    global _last_prune
    with _lock:
        conn = _connect()
        conn.execute("DELETE FROM actions")
        _rates.clear()
        _last_prune = 0.0
    _invalidate()
