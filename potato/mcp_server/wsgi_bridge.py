"""
`/mcp` on the study server's own port: the MCP SDK's ASGI app inside Flask.

Potato is a WSGI application served by Werkzeug, Gunicorn gthread workers, or
`make_server` in tests. The MCP SDK's streamable-HTTP transport is a Starlette
(ASGI) app. Moving the whole stack to ASGI would change every deployment, so
this goes the other way: a WSGI middleware sends `/mcp` to the ASGI app through
`a2wsgi`, and everything else to Flask unchanged.

The ASGI app runs on one event loop on a daemon thread, started on the first
`/mcp` request. It is started per process after any fork, so each Gunicorn
worker has its own, and the SDK is imported only then, so a study that never
receives an MCP request never loads it.

Transport mode is stateless with JSON responses: every POST gets one JSON
reply and several workers need no sticky sessions. GET and DELETE are answered
405 here, before the SDK sees them: in stateless mode the SDK still opens the
standalone SSE stream on a GET, and each open stream held a worker thread for
as long as the client kept it, so a few of them stalled every annotator page. The 2026-07-28 multi-round-trip flow carries
its state in the request, sealed with a key every worker shares.

Authentication happens here, before the ASGI app sees the request: no valid
credential, no MCP. A 401 names the OAuth metadata when OAuth is on, which is
how Claude.ai and other connectors discover where to sign in.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"


def public_base(config: Dict[str, Any], environ: Optional[dict] = None) -> str:
    """The study's external origin, for metadata and allowlists."""
    configured = ((config.get("mcp") or {}).get("http") or {}).get("public_url")
    if configured:
        return str(configured).rstrip("/")
    if environ:
        scheme = environ.get("wsgi.url_scheme", "http")
        host = environ.get("HTTP_HOST") or environ.get("SERVER_NAME", "localhost")
        return f"{scheme}://{host}"
    return ""


class _Loop:
    """One asyncio loop on a daemon thread, per process."""

    def __init__(self):
        self.pid = os.getpid()
        self.loop = asyncio.new_event_loop()
        self._started = threading.Event()
        self.thread = threading.Thread(target=self._run, name="potato-mcp-loop",
                                       daemon=True)
        self.thread.start()
        self._started.wait(5)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self._started.set()
        self.loop.run_forever()


