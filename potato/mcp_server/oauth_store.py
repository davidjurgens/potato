"""
Storage for the study's OAuth grants: clients, grants, codes and tokens.

One SQLite file, `<task_dir>/mcp_oauth.sqlite`, through `potato.persistence`,
so every Gunicorn worker sees the same grants. Nothing secret is stored: codes
and tokens are kept as SHA-256 digests, and a token is looked up by its digest.
A token is 256 random bits, so the lookup leaks nothing a timing attack could
use.

A grant is what the admin approved on the consent page: one connector, one
machine annotator (or none), one role, a tool subset and an expiry. Codes and
tokens hang off a grant, and revoking the grant ends all of them at once.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any, Dict, List, Optional

from potato.persistence import Migration, get_db, register_migration

DATABASE = "mcp_oauth"

_MIGRATION = Migration(
    name="0001_mcp_oauth",
    database=DATABASE,
    sql="""
    CREATE TABLE IF NOT EXISTS oauth_clients (
        client_id    TEXT PRIMARY KEY,
        metadata     TEXT NOT NULL,
        dynamic      INTEGER NOT NULL DEFAULT 0,
        fetched_at   REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS oauth_grants (
        grant_id     TEXT PRIMARY KEY,
        client_id    TEXT NOT NULL,
        client_name  TEXT,
        machine_id   TEXT,
        role         TEXT NOT NULL,
        tools        TEXT,
        created_at   REAL NOT NULL,
        expires_at   REAL NOT NULL,
        revoked_at   REAL,
        approved_by  TEXT,
        last_used_at REAL
    );
    CREATE TABLE IF NOT EXISTS oauth_codes (
        code_hash      TEXT PRIMARY KEY,
        grant_id       TEXT NOT NULL,
        client_id      TEXT NOT NULL,
        redirect_uri   TEXT NOT NULL,
        code_challenge TEXT NOT NULL,
        resource       TEXT,
        expires_at     REAL NOT NULL,
        used_at        REAL
    );
    CREATE TABLE IF NOT EXISTS oauth_tokens (
        token_hash   TEXT PRIMARY KEY,
        grant_id     TEXT NOT NULL,
        kind         TEXT NOT NULL,
        expires_at   REAL NOT NULL,
        used_at      REAL,
        revoked_at   REAL
    );
    CREATE INDEX IF NOT EXISTS idx_oauth_tokens_grant ON oauth_tokens (grant_id);
    """,
)

register_migration(_MIGRATION)

CODE_SECONDS = 60
DEFAULT_ACCESS_MINUTES = 60


def _db(config: Dict[str, Any]):
    register_migration(_MIGRATION)
    return get_db(config.get("task_dir") or ".", DATABASE)


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _now() -> float:
    return time.time()


# ------------------------------------------------------------------ clients --

#: How long a client nobody approved is kept.
UNAPPROVED_CLIENT_SECONDS = 86400


def save_client(config, client_id: str, metadata: Dict[str, Any],
                dynamic: bool = False) -> None:
    db = _db(config)
    with db:
        db.execute(
            "INSERT OR REPLACE INTO oauth_clients (client_id, metadata, dynamic, fetched_at) "
            "VALUES (?, ?, ?, ?)",
            (client_id, json.dumps(metadata), int(dynamic), _now()))
        # Rows are written for anyone who reaches the sign-in page or
        # registers; one no admin approved within a day is dropped.
        db.execute(
            "DELETE FROM oauth_clients WHERE fetched_at < ? AND client_id NOT IN "
            "(SELECT client_id FROM oauth_grants)", (_now() - UNAPPROVED_CLIENT_SECONDS,))


def recent_dynamic_clients(config, seconds: float) -> int:
    """How many clients registered themselves in the last `seconds`."""
    row = _db(config).execute(
        "SELECT COUNT(*) AS n FROM oauth_clients WHERE dynamic = 1 AND fetched_at > ?",
        (_now() - seconds,)).fetchone()
    return int(row["n"])


def get_client(config, client_id: str) -> Optional[Dict[str, Any]]:
    row = _db(config).execute(
        "SELECT metadata, dynamic, fetched_at FROM oauth_clients WHERE client_id = ?",
        (client_id,)).fetchone()
    if row is None:
        return None
    out = json.loads(row["metadata"])
    out["_dynamic"] = bool(row["dynamic"])
    out["_fetched_at"] = row["fetched_at"]
    return out


# ------------------------------------------------------------------- grants --

def create_grant(config, *, client_id: str, client_name: str,
                 machine_id: Optional[str], role: str,
                 tools: Optional[List[str]], days: float,
                 approved_by: str) -> str:
    grant_id = "g_" + secrets.token_urlsafe(12)
    now = _now()
    db = _db(config)
    with db:
        db.execute(
            "INSERT INTO oauth_grants (grant_id, client_id, client_name, machine_id, "
            "role, tools, created_at, expires_at, approved_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (grant_id, client_id, client_name, machine_id or None, role,
             json.dumps(sorted(tools)) if tools is not None else None,
             now, now + days * 86400, approved_by))
    return grant_id


def get_grant(config, grant_id: str) -> Optional[Dict[str, Any]]:
    row = _db(config).execute("SELECT * FROM oauth_grants WHERE grant_id = ?",
                              (grant_id,)).fetchone()
    return _grant_dict(row) if row else None


def _grant_dict(row) -> Dict[str, Any]:
    out = dict(row)
    out["tools"] = json.loads(out["tools"]) if out.get("tools") else None
    return out


def list_grants(config, include_revoked: bool = False) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM oauth_grants"
    if not include_revoked:
        sql += " WHERE revoked_at IS NULL"
    sql += " ORDER BY created_at DESC"
    return [_grant_dict(r) for r in _db(config).execute(sql).fetchall()]


def grant_is_live(grant: Optional[Dict[str, Any]]) -> bool:
    return bool(grant) and grant.get("revoked_at") is None and \
        float(grant.get("expires_at") or 0) > _now()


def revoke_grant(config, grant_id: str) -> bool:
    db = _db(config)
    now = _now()
    with db:
        cur = db.execute("UPDATE oauth_grants SET revoked_at = ? "
                         "WHERE grant_id = ? AND revoked_at IS NULL", (now, grant_id))
        db.execute("UPDATE oauth_tokens SET revoked_at = ? "
                   "WHERE grant_id = ? AND revoked_at IS NULL", (now, grant_id))
    return cur.rowcount > 0


# -------------------------------------------------------------------- codes --

def create_code(config, *, grant_id: str, client_id: str, redirect_uri: str,
                code_challenge: str, resource: Optional[str]) -> str:
    code = secrets.token_urlsafe(32)
    db = _db(config)
    with db:
        db.execute(
            "INSERT INTO oauth_codes (code_hash, grant_id, client_id, redirect_uri, "
            "code_challenge, resource, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (digest(code), grant_id, client_id, redirect_uri, code_challenge,
             resource, _now() + CODE_SECONDS))
    return code


def redeem_code(config, code: str) -> Optional[Dict[str, Any]]:
    """The code's record, marked used. A second redemption revokes the grant.

    RFC 6749 §4.1.2: a code used twice means someone else may hold it, so
    every token issued from it is withdrawn.
    """
    db = _db(config)
    key = digest(code)
    # One conditional UPDATE decides who spent the code: the connection is in
    # autocommit, so a SELECT then UPDATE would let two concurrent
    # redemptions both see it unused.
    spent = db.execute("UPDATE oauth_codes SET used_at = ? "
                       "WHERE code_hash = ? AND used_at IS NULL",
                       (_now(), key)).rowcount == 1
    row = db.execute("SELECT * FROM oauth_codes WHERE code_hash = ?", (key,)).fetchone()
    if row is None:
        return None
    record = dict(row)
    if not spent:
        revoke_grant(config, record["grant_id"])
        return None
    if record["expires_at"] < _now():
        return None
    return record


# ------------------------------------------------------------------- tokens --

def issue_tokens(config, grant_id: str) -> Dict[str, Any]:
    """A fresh access token and refresh token for a live grant."""
    grant = get_grant(config, grant_id)
    if not grant_is_live(grant):
        raise ValueError("grant is not live")
    oauth = ((config.get("mcp") or {}).get("oauth") or {})
    minutes = float(oauth.get("access_token_minutes") or DEFAULT_ACCESS_MINUTES)
    now = _now()
    access_expires = min(now + minutes * 60, float(grant["expires_at"]))
    access = secrets.token_urlsafe(32)
    refresh = secrets.token_urlsafe(32)
    db = _db(config)
    with db:
        db.execute("INSERT INTO oauth_tokens (token_hash, grant_id, kind, expires_at) "
                   "VALUES (?, ?, 'access', ?)", (digest(access), grant_id, access_expires))
        db.execute("INSERT INTO oauth_tokens (token_hash, grant_id, kind, expires_at) "
                   "VALUES (?, ?, 'refresh', ?)",
                   (digest(refresh), grant_id, float(grant["expires_at"])))
    return {"access_token": access, "token_type": "Bearer",
            "expires_in": int(access_expires - now), "refresh_token": refresh,
            "scope": "mcp"}


def rotate_refresh(config, refresh: str,
                   outcome: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Spend a refresh token for a new pair. Reuse revokes the whole grant.

    Refresh tokens rotate on every use (OAuth 2.1 §4.3.1), so a token
    presented twice was copied: the legitimate client and the copier cannot
    both be the owner, and the grant ends for both.

    `outcome`, when given, gets `reason` (unknown, replayed, revoked or
    expired) and `grant_id` on a refusal, for the audit log.
    """
    outcome = outcome if outcome is not None else {}
    db = _db(config)
    key = digest(refresh)
    spent = db.execute("UPDATE oauth_tokens SET used_at = ? WHERE token_hash = ? "
                       "AND kind = 'refresh' AND used_at IS NULL",
                       (_now(), key)).rowcount == 1
    row = db.execute("SELECT * FROM oauth_tokens WHERE token_hash = ? AND kind = 'refresh'",
                     (key,)).fetchone()
    if row is None:
        outcome["reason"] = "unknown"
        return None
    record = dict(row)
    outcome["grant_id"] = record["grant_id"]
    if not spent:
        outcome["reason"] = "replayed"
        revoke_grant(config, record["grant_id"])
        return None
    if record["revoked_at"] is not None or record["expires_at"] < _now():
        outcome["reason"] = "revoked" if record["revoked_at"] is not None else "expired"
        return None
    try:
        return {**issue_tokens(config, record["grant_id"]), "_grant_id": record["grant_id"]}
    except ValueError:
        return None


def revoke_token(config, token: str) -> None:
    """RFC 7009. Revoking a refresh token ends the grant; an access token, itself."""
    db = _db(config)
    row = db.execute("SELECT grant_id, kind FROM oauth_tokens WHERE token_hash = ?",
                     (digest(token),)).fetchone()
    if row is None:
        return
    if row["kind"] == "refresh":
        revoke_grant(config, row["grant_id"])
        return
    with db:
        db.execute("UPDATE oauth_tokens SET revoked_at = ? WHERE token_hash = ?",
                   (_now(), digest(token)))


def principal_for_access_token(bearer: str, config: Dict[str, Any]):
    """The principal behind a live OAuth access token, or None."""
    from potato.mcp_server.principal import OAUTH, Principal

    try:
        db = _db(config)
    except Exception:  # noqa: BLE001 - no store yet means no grants
        return None
    row = db.execute("SELECT grant_id, expires_at, revoked_at FROM oauth_tokens "
                     "WHERE token_hash = ? AND kind = 'access'",
                     (digest(bearer),)).fetchone()
    if row is None or row["revoked_at"] is not None or row["expires_at"] < _now():
        return None
    grant = get_grant(config, row["grant_id"])
    if not grant_is_live(grant):
        return None
    with db:
        db.execute("UPDATE oauth_grants SET last_used_at = ? WHERE grant_id = ?",
                   (_now(), grant["grant_id"]))
    from datetime import datetime, timezone

    # A grant keeps the role it was approved with only while mcp.oauth.max_role
    # still allows it: lowering the cap lowers every live grant with it.
    order = ("annotator", "adjudicator", "admin")
    cap = ((config.get("mcp") or {}).get("oauth") or {}).get("max_role", "annotator")
    cap = cap if cap in order else "annotator"
    role = grant["role"] if grant["role"] in order else "annotator"
    if order.index(role) > order.index(cap):
        role = cap

    return Principal(
        name=f"oauth:{grant.get('client_name') or grant['client_id']}",
        role=role,
        machine_id=grant.get("machine_id") or "",
        tools=frozenset(grant["tools"]) if grant.get("tools") is not None else None,
        expires=datetime.fromtimestamp(float(grant["expires_at"]), timezone.utc)
        .isoformat(timespec="seconds"),
        source=OAUTH,
        client_id=grant["client_id"],
        extra={"grant_id": grant["grant_id"]},
    )
