"""
The live MCP control surface over plain JSON: `/api/mcp/*`, registered only
when a task opts in.

These are thin adapters. The gate, the audit log, the handlers and the
pseudonyms live in `live_handlers`, which the MCP endpoint at `/mcp` calls
too, so the two transports cannot drift apart. `potato mcp connect` forwards
to these routes.

The gate, in order, failing closed with a reason at every step (see
`live_handlers.authorize`):

    mcp.enabled          the blueprint exists at all
    credential           a valid, unrevoked, unexpired token or OAuth grant
    mcp.tools            the admin named this tool, and the credential has it
    mcp.destructive      and named it again, if it destroys work
    confirm: true        and the caller said so at call time
    machine identity     annotation writes go to a declared machine annotator
    rbac.check           the credential's role carries the permission

Note what is *not* in that list: debug mode. `validate_admin_api_key()` returns
True under `debug: true` for any request from this machine, and
`RBACManager.check()` passes everything except ADJUDICATE, so inheriting either
would hand full control to anything that reaches the port through a local
tunnel or proxy. Registration itself refuses under debug unless
`mcp.allow_debug` is set.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from flask import Blueprint, jsonify, request

from potato.mcp_server.live_handlers import (  # noqa: F401 - re-exported
    DEFAULT_AUDIT_LOG, Refusal, audit, invoke, mcp_settings, task_config)
from potato.mcp_server.live_tools import describe_tools
from potato.mcp_server.principal import resolve_principal
from potato.server_utils.agent_tokens import extract_bearer

logger = logging.getLogger(__name__)

mcp_bp = Blueprint("mcp", __name__)


def _principal():
    return resolve_principal(extract_bearer(request.headers), task_config())


def _shown_scope(scope: Dict[str, Any]) -> Dict[str, Any]:
    """mcp.scope as an agent may read it: the people it can act on are named
    by the same stand-ins every other tool uses."""
    from potato.mcp_server.pseudonyms import for_study

    shown = dict(scope)
    users = shown.get("users")
    if isinstance(users, list):
        shown["users"] = for_study(task_config()).many(str(u) for u in users)
    return shown


def _refuse(r: Refusal):
    response = jsonify(r.body())
    if r.status == 401:
        response.headers["WWW-Authenticate"] = 'Bearer realm="potato-mcp"'
    if r.status == 429 and r.extra.get("retry_after") is not None:
        response.headers["Retry-After"] = str(int(r.extra["retry_after"]) + 1)
    return response, r.status


@mcp_bp.route("/api/mcp/manifest", methods=["GET"])
def manifest():
    """What this task exposes to the caller. Needs a credential, no grant.

    An agent needs to discover its own permissions before it can use them, and
    the answer tells it nothing it could not learn by trying each tool.
    """
    settings = mcp_settings()
    if not settings.get("enabled"):
        return _refuse(Refusal(404, "The MCP surface is not enabled for this task."))
    principal = _principal()
    if principal is None:
        audit("auth_failed", tool="manifest")
        return _refuse(Refusal(
            401, "A valid agent token is required. Create one with "
                 "`potato mcp issue-token --config <config.yaml> --name "
                 "<agent>`; it is what creates mcp_tokens.json in the task "
                 "directory."))
    # The bridge lists exactly these, so they are what /mcp would list: not
    # the token's tool set alone, which left a role's refusals listed.
    from potato.mcp_server.live_handlers import visible_tools
    granted = visible_tools(principal, task_config())
    return jsonify({
        "task": task_config().get("annotation_task_name", ""),
        "agent": principal.name,
        "role": principal.role,
        "machine_id": principal.machine_id or None,
        "expires": principal.expires or None,
        "tools": describe_tools(granted),
        "destructive_enabled": sorted(settings.get("destructive") or []),
        "scope": _shown_scope(settings.get("scope") or {}),
        "usernames": ("exposed" if settings.get("expose_usernames")
                      else "pseudonymized"),
    })


@mcp_bp.route("/api/mcp/tools/<tool_name>", methods=["POST"])
def call_tool(tool_name: str):
    payload: Dict[str, Any] = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return _refuse(Refusal(400, "The request body must be a JSON object"))
    try:
        result = invoke(_principal(), tool_name, payload, transport="json")
    except Refusal as r:
        return _refuse(r)
    return jsonify(result)


def register_mcp_routes(flask_app, app_config) -> bool:
    """Register the blueprint if the task opts in. Returns whether it did.

    Refuses under `debug: true` unless `mcp.allow_debug` is set, because debug
    mode opens admin pages without a key to requests from this machine.
    """
    settings = (app_config.get("mcp") or {})
    if not settings.get("enabled"):
        return False

    if app_config.get("debug") and not settings.get("allow_debug"):
        logger.error(
            "mcp.enabled is set but the server is in debug mode, which opens "
            "admin pages without a key to local requests. Refusing to register "
            "the MCP control surface. Set mcp.allow_debug: true to override."
        )
        return False

    if "mcp" in flask_app.blueprints:
        return True

    flask_app.register_blueprint(mcp_bp)

    # /mcp, the MCP endpoint itself, beside the JSON routes. Installed as WSGI
    # middleware, so it costs nothing until the first MCP request arrives.
    from potato.mcp_server.oauth import register_oauth_routes
    from potato.mcp_server.wsgi_bridge import install

    install(flask_app, app_config)
    register_oauth_routes(flask_app, app_config)

    # Registering the blueprint is not enough on its own -- see the invariant in
    # routes.py:configure_routes(). Blueprint rules do survive, but the endpoint
    # names are recorded here so a reader can confirm what got added.
    logger.info(
        "Registered the MCP control surface: %s tool(s) granted",
        len(settings.get("tools") or []),
    )
    return True
