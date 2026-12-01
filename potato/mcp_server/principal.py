"""
Who is calling the live MCP surface.

Two kinds of credential reach the surface: a static agent token minted by
`potato mcp issue-token`, and an OAuth access token granted on the consent page
to a connector such as Claude.ai. Both resolve to a `Principal`, and nothing
past this module needs to know which one it was.

The fields that matter for policy:

  role        what the RBAC table lets it do
  machine_id  the declared machine annotator it writes as. Empty means it
              writes no annotations at all -- there is no way to write as a
              person, which is the point (see `potato/annotator_origin.py`)
  tools       narrows `mcp.tools` for this credential; None means no narrowing
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Optional

STATIC = "token"
OAUTH = "oauth"


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    machine_id: str = ""
    tools: Optional[FrozenSet[str]] = None
    expires: str = ""
    source: str = STATIC
    client_id: str = ""
    extra: Dict[str, Any] = field(default_factory=dict, compare=False, hash=False)

    def may_use(self, tool_name: str) -> bool:
        return self.tools is None or tool_name in self.tools

    @property
    def limit_key(self) -> str:
        """Whose rate-limit bucket a call draws on. An OAuth client names
        itself, so two connectors calling themselves "Claude" would share one
        bucket; each grant has its own."""
        grant = self.extra.get("grant_id")
        if grant:
            return f"{self.source}:grant:{grant}"
        return f"{self.source}:{self.name}"

    def audit_fields(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"agent": self.name, "role": self.role,
                               "source": self.source}
        if self.machine_id:
            out["machine_id"] = self.machine_id
        if self.client_id:
            out["client_id"] = self.client_id
        if self.extra.get("grant_id"):
            out["grant_id"] = self.extra["grant_id"]
        return out


def from_token_record(record) -> Principal:
    return Principal(
        name=record.name,
        role=record.role,
        machine_id=getattr(record, "machine_id", "") or "",
        tools=(frozenset(record.tools)
               if getattr(record, "tools", None) is not None else None),
        expires=getattr(record, "expires", "") or "",
        source=STATIC,
    )


def resolve_principal(bearer: Optional[str],
                      config: Dict[str, Any]) -> Optional[Principal]:
    """The principal behind `bearer`, or None.

    Static tokens are checked first. An OAuth access token is checked only when
    `mcp.oauth.enabled` is set, so a study that never turned OAuth on never
    opens its grant store.
    """
    if not bearer:
        return None
    from potato.server_utils.agent_tokens import verify_token

    record = verify_token(bearer, config)
    if record is not None:
        return from_token_record(record)

    oauth = ((config.get("mcp") or {}).get("oauth") or {})
    if oauth.get("enabled"):
        from potato.mcp_server.oauth_store import principal_for_access_token

        return principal_for_access_token(bearer, config)
    return None
