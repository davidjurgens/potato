"""
Stable stand-ins for annotator names in what the live MCP surface returns.

Operator tools send annotators' answers to whatever model the agent runs on,
usually a third party. A username is often an email address or a Prolific ID,
and the agent has no use for it: it needs to tell annotators apart and to name
one back in a later call, nothing more. So by default each person appears as
`annotator_<8 hex digits>`, from an HMAC of the username under a key kept in the
task directory. The mapping is the same on every call and across restarts,
and cannot be reversed without that key.

Machine annotators keep their declared id: it names a model, not a person, and
an operator needs it to separate machine rows from human ones.

`mcp.expose_usernames: true` turns this off for a study whose admin has decided
the names may leave the server.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
from typing import Any, Dict, Iterable, Optional

PREFIX = "annotator_"
KEY_FILE = ".mcp_state_key"

_LOCK = threading.Lock()


def state_key(config: Dict[str, Any]) -> bytes:
    """The task's secret for pseudonyms and request state, created on first use."""
    path = os.path.join(config.get("task_dir") or ".", KEY_FILE)
    with _LOCK:
        try:
            with open(path, "rb") as f:
                key = f.read().strip()
            if len(key) >= 32:
                return key
        except OSError:
            pass
        key = secrets.token_hex(32).encode("ascii")
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
        return key


class Pseudonymizer:
    """Maps usernames to stand-ins and back, for one request."""

    def __init__(self, config: Dict[str, Any], usernames: Iterable[str]):
        settings = (config.get("mcp") or {})
        self.enabled = not settings.get("expose_usernames", False)
        from potato.annotator_origin import parse_machine_annotators

        self.machines = set(parse_machine_annotators(config))
        self._key = state_key(config) if self.enabled else b""
        self._forward: Dict[str, str] = {}
        self._back: Dict[str, str] = {}
        for name in usernames:
            self.display(name)

    def _alias(self, username: str) -> str:
        digest = hmac.new(self._key, username.encode("utf-8"),
                          hashlib.sha256).hexdigest()
        return PREFIX + digest[:8]

    def display(self, username: Optional[str]) -> Optional[str]:
        """What the agent sees for `username`."""
        if username is None:
            return None
        username = str(username)
        if not self.enabled or username in self.machines:
            return username
        alias = self._forward.get(username)
        if alias is None:
            alias = self._alias(username)
            self._forward[username] = alias
            self._back[alias] = username
        return alias

    def resolve(self, shown: Optional[str]) -> Optional[str]:
        """The username behind a name the agent passed back, or None.

        Accepts a stand-in, a machine id, or (when names are exposed) a
        username. A real username is refused while pseudonyms are on, so an
        agent cannot confirm a guess at someone's identity by probing.
        """
        if shown is None:
            return None
        shown = str(shown)
        if shown in self.machines:
            return shown
        if not self.enabled:
            return shown
        return self._back.get(shown)

    def many(self, usernames: Iterable[str]):
        return sorted(self.display(u) for u in usernames)


def for_study(config: Dict[str, Any]) -> Pseudonymizer:
    """A pseudonymizer that knows every annotator the study has."""
    from potato.user_state_management import get_user_state_manager

    try:
        names = list(get_user_state_manager().get_user_ids())
    except Exception:  # noqa: BLE001 - no manager in a bare unit test
        names = []
    return Pseudonymizer(config, names)
