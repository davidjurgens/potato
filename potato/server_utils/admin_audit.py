"""
Audit log of admin actions: who exported, who changed assignment, who
edited the config.

Every request the admin permission floor classifies as an admin write or an
export (admin_permissions.required_permission) is appended to a JSON-lines
file once it has been answered, with the actor, how they authenticated, the
route, the outcome, and the request's identifying arguments (item, user,
format; never values such as passwords or config contents).

On by default, at ``admin_audit.jsonl`` in the output directory
(``output_annotation_dir``). ``admin_audit_log: false`` turns it off; a
string is the file path (relative to task_dir).

The actor is as specific as the request allows: a personal API token or a
signed-in admin names a person; the shared admin key names nobody, so those
entries read ``admin_api_key`` (with the session's username, if any).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_FILE = "admin_audit.jsonl"
_LOCK = threading.Lock()

#: Arguments worth recording: they say what was acted on. Anything else
#: (passwords, tokens, config bodies, free text) stays out.
_KEEP = ("instance_id", "instance_ids", "user_id", "user_ids", "username", "user",
         "format", "export_format", "schema", "action", "reason", "id", "name",
         "assignment_strategy", "kind", "scope")


def log_path(config: dict) -> Optional[str]:
    """Where the log goes: ``admin_audit.jsonl`` in the output directory
    (beside the annotations and the account roster, and so out of version
    control wherever annotation_output is), or a configured path, relative
    to task_dir. None when it is off."""
    setting = config.get("admin_audit_log", True)
    if setting is False or setting is None:
        return None
    task_dir = config.get("task_dir", ".")
    default = os.path.join(config.get("output_annotation_dir") or task_dir, DEFAULT_FILE)
    if isinstance(setting, str) and setting.strip():
        if os.path.isabs(setting):
            return setting          # an operator's explicit choice
        # A relative path stays inside the task directory.
        root = os.path.realpath(task_dir)
        target = os.path.realpath(os.path.join(task_dir, setting))
        if target == root or not target.startswith(root + os.sep):
            logger.warning("admin_audit_log %r leaves the task directory; "
                           "writing %s instead", setting, default)
            return default
        return target
    return default


#: Longest free-text value kept; a name or a reason, not a document.
_MAX_TEXT = 200

#: Longest line written. Past it the arguments are left out.
_MAX_LINE = 16384


_SHAPES = None


def _key_shapes():
    """The deploy preflight's provider-key shapes, found anywhere in a
    string (its own search pattern is bytes, for scanning files)."""
    global _SHAPES
    if _SHAPES is None:
        import re
        try:
            from potato.deploy.preflight import _SECRET_VALUE_SHAPES
            _SHAPES = re.compile("|".join(p.pattern.strip("^$") for p in _SECRET_VALUE_SHAPES))
        except Exception:  # noqa: BLE001
            _SHAPES = re.compile(r"(?!x)x")
    return _SHAPES


def _clean(value: Any, depth: int = 0) -> Any:
    """A value fit for the log: credential-shaped strings redacted (a key
    pasted into a name field is still a key), long text cut. Only scalars
    and flat lists of them are kept: an object is a body, not an identifier,
    and is written as a placeholder wherever it sits."""
    if isinstance(value, (list, tuple)):
        if depth:
            return "[list]"
        return [_clean(v, depth + 1) for v in value[:50]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if not isinstance(value, str):
        return "[object]"
    if "potato_pat_" in value:
        return "[redacted]"
    if _key_shapes().search(value):
        return "[redacted]"
    return value if len(value) <= _MAX_TEXT else value[:_MAX_TEXT] + "..."


def _args(request) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key in _KEEP:
        value = request.args.get(key)
        if value is not None:
            out[key] = _clean(value)
    data = request.get_json(silent=True) if request.is_json else None
    if isinstance(data, dict):
        for key in _KEEP:
            if key in data and not isinstance(data[key], dict):
                out[key] = _clean(data[key])
        if request.endpoint == "admin_api_config":
            # Which settings changed, not what they were set to.
            out["keys"] = [_clean(str(k)) for k in sorted(data.keys(), key=str)[:50]]
    elif request.form:
        for key in _KEEP:
            if key in request.form:
                out[key] = _clean(request.form.get(key))
    return out


def _actor(request, session) -> Dict[str, Any]:
    from flask import g
    token = getattr(g, "potato_token", None)
    if token is not None:
        return {"actor": token["username"], "via": "token", "token": token["name"]}
    username = session.get("username")
    if _admin_key_valid(request, session):
        entry = {"actor": "admin_api_key", "via": "admin_key"}
        if username:
            entry["session_user"] = username
        return entry
    # A key that does not match names nobody: the caller is whoever the
    # session says, and a stranger with a made-up key is still unknown.
    if username:
        return {"actor": username, "via": "session"}
    return {"actor": "unknown", "via": "none"}


def _admin_key_valid(request, session) -> bool:
    """True when the request carries the configured admin key, by header or
    by a session that presented it."""
    import hmac
    try:
        from potato.server_utils.admin_key import get_admin_api_key, session_admin_key
        from potato.server_utils.config_module import config
        expected = get_admin_api_key(config)
        if not expected:
            return False
        presented = request.headers.get("X-API-Key")
        if presented and hmac.compare_digest(str(presented), str(expected)):
            return True
        return session_admin_key(session, config) is not None
    except Exception:  # noqa: BLE001 - no key configured
        return False


def record_admin_action(response):
    """``after_request`` hook."""
    from flask import current_app, request, session
    try:
        from potato.server_utils.admin_permissions import required_permission
        from potato.server_utils.config_module import config
        view = current_app.view_functions.get(request.endpoint) if request.endpoint else None
        needed = required_permission(request.endpoint, request.method, request.path, view)
        if needed is None:
            return response
        path = log_path(config)
        if path is None:
            return response
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            **_actor(request, session),
            "method": request.method, "path": request.path,
            "endpoint": request.endpoint, "permission": str(getattr(needed, "value", needed)),
            "status": response.status_code,
            "ip": request.remote_addr,
        }
        if entry["actor"] == "unknown" and response.status_code in (401, 403):
            # Anyone can send these; a line each would let a stranger grow
            # the file without bound. A refusal of a known caller is kept.
            return response
        args = _args(request)
        if args:
            entry["args"] = args
        line = json.dumps(entry, ensure_ascii=False, default=str)
        if len(line) > _MAX_LINE:
            # Fifty long names would still fit; anything bigger is a body.
            entry.pop("args", None)
            entry["args_dropped"] = True
            line = json.dumps(entry, ensure_ascii=False, default=str)
        with _LOCK:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            # 0600: the log holds usernames and addresses.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:  # noqa: BLE001 - never fail the request over its log line
        logger.exception("admin audit: could not record %s %s", request.method, request.path)
    return response


def read_entries(config: dict, limit: int = 200, actor: Optional[str] = None) -> List[dict]:
    """The newest entries, newest first."""
    path = log_path(config)
    if path is None or not os.path.exists(path):
        return []
    out = []
    for line in _lines_from_end(path):
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if actor and entry.get("actor") != actor and entry.get("session_user") != actor:
            continue
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def _lines_from_end(path: str, block: int = 65536):
    """The file's lines, last first, read a block at a time from the end, so
    showing the newest entries does not load a log of any size whole."""
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        pos = handle.tell()
        tail = b""
        while pos > 0:
            step = min(block, pos)
            pos -= step
            handle.seek(pos)
            chunk = handle.read(step) + tail
            parts = chunk.split(b"\n")
            tail = parts[0]
            for raw in reversed(parts[1:]):
                if raw.strip():
                    yield raw.decode("utf-8", errors="replace")
        if tail.strip():
            yield tail.decode("utf-8", errors="replace")


def install(app) -> None:
    if getattr(app, "_potato_admin_audit", False):
        return
    app._potato_admin_audit = True
    app.after_request(record_admin_action)


from flask import Blueprint, jsonify, request  # noqa: E402

admin_audit_bp = Blueprint("admin_audit", __name__)


@admin_audit_bp.route("/admin/api/audit_log", methods=["GET"])
def audit_log():
    """Newest admin actions first. Query: ``limit`` (max 1000), ``actor``."""
    from potato.admin import admin_dashboard
    if not admin_dashboard.check_admin_access():
        return jsonify({"error": "Admin access required"}), 403
    from potato.server_utils.config_module import config
    try:
        limit = max(1, min(int(request.args.get("limit", 200)), 1000))
    except (TypeError, ValueError):
        limit = 200
    path = log_path(config)
    return jsonify({
        "enabled": path is not None,
        "entries": read_entries(config, limit=limit, actor=request.args.get("actor") or None),
    })
