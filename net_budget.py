"""A per-render time budget for blocking network lookups.

A page view sets a short window. Inside it, the geocoder and Unsplash may
call out; once the window has passed they answer from cache only and note
what they skipped, so the caller can finish the work in the background and
the next view gets it. Outside any window (background warm-ups, generation
jobs) there is no limit.
"""
import contextvars
import time
from contextlib import contextmanager

_deadline = contextvars.ContextVar("net_deadline", default=None)
_skipped = contextvars.ContextVar("net_skipped", default=None)


class Window:
    def __init__(self):
        self.skipped = []


@contextmanager
def window(seconds):
    """Limit network work to ``seconds``. None means no limit."""
    record = Window()
    deadline = None if seconds is None else time.monotonic() + max(0.0, float(seconds))
    token_d = _deadline.set(deadline)
    token_s = _skipped.set(record.skipped)
    try:
        yield record
    finally:
        _deadline.reset(token_d)
        _skipped.reset(token_s)


def remaining():
    deadline = _deadline.get()
    if deadline is None:
        return None
    return deadline - time.monotonic()


def allowed(cost=0.0):
    """True when a lookup expected to take ``cost`` seconds fits the window."""
    left = remaining()
    return left is None or left > cost


def skip(what):
    """Note a lookup that was left for the background."""
    bucket = _skipped.get()
    if bucket is not None:
        bucket.append(what)
