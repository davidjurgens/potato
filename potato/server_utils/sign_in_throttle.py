"""Backoff after repeated failed sign-ins.

``/auth`` and the admin key on ``/admin`` took unlimited guesses, and each
password attempt costs the server a 100k-iteration PBKDF2 hash, so guessing
was also a way to load the CPU. After :data:`MAX_PER_NAME` failures for one
username, or :data:`MAX_PER_ADDRESS` from one address, within
:data:`WINDOW` seconds, further attempts are refused until the oldest
failure ages out. A success clears the username's count.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Optional

WINDOW = 15 * 60
MAX_PER_NAME = 10
MAX_PER_ADDRESS = 50

_failures = defaultdict(deque)
_lock = threading.Lock()


def _prune(q, now):
    while q and now - q[0] >= WINDOW:
        q.popleft()


def wait_seconds(address: str, username: Optional[str] = None,
                 now: Optional[float] = None) -> int:
    """Seconds until another attempt is allowed; 0 when it is allowed now."""
    now = time.monotonic() if now is None else now
    wait = 0
    with _lock:
        for key, limit in ((("addr", address), MAX_PER_ADDRESS),
                           (("name", (username or "").casefold()), MAX_PER_NAME)):
            if not key[1]:
                continue
            q = _failures[key]
            _prune(q, now)
            if len(q) >= limit:
                wait = max(wait, int(WINDOW - (now - q[0])) + 1)
    return wait


def note_failure(address: str, username: Optional[str] = None,
                 now: Optional[float] = None) -> None:
    now = time.monotonic() if now is None else now
    with _lock:
        if address:
            _failures[("addr", address)].append(now)
        if username:
            _failures[("name", username.casefold())].append(now)


def note_success(username: Optional[str]) -> None:
    with _lock:
        if username:
            _failures.pop(("name", username.casefold()), None)


def reset() -> None:
    with _lock:
        _failures.clear()
