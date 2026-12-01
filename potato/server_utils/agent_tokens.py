"""
Per-agent bearer tokens for the MCP endpoint.

The shared admin key cannot express "this agent may read progress and nothing
else", because it is a superuser by construction: `RBACManager.check()` returns
True for every permission the moment it validates. An agent with standing access
to a live task needs less than that.

So: named tokens, each bound to a role, stored as SHA-256 digests in
`{task_dir}/mcp_tokens.json`. The plaintext is shown once, at issue time, and
never written down -- the file is only useful for checking a token someone
already has.

Deliberately separate from `admin_key.py`:

  * `validate_admin_api_key()` returns True under `debug: true` for any request
    from this machine. That is defensible for a dashboard on a laptop and
    indefensible for a remote control surface, so nothing here consults debug
    mode.
  * Admin keys are one shared secret. These are per-agent and revocable
    individually, which is what makes an audit log worth keeping.

Usage:
    from potato.server_utils.agent_tokens import issue_token, verify_token
    record = verify_token(presented, config)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_TOKEN_FILE = "mcp_tokens.json"

# Roles a token may hold, resolved through DEFAULT_ROLE_PERMISSIONS.
VALID_ROLES = ("admin", "adjudicator", "annotator")

_LOCK = threading.Lock()


@dataclass
class TokenRecord:
    """A token's metadata. The token itself is not stored, only its digest.

    `machine_id`, `tools` and `expires` came in 2.15. Records written before
    then load with the defaults: no machine identity (so the token can read
    but not write annotations), every tool the task grants, and no expiry.
    """

    name: str
    role: str
    created: str
    note: str = ""
    revoked: bool = False
    #: The declared `machine_annotators` id this token writes annotations as.
    #: Empty means the token cannot write annotations at all.
    machine_id: str = ""
    #: Narrows `mcp.tools` for this token. None means every granted tool.
    tools: Optional[List[str]] = None
    #: ISO-8601 UTC instant after which the token stops working. Empty: never.
    expires: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def is_expired(self, now: Optional["datetime"] = None) -> bool:
        if not self.expires:
            return False
        from datetime import datetime, timezone

        try:
            when = datetime.fromisoformat(self.expires)
        except ValueError:
            # Unreadable means expired: an expiry nobody can check must not
            # turn into "never".
            return True
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return (now or datetime.now(timezone.utc)) >= when


def parse_duration(text: str):
    """`30d`, `12h`, `90m` or a bare number of days, as a timedelta."""
    from datetime import timedelta

    raw = str(text).strip().lower()
    units = {"d": "days", "h": "hours", "m": "minutes", "w": "weeks"}
    unit = units.get(raw[-1:]) if raw else None
    number = raw[:-1] if unit else raw
    try:
        value = float(number)
    except ValueError:
        raise ValueError(f"Not a duration: {text!r}; use e.g. 30d, 12h or 90m")
    if value <= 0:
        raise ValueError(f"A duration must be positive, got {text!r}")
    return timedelta(**{unit or "days": value})


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_file_path(config: Optional[Dict[str, Any]] = None) -> str:
    """Where tokens live: `mcp.auth.tokens_file` under `task_dir`."""
    config = config or {}
    mcp_config = config.get("mcp") or {}
    auth = mcp_config.get("auth") or {}
    filename = auth.get("tokens_file") or DEFAULT_TOKEN_FILE
    if os.path.isabs(filename):
        return filename
    return os.path.join(config.get("task_dir") or ".", filename)


def load_tokens(config: Optional[Dict[str, Any]] = None) -> Dict[str, TokenRecord]:
    """Digest -> record. Missing or unreadable file means no tokens."""
    path = token_file_path(config)
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}

    out: Dict[str, TokenRecord] = {}
    for digest, fields in (raw or {}).items():
        try:
            out[digest] = TokenRecord(**fields)
        except TypeError:
            logger.warning("Skipping malformed token record %s", digest[:8])
    return out


def save_tokens(tokens: Dict[str, TokenRecord],
                config: Optional[Dict[str, Any]] = None) -> str:
    """Write the token file with owner-only permissions."""
    path = token_file_path(config)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)

    payload = {digest: record.to_dict() for digest, record in tokens.items()}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, sort_keys=True)

    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - filesystem dependent
        logger.warning("Could not restrict permissions on %s", path)
    return path


def issue_token(name: str, role: str = "annotator", note: str = "",
                config: Optional[Dict[str, Any]] = None, *,
                machine_id: str = "", tools: Optional[List[str]] = None,
                expires_in: Optional[str] = None) -> str:
    """Mint a token for `name` and return it. Shown once; not recoverable.

    `machine_id` binds the token to a declared machine annotator; without it
    the token can read but cannot write annotations. `tools` narrows what the
    task grants. `expires_in` is a duration such as ``30d``.
    """
    if role not in VALID_ROLES:
        raise ValueError(f"role must be one of {VALID_ROLES}, got {role!r}")
    if not name or not name.strip():
        raise ValueError("A token needs a name, so it can be revoked later")

    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    machine_id = (machine_id or "").strip()
    if machine_id and config is not None:
        from potato.annotator_origin import parse_machine_annotators

        declared = parse_machine_annotators(config)
        if machine_id not in declared:
            raise ValueError(
                f"{machine_id!r} is not declared in machine_annotators. "
                f"Declared: {sorted(declared) or 'none'}. Add it there first, "
                f"so its annotations are kept apart from people's.")

    if tools is not None:
        from potato.mcp_server.live_tools import GRANTABLE_TOOL_NAMES, RENAMED_TOOLS

        tools = [str(t).strip() for t in tools if str(t).strip()]
        if not tools:
            # An empty list read as "no limit" would grant every tool.
            raise ValueError("--tools names no tools; leave it out to allow "
                             "everything mcp.tools grants")
        unknown = [t for t in tools if t not in GRANTABLE_TOOL_NAMES]
        if unknown:
            hints = [f"{t} (now {RENAMED_TOOLS[t]})" if t in RENAMED_TOOLS else t
                     for t in unknown]
            raise ValueError(f"Unknown tool(s): {', '.join(hints)}. Use bare "
                             f"method names such as get_next_item.")

    token = secrets.token_urlsafe(32)
    record = TokenRecord(
        name=name.strip(),
        role=role,
        created=now.isoformat(timespec="seconds"),
        note=note,
        machine_id=machine_id,
        tools=sorted(set(tools)) if tools is not None else None,
        expires=((now + parse_duration(expires_in)).isoformat(timespec="seconds")
                 if expires_in else ""),
    )

    with _LOCK:
        tokens = load_tokens(config)
        tokens[_digest(token)] = record
        save_tokens(tokens, config)

    return token


def revoke_token(name: str, config: Optional[Dict[str, Any]] = None) -> int:
    """Revoke every token issued under `name`. Returns how many."""
    with _LOCK:
        tokens = load_tokens(config)
        count = 0
        for record in tokens.values():
            if record.name == name and not record.revoked:
                record.revoked = True
                count += 1
        if count:
            save_tokens(tokens, config)
    return count


def list_tokens(config: Optional[Dict[str, Any]] = None) -> List[dict]:
    """Every token's metadata, newest last. Never includes a token."""
    return sorted(
        (record.to_dict() for record in load_tokens(config).values()),
        key=lambda r: r["created"],
    )


