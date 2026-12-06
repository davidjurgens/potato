"""A per-user limit on the AI requests an annotator's page can make.

The AI routes an annotator reaches (hints, option highlights, critique,
chat, process-reward prelabels, Boundary Lab probes, the assistant) call a
paid model, and ``ai_budget.cap_usd`` is checked only on admin batch runs.
With the hint cache off (the default), a loop on ``/get_ai_suggestion`` was
one model call per request, and critique put client-sent objects in its
cache key, so every request missed. One account could spend the study's
budget. Waveform generation and think-aloud transcription cost the server
the same way and share the limit.

:func:`ai_rate_limit` runs before every request and allows each signed-in
user ``ai_requests_per_minute`` (default 120) calls across these endpoints,
in a sliding minute. 0 turns the limit off. Over the limit is a 429 with
``Retry-After``.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

#: Endpoints that can reach a model on an annotator's request.
AI_ENDPOINTS = frozenset({
    "get_ai_suggestion",
    "get_option_highlights",
    "trigger_option_highlight_prefetch",
    "critique_annotations",
    "ai_assistant",
    "chat_send",
    "prm_prelabel",
    "boundary.probe",
    # Not a model, but the same shape: each call can make the server fetch
    # up to 50 MB and run a subprocess, or transcribe 10 MB of audio, and a
    # query string defeated the waveform cache.
    "generate_waveform",
    "generate_video_waveform",
    "thinkaloud.chunk",
})

DEFAULT_PER_MINUTE = 120
_WINDOW = 60.0

_calls = defaultdict(deque)
_lock = threading.Lock()


def _limit() -> int:
    try:
        from potato.server_utils.config_module import config
        value = config.get("ai_requests_per_minute", DEFAULT_PER_MINUTE)
        return max(0, int(value))
    except Exception:  # noqa: BLE001 - no config: the default
        return DEFAULT_PER_MINUTE


def allow(username: str, now: float = None, limit: int = None):
    """``(True, 0)`` and record the call, or ``(False, seconds_to_wait)``."""
    limit = _limit() if limit is None else limit
    if limit <= 0:
        return True, 0
    now = time.monotonic() if now is None else now
    with _lock:
        calls = _calls[username]
        while calls and now - calls[0] >= _WINDOW:
            calls.popleft()
        if len(calls) >= limit:
            return False, max(1, int(_WINDOW - (now - calls[0])) + 1)
        calls.append(now)
        return True, 0


def reset() -> None:
    with _lock:
        _calls.clear()


def ai_rate_limit():
    """``before_request`` hook: 429 past the per-user AI request limit."""
    from flask import jsonify, request, session

    if request.endpoint not in AI_ENDPOINTS:
        return None
    username = session.get("username")
    if not username:
        return None  # the route's own login check answers
    ok, wait = allow(username)
    if ok:
        return None
    response = jsonify({"error": "Too many AI requests. Wait a minute and try again."})
    response.status_code = 429
    response.headers["Retry-After"] = str(wait)
    return response
