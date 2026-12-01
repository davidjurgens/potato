"""
Per-principal rate limits for the live MCP surface.

An agent in a loop can call a tool thousands of times a minute, and every
`submit_annotation` is a disk write. Two token buckets per credential, one for
every call and one for writes, refill continuously. Over the limit, the call is
refused with 429 and the number of seconds until it would succeed, which an
agent can act on.

In-process: each Gunicorn worker counts its own calls, so the effective limit
is the configured one times the worker count. That is a ceiling on runaway
loops, not a quota.
"""

from __future__ import annotations

import threading
import time
from typing import Dict, Optional, Tuple

DEFAULT_CALLS_PER_MINUTE = 600
DEFAULT_WRITES_PER_MINUTE = 120

_LOCK = threading.Lock()
_BUCKETS: Dict[Tuple[str, str], Tuple[float, float]] = {}


def _take(key: Tuple[str, str], per_minute: float, now: float) -> Optional[float]:
    """Spend one token. None if allowed, else seconds until one is free."""
    if per_minute <= 0:
        return None
    capacity = float(per_minute)
    rate = per_minute / 60.0
    tokens, stamp = _BUCKETS.get(key, (capacity, now))
    tokens = min(capacity, tokens + (now - stamp) * rate)
    if tokens >= 1.0:
        _BUCKETS[key] = (tokens - 1.0, now)
        return None
    _BUCKETS[key] = (tokens, now)
    return round((1.0 - tokens) / rate, 2)


def check(principal_name: str, settings: Dict, write: bool,
          now: Optional[float] = None) -> Optional[Tuple[str, float]]:
    """None if the call may proceed, else (which limit, retry_after seconds)."""
    limits = (settings or {}).get("rate_limit") or {}
    now = time.monotonic() if now is None else now
    calls = limits.get("calls_per_minute", DEFAULT_CALLS_PER_MINUTE)
    writes = limits.get("writes_per_minute", DEFAULT_WRITES_PER_MINUTE)
    with _LOCK:
        wait = _take((principal_name, "calls"), float(calls or 0), now)
        if wait is not None:
            return "calls_per_minute", wait
        if write:
            wait = _take((principal_name, "writes"), float(writes or 0), now)
            if wait is not None:
                return "writes_per_minute", wait
    return None


def reset() -> None:
    """Forget every bucket. For tests."""
    with _LOCK:
        _BUCKETS.clear()
