"""
Personal API tokens: a script acting as one named person.

The shared admin key is a superuser and names nobody, and the MCP agent
tokens act as declared machine annotators ("there is no way to write as a
person"). A researcher's analysis script, or a coder's own tooling, needs to
read and save as *that coder*, under that coder's role. That is what these
are.

A token is ``potato_pat_<random>``. Only its SHA-256 digest is stored, in the
project database (``user_api_tokens``); the plaintext is shown once, when it
is created. Sent as ``Authorization: Bearer <token>``, it signs the request
in as its owner for that request only: no session cookie is issued, and the
owner's role decides what the request may do, exactly as for the owner's
browser. A token can be read-only (GET/HEAD only), has an expiry, and is
revoked by its owner or an admin.

Off unless ``api_tokens.enabled: true``.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
import uuid
from typing import Any, Dict, List, Optional

from potato.persistence import Migration, get_db, register_migration

PREFIX = "potato_pat_"
DEFAULT_DAYS = 90
MAX_DAYS_DEFAULT = 365

_MIGRATION = Migration(
    name="0001_user_api_tokens",
    sql="""
    CREATE TABLE IF NOT EXISTS user_api_tokens (
        id            TEXT PRIMARY KEY,
        username      TEXT NOT NULL,
        name          TEXT NOT NULL,
        digest        TEXT NOT NULL UNIQUE,
        hint          TEXT NOT NULL,       -- last four characters, to tell tokens apart
        read_only     INTEGER NOT NULL DEFAULT 0,
        created_at    REAL NOT NULL,
        expires_at    REAL NOT NULL,
        last_used_at  REAL,
        revoked_at    REAL,
        revoked_by    TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_user_api_tokens_user ON user_api_tokens (username);
    """,
)
register_migration(_MIGRATION)


class TokenError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def settings(config: dict) -> Dict[str, Any]:
    raw = config.get("api_tokens")
    raw = raw if isinstance(raw, dict) else {}
    try:
        max_days = int(raw.get("max_days", MAX_DAYS_DEFAULT))
    except (TypeError, ValueError):
        max_days = MAX_DAYS_DEFAULT
    return {"enabled": bool(raw.get("enabled", False)), "max_days": max(1, max_days)}


def enabled(config: dict) -> bool:
    return settings(config)["enabled"]


def _db(config: dict):
    register_migration(_MIGRATION)
    return get_db(config.get("task_dir", "."))


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _public(row) -> Dict[str, Any]:
    now = time.time()
    return {
        "id": row["id"], "username": row["username"], "name": row["name"],
        "hint": row["hint"], "read_only": bool(row["read_only"]),
        "created_at": row["created_at"], "expires_at": row["expires_at"],
        "last_used_at": row["last_used_at"],
        "revoked": row["revoked_at"] is not None,
        "expired": row["expires_at"] <= now,
    }


def create(config: dict, *, username: str, name: str, days: Optional[int] = None,
           read_only: bool = False) -> Dict[str, Any]:
    """Create a token for ``username``. Returns its record plus ``token``,
    the only time the plaintext exists outside the caller."""
    if name is not None and not isinstance(name, str):
        raise TokenError("name must be text")
    name = (name or "").strip()
    if not name:
        raise TokenError("Give the token a name, so you can tell it apart later")
    if len(name) > 80:
        raise TokenError("Token names are at most 80 characters")
    max_days = settings(config)["max_days"]
    if isinstance(days, bool):
        raise TokenError("days must be a whole number")
    try:
        days = int(days if days is not None else min(DEFAULT_DAYS, max_days))
    except (TypeError, ValueError, OverflowError):
        raise TokenError("days must be a whole number")
    if days < 1 or days > max_days:
        raise TokenError(f"days must be between 1 and {max_days} (api_tokens.max_days)")
    token = PREFIX + secrets.token_urlsafe(32)
    now = time.time()
    row = {"id": uuid.uuid4().hex, "username": username, "name": name,
           "digest": _digest(token), "hint": token[-4:],
           "read_only": 1 if read_only else 0, "created_at": now,
           "expires_at": now + days * 86400}
    conn = _db(config)
    conn.execute(
        "INSERT INTO user_api_tokens (id, username, name, digest, hint, read_only, "
        "created_at, expires_at) VALUES (:id, :username, :name, :digest, :hint, "
        ":read_only, :created_at, :expires_at)", row)
    conn.commit()
    record = _public(dict(row, last_used_at=None, revoked_at=None))
    record["token"] = token
    return record


def list_tokens(config: dict, username: Optional[str] = None) -> List[Dict[str, Any]]:
    """One user's tokens, or everyone's when ``username`` is None."""
    conn = _db(config)
    if username is None:
        rows = conn.execute(
            "SELECT * FROM user_api_tokens ORDER BY created_at DESC").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM user_api_tokens WHERE username = ? ORDER BY created_at DESC",
            (username,)).fetchall()
    return [_public(r) for r in rows]


def revoke(config: dict, token_id: str, *, by: str,
           owner: Optional[str] = None) -> Dict[str, Any]:
    """Revoke a token. With ``owner``, only a token of that user's."""
    conn = _db(config)
    row = conn.execute("SELECT * FROM user_api_tokens WHERE id = ?", (token_id,)).fetchone()
    if row is None or (owner is not None and row["username"] != owner):
        raise TokenError("No such token", 404)
    if row["revoked_at"] is None:
        conn.execute("UPDATE user_api_tokens SET revoked_at = ?, revoked_by = ? WHERE id = ?",
                     (time.time(), by, token_id))
        conn.commit()
        row = conn.execute("SELECT * FROM user_api_tokens WHERE id = ?", (token_id,)).fetchone()
    return _public(row)


def revoke_all_for_user(config: dict, username: str, *, by: str) -> int:
    """Revoke every live token of ``username``: a password change or reset
    usually follows a suspected leak, and a token signed in with the old
    credentials should not outlive it. Returns how many were revoked. A
    no-op when the tokens table has never been created."""
    if not username:
        return 0
    try:
        conn = _db(config)
        cur = conn.execute(
            "UPDATE user_api_tokens SET revoked_at = ?, revoked_by = ? "
            "WHERE username = ? AND revoked_at IS NULL",
            (time.time(), by, username))
        conn.commit()
        return cur.rowcount or 0
    except Exception:  # noqa: BLE001 - no project database: no tokens
        return 0


def verify(config: dict, presented: Optional[str]) -> Optional[Dict[str, Any]]:
    """The live token record for ``presented``, or None. Looked up by
    digest (a digest reveals nothing about which tokens exist), then
    compared in constant time."""
    if not presented or not presented.startswith(PREFIX):
        return None
    digest = _digest(presented)
    conn = _db(config)
    row = conn.execute("SELECT * FROM user_api_tokens WHERE digest = ?", (digest,)).fetchone()
    if row is None or not hmac.compare_digest(row["digest"], digest):
        return None
    if row["revoked_at"] is not None or row["expires_at"] <= time.time():
        return None
    now = time.time()
    # Recorded at most once a minute: every request would otherwise be a write.
    if row["last_used_at"] is None or now - row["last_used_at"] > 60:
        conn.execute("UPDATE user_api_tokens SET last_used_at = ? WHERE id = ?",
                     (now, row["id"]))
        conn.commit()
    return _public(row)


def bearer(headers) -> Optional[str]:
    """A personal token from ``Authorization: Bearer``, or None. Other
    bearer tokens (the MCP agent tokens) are left to their own routes."""
    value = (headers.get("Authorization") or "").strip()
    if value[:7].lower() != "bearer ":
        return None
    token = value[7:].strip()
    return token if token.startswith(PREFIX) else None


_READ_METHODS = ("GET", "HEAD", "OPTIONS")


def token_auth_gate():
    """``before_request``: sign a request carrying a personal token in as
    its owner, for that request only. A token that is not valid is a 401,
    never a silent fall back to the cookie."""
    from flask import g, jsonify, request, session
    presented = bearer(request.headers)
    if presented is None:
        return None
    from potato.server_utils.config_module import config
    if not enabled(config):
        return jsonify({"error": "Personal API tokens are not enabled on this server.",
                        "hint": "Set api_tokens.enabled: true."}), 401
    record = verify(config, presented)
    if record is None:
        return jsonify({"error": "This API token is not valid: unknown, expired or revoked."}), 401
    if record["read_only"] and request.method not in _READ_METHODS:
        return jsonify({"error": "This API token is read-only."}), 403
    from datetime import datetime, timezone
    from potato.server_utils.session_revocation import _STAMP
    session.clear()
    session["username"] = record["username"]
    session["last_seen_at"] = datetime.now(timezone.utc)
    session[_STAMP] = time.time()
    g.potato_token = record
    return None


def install(app) -> None:
    """Run the gate before every other request hook."""
    if getattr(app, "_potato_token_auth", False):
        return
    app._potato_token_auth = True
    app.before_request_funcs.setdefault(None, []).insert(0, token_auth_gate)


def suppress_token_cookies(app) -> None:
    """Never write a session cookie for a token-authenticated request.

    A subclass of whatever session interface is installed, as
    static_assets does, so it must run after every other replacement of
    app.session_interface (the end of configure_routes)."""
    installed = app.session_interface
    if getattr(installed, "_potato_token_aware", False):
        return

    class _TokenAwareSessionInterface(type(installed)):
        _potato_token_aware = True

        def save_session(self, flask_app, sess, response):
            from flask import g, has_request_context
            if has_request_context() and getattr(g, "potato_token", None) is not None:
                return None
            return super().save_session(flask_app, sess, response)

    app.session_interface = _TokenAwareSessionInterface()