class McpWsgiBridge:
    """WSGI middleware: `/mcp` to the MCP SDK, the rest to Flask."""

    def __init__(self, wsgi_app, flask_app, config: Dict[str, Any]):
        self.wsgi_app = wsgi_app
        self.flask_app = flask_app
        self.config = config
        self._lock = threading.Lock()
        self._loop: Optional[_Loop] = None
        self._asgi = None
        self._ready: Optional[threading.Event] = None

    # ------------------------------------------------------------------ wsgi --

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO") or ""
        if path != MCP_PATH and not path.startswith(MCP_PATH + "/"):
            return self.wsgi_app(environ, start_response)
        return self._mcp(environ, start_response)

    def _mcp(self, environ, start_response):
        settings = self.config.get("mcp") or {}
        if not settings.get("enabled") or \
                (settings.get("http") or {}).get("enabled") is False:
            return self._json(start_response, 404, {
                "error": "This study does not serve MCP over HTTP."})

        method = environ.get("REQUEST_METHOD", "GET")
        if method == "OPTIONS":
            return self.wsgi_app(environ, start_response)

        principal = self._principal(environ)
        if principal is None:
            return self._unauthorized(environ, start_response)
        if method != "POST":
            # No server-to-client stream and no session to end (see above).
            # Clients take 405 as "this server has no SSE stream".
            return self._json(start_response, 405,
                              {"error": "This endpoint answers POST only."},
                              headers=[("Allow", "POST")])

        try:
            app = self._asgi_app()
        except Exception as e:  # noqa: BLE001 - answer, don't 500
            logger.exception("Could not start the MCP endpoint")
            return self._json(start_response, 503, {
                "error": f"The MCP endpoint could not start: {type(e).__name__}: {e}"})
        return app(environ, start_response)

    # ----------------------------------------------------------------- auth --

    def _principal(self, environ):
        from potato.mcp_server.principal import resolve_principal

        header = environ.get("HTTP_AUTHORIZATION") or ""
        bearer = header[7:].strip() if header.startswith("Bearer ") else None
        bearer = bearer or (environ.get("HTTP_X_AGENT_TOKEN") or "").strip() or None
        with self.flask_app.app_context():
            return resolve_principal(bearer, self.config)

    def _unauthorized(self, environ, start_response):
        base = public_base(self.config, environ)
        challenge = 'Bearer realm="potato-mcp"'
        oauth = ((self.config.get("mcp") or {}).get("oauth") or {})
        if oauth.get("enabled"):
            challenge += (f', resource_metadata="{base}/.well-known/'
                          f'oauth-protected-resource{MCP_PATH}"')
        body = {"error": "A valid credential is required: an agent token from "
                         "`potato mcp issue-token`, sent as 'Authorization: "
                         "Bearer <token>'"
                         + (", or an OAuth access token." if oauth.get("enabled")
                            else ".")}
        return self._json(start_response, 401, body,
                          [("WWW-Authenticate", challenge)])

    @staticmethod
    def _json(start_response, status: int, body: dict, headers=None):
        reasons = {401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed",
                   503: "Service Unavailable"}
        payload = json.dumps(body).encode("utf-8")
        start_response(f"{status} {reasons.get(status, 'Error')}",
                       [("Content-Type", "application/json"),
                        ("Content-Length", str(len(payload)))] + list(headers or []))
        return [payload]

    # ----------------------------------------------------------------- asgi --

    def _asgi_app(self):
        """The a2wsgi-wrapped Starlette app for this process, built once."""
        with self._lock:
            if self._loop is None or self._loop.pid != os.getpid():
                self._loop = _Loop()
                self._asgi = None
            if self._asgi is None:
                self._asgi = self._build()
            return self._asgi

    def _build(self):
        from a2wsgi import ASGIMiddleware

        from potato.mcp_server.live_server import build_live_server

        server = build_live_server(self.flask_app, self.config)
        starlette_app = server.streamable_http_app(
            streamable_http_path=MCP_PATH,
            json_response=True,
            stateless_http=True,
            transport_security=self._transport_security(),
        )
        manager = server.session_manager
        ready = threading.Event()
        failure: Dict[str, Any] = {}

        async def keep_running():
            try:
                async with manager.run():
                    ready.set()
                    await asyncio.Event().wait()
            except Exception as e:  # pragma: no cover - surfaced below
                failure["error"] = e
                ready.set()

        asyncio.run_coroutine_threadsafe(keep_running(), self._loop.loop)
        ready.wait(10)
        if failure:
            raise RuntimeError(f"The MCP session manager did not start: {failure['error']}")
        logger.info("Serving MCP over HTTP at %s", MCP_PATH)
        return ASGIMiddleware(starlette_app, loop=self._loop.loop)

    def _transport_security(self):
        """DNS-rebinding checks, on when the admin names the study's hosts.

        A rebinding attack makes a browser send requests to this port from a
        hostile page. Every `/mcp` request here must carry a bearer credential
        the page cannot know, so the check adds nothing by default, and
        turning it on unasked would refuse every deployed study whose admin
        had not listed its own hostname. Name `mcp.http.public_url` or
        `allowed_hosts` and it applies.
        """
        from mcp.server.transport_security import TransportSecuritySettings

        http = (self.config.get("mcp") or {}).get("http") or {}
        public = http.get("public_url")
        if not public and not http.get("allowed_hosts"):
            return TransportSecuritySettings(enable_dns_rebinding_protection=False)
        hosts = {"127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*",
                 "[::1]", "[::1]:*"}
        origins = {"http://127.0.0.1:*", "http://localhost:*"}
        if public:
            parts = urlsplit(str(public))
            if parts.netloc:
                hosts.add(parts.netloc)
                origins.add(f"{parts.scheme}://{parts.netloc}")
        hosts.update(str(h) for h in http.get("allowed_hosts") or [])
        origins.update(str(o) for o in http.get("allowed_origins") or [])
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=sorted(hosts), allowed_origins=sorted(origins))


def install(flask_app, config: Dict[str, Any]) -> bool:
    """Wrap `flask_app.wsgi_app` once. Returns whether `/mcp` is now served.

    The bridge goes inside ProxyFix when the server has one
    (POTATO_PROXY_FIX), so `/mcp` sees the client's address and the public
    scheme and host as Flask does. Outside it, every audit line named the
    proxy, and the 401's resource metadata URL said http behind a TLS proxy.
    """
    from werkzeug.middleware.proxy_fix import ProxyFix

    holder, attr = flask_app, "wsgi_app"
    while isinstance(getattr(holder, attr), ProxyFix):
        holder, attr = getattr(holder, attr), "app"
    current = getattr(holder, attr)
    if isinstance(current, McpWsgiBridge):
        current.config = config
        return True
    setattr(holder, attr, McpWsgiBridge(current, flask_app, config))
    return True
