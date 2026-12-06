"""Ending a user's sessions on the server side.

The session is a signed cookie, so logging out or resetting a password only
ever dropped the copy in the browser that asked. A copy taken earlier (a
shared machine, a proxy log, a HAR file) went on working until it expired.

Each session is stamped with the time it signed in, on the response that
signs it in. Logging out and changing a password record a revocation time
for that user, and a session stamped before it, or not stamped at all (a
cookie from before this existed), is cleared on its next request. Revocations are
kept in ``<task_dir>/session_revocations.json`` so a restart does not undo
them.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Dict, Optional

_STAMP = "signed_in_at"
_FILE = "session_revocations.json"

_revoked: Dict[str, float] = {}
_loaded_from: Optional[tuple] = None
_lock = threading.Lock()


def _path(config) -> Optional[str]:
    task_dir = (config or {}).get("task_dir")
    return os.path.join(task_dir, _FILE) if task_dir else None


def _load(config) -> None:
    """Read the revocations file when it is new or has changed. Keyed on its
    modification time, so with several worker processes a logout served by
    one reaches the others on their next request."""
    global _loaded_from, _revoked
    path = _path(config)
    try:
        mtime = os.path.getmtime(path) if path else None
    except OSError:
        mtime = None
    key = (path, mtime)
    if key == _loaded_from:
        return
    _loaded_from = key
    _revoked = {}
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            _revoked = {str(k): float(v) for k, v in (data or {}).items()}
        except (OSError, ValueError, TypeError):
            _revoked = {}


def revoke(config, username: str) -> None:
    """End every session ``username`` has now, everywhere."""
    if not username:
        return
    with _lock:
        _load(config)
        _revoked[str(username)] = time.time()
        path = _path(config)
        if path:
            try:
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(_revoked, f)
                os.replace(tmp, path)
            except OSError:
                pass


def stamp_sign_in(response):
    """``after_request`` hook: stamp a session that has just signed in.

    On the response that sets the username, so every copy of the cookie
    carries the stamp. Stamped on its next request instead, the cookie from
    the sign-in response itself had none and outlived a later logout.
    """
    from flask import request, session
    if request.path.startswith("/static/") or request.endpoint == "static":
        return response
    if session.get("username") and session.get(_STAMP) is None:
        session[_STAMP] = time.time()
    return response


def session_gate(config):
    """A ``before_request`` hook for ``config``: stamp new sessions, clear
    revoked ones."""
    def gate():
        from flask import jsonify, redirect, request, session
        # Static files never touch the session: stamping it there would set
        # a cookie on a cacheable response.
        if request.path.startswith("/static/") or request.endpoint == "static":
            return None
        username = session.get("username")
        if not username:
            return None
        stamp = session.get(_STAMP)
        with _lock:
            _load(config)
            revoked_at = _revoked.get(str(username))
        if stamp is None and revoked_at is None:
            # Signed in before stamps existed, and never revoked since.
            session[_STAMP] = time.time()
            return None
        if revoked_at is not None and (stamp is None or float(stamp) < revoked_at):
            session.clear()
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"error": "You were signed out. Sign in again."}), 401
            return redirect(request.script_root + "/")
        return None
    return gate
