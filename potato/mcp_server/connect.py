"""
`potato mcp connect` — an MCP server fronting a *remote* Potato instance.

The live surface at `/api/mcp/*` is plain HTTP JSON, and MCP clients speak stdio.
This bridges the two: it advertises whatever the remote instance says the token
is allowed to do, and forwards each call.

It holds no policy. The tool list comes from the remote manifest, and every
refusal is the remote server's -- an agent pointed at a task whose admin granted
nothing gets a server with no tools, which is the correct answer rather than a
client-side approximation of one.

Local tools come along too, all named ``potato__<tool>``, so one connection covers both authoring a config and
watching the task it produced.

Usage:
    POTATO_AGENT_TOKEN=... potato mcp connect --url https://my-task.example

The token is read from the environment: on the command line it would sit in
the process list, where other users of the machine can read it.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30


class RemoteError(Exception):
    """The remote instance refused or could not answer."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect. urllib copies the Authorization header to
    wherever a redirect points, across hosts and from https to http, so a
    single-sign-on gateway in front of a study received the agent token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirects)


def _loopback(host: Optional[str]) -> bool:
    import ipaddress

    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def check_url(url: str) -> str:
    """The study URL, if the token may be sent there. https, or http to this
    machine; anything else sends the token in the clear."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return url
    if parts.scheme == "http" and _loopback(parts.hostname):
        return url
    raise RemoteError(
        f"{url} is not an https address. The agent token would cross the "
        "network unencrypted; use the study's https URL (http is accepted "
        "for localhost only).")


class PotatoClient:
    """Minimal HTTP client for a remote instance's MCP surface.

    Deliberately urllib rather than requests: this is three calls, and keeping
    the dependency list of `potato mcp` down to the SDK matters more than
    ergonomics here.
    """

    def __init__(self, base_url: str, token: str, timeout: int = DEFAULT_TIMEOUT):
        self.base_url = check_url(base_url).rstrip("/")
        self.token = token
        self.timeout = timeout

    def _request(self, path: str, payload: Optional[dict] = None) -> Any:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url,
            data=data,
            method="POST" if data is not None else "GET",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with _OPENER.open(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                target = e.headers.get("Location") or "another address"
                raise RemoteError(
                    f"{url} redirected to {target}. The token is not sent "
                    "on through a redirect; pass the study's own address as "
                    "--url.") from e
            # The refusal body is the useful part -- it says which check failed
            # and often what would satisfy it, so pass it through rather than
            # replacing it with a status code.
            try:
                body = json.loads(e.read().decode("utf-8"))
            except Exception:
                raise RemoteError(f"HTTP {e.code} from {url}") from e
            if isinstance(body, dict):
                # Kept with the body so a forwarder can tell a refusal from
                # an answer (see _raise_if_refused).
                body.setdefault("http_status", e.code)
            return body
        except urllib.error.URLError as e:
            raise RemoteError(f"Could not reach {url}: {e.reason}") from e

    def manifest(self) -> dict:
        return self._request("/api/mcp/manifest")

    def call(self, tool: str, payload: Optional[dict] = None) -> Any:
        return self._request(f"/api/mcp/tools/{tool}", payload or {})


def build_connected_server(url: str, token: str, root: Optional[str] = None):
    """An MCP server exposing the remote instance's tools plus the local ones."""
    import os

    from potato.mcp_server.server import build_server

    client = PotatoClient(url, token)
    manifest = client.manifest()

    if "error" in manifest:
        raise RemoteError(
            f"{url} refused the token: {manifest['error']}\n"
            "Issue one with: potato mcp issue-token --config config.yaml "
            "--name <agent> --role <role>"
        )

    remote_tools = manifest.get("tools", [])
    task_name = manifest.get("task") or url

    # Start from the local server so authoring tools stay available, then add a
    # forwarder per granted remote tool.
    from potato.mcp_server.live_server import (
        LIVE_INSTRUCTIONS, _RemovedArguments, register_live_tools)
    from potato.mcp_server.server import INSTRUCTIONS

    def call(name: str, payload: dict, ctx=None) -> str:
        try:
            result = client.call(name, payload)
        except RemoteError as e:
            return _raise_if_refused({"error": str(e), "http_status": 502})
        return _raise_if_refused(result)

    def build(**extra):
        return build_server(root=root or os.getcwd(),
                            instructions=INSTRUCTIONS + "\n" + LIVE_INSTRUCTIONS,
                            middleware=[_RemovedArguments()],
                            **extra)

    destructive_enabled = manifest.get("destructive_enabled") or []
    mcp_server = register_live_tools(remote_tools, call, destructive_enabled, build)

    logger.info(
        "Connected to %s as %s (%s); %d remote tool(s) granted",
        task_name, manifest.get("agent"), manifest.get("role"), len(remote_tools),
    )
    return mcp_server, manifest