def verify_token(presented: Optional[str],
                 config: Optional[Dict[str, Any]] = None) -> Optional[TokenRecord]:
    """Return the record for `presented`, or None.

    Compares digests with `hmac.compare_digest`, and iterates the whole table
    rather than looking the digest up, so the time taken does not depend on
    which token was presented.

    Debug mode is not consulted. A remote control surface that unlocks itself
    when someone leaves `debug: true` on is not a control surface.
    """
    if not presented:
        return None

    candidate = _digest(presented)
    match: Optional[TokenRecord] = None
    for digest, record in load_tokens(config).items():
        if hmac.compare_digest(digest, candidate) and not record.revoked:
            match = record
    if match is not None and match.is_expired():
        return None
    return match


def extract_bearer(headers) -> Optional[str]:
    """Pull a token from `Authorization: Bearer` or `X-Agent-Token`.

    MCP clients emit the first natively. `X-API-Key` is deliberately not read
    here: that header carries the shared admin key, and letting it in through
    this path would reintroduce the superuser the tokens exist to avoid.
    """
    authorization = headers.get("Authorization", "") or ""
    if authorization.startswith("Bearer "):
        token = authorization[len("Bearer "):].strip()
        if token:
            return token

    token = (headers.get("X-Agent-Token") or "").strip()
    return token or None