def build_unconnected_server(url: str, problem: str, root: Optional[str] = None):
    """The local tools and one that says why the study refused the bridge.

    Under an MCP client a bridge that exits shows only "Connection closed",
    and the reason goes to a log nobody opens. Serving keeps the client
    connected, the model reads the reason in the instructions, and the
    person asking why the study's tools are missing gets an answer.
    """
    import os

    from potato.mcp_server.server import INSTRUCTIONS, build_server, tool_name

    note = (f"The study at {url} refused this connection, so none of its "
            f"tools are available: {problem} Tell the person; the local "
            f"authoring tools still work.")
    server = build_server(root=root or os.getcwd(),
                          instructions=note + "\n\n" + INSTRUCTIONS)

    @server.tool(name=tool_name("connection_status"),
                 description="Why the study's tools are missing from this "
                             "connection, and how to fix it.")
    def connection_status() -> str:
        return json.dumps({"connected": False, "url": url, "problem": problem})

    return server


def _raise_if_refused(result: Any) -> str:
    """A refused call becomes a tool error, so the agent's client sees
    ``isError: true``. Returned as an ordinary result, a 403 read as a
    successful call whose payload happened to mention an error.

    An answer goes back as compact JSON text, as the local tools' do."""
    from potato.mcp_server.live_server import compact, refusal_text, tool_error

    if isinstance(result, dict) and int(result.get("http_status") or 200) >= 400:
        raise tool_error(refusal_text(result, int(result["http_status"])))
    return compact(result)


def _register_forwarder(mcp_server, client: PotatoClient, entry: dict,
                        destructive_enabled: Optional[List[str]] = None) -> None:
    """Add one remote tool as ``potato__<tool>``, forwarding over HTTP."""
    from potato.mcp_server.live_server import register_live_tool

    def call(name: str, payload: dict, ctx=None) -> str:
        try:
            result = client.call(name, payload)
        except RemoteError as e:
            return _raise_if_refused({"error": str(e), "http_status": 502})
        return _raise_if_refused(result)

    register_live_tool(mcp_server, entry, call, destructive_enabled)


def summarize(manifest: dict) -> str:
    """A human-readable line about what the connection allows."""
    tools = manifest.get("tools", [])
    destructive = manifest.get("destructive_enabled", [])
    lines = [
        f"Connected to {manifest.get('task', 'the instance')} "
        f"as {manifest.get('agent')} ({manifest.get('role')}).",
        f"{len(tools)} remote tool(s) granted:",
    ]
    for tool in tools:
        mark = " [destructive]" if tool.get("destructive") else ""
        lines.append(f"  potato__{tool['name']}{mark} — {tool.get('summary', '')}")
    if destructive:
        lines.append(
            f"Destructive tools enabled: {', '.join(destructive)}. "
            f"Each call asks for confirmation, or needs \"confirm\": true."
        )
    if manifest.get("machine_id"):
        lines.append(f"Annotations are recorded as the machine annotator "
                     f"{manifest['machine_id']!r}.")
    scope = manifest.get("scope") or {}
    if scope.get("users"):
        lines.append(f"Limited to {len(scope['users'])} annotator(s).")
    return "\n".join(lines)
