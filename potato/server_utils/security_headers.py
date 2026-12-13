"""
Opt-in HTTP security headers and an HTTP-to-HTTPS redirect.

Off unless ``security_headers.enabled: true``. Most deployments put Potato
behind a proxy that sets these, so turning them on here is for a server
reached directly, or a proxy that does not.

* ``X-Content-Type-Options: nosniff`` on every response.
* ``Referrer-Policy`` on every response (``strict-origin-when-cross-origin``
  by default), so an item URL does not leak to linked sites.
* ``Strict-Transport-Security`` on responses served over HTTPS only (a
  browser ignores it over HTTP, and the spec says not to send it there).
* With ``https_redirect: true``, a plain-HTTP request is redirected to
  HTTPS with 308, which keeps the method and body. ``/health`` and
  ``/admin/health`` are left on HTTP for load-balancer probes. The target
  host is ``redirect_host``, else Flask's SERVER_NAME, else the request's
  Host header.

No ``X-Frame-Options`` or ``frame-ancestors`` here: annotation pages must
stay frameable for crowd platforms, and admin pages already refuse framing
(routes._admin_frame_guard). A header a route set itself is never
overwritten.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

DEFAULT_HSTS_MAX_AGE = 31536000          # one year
DEFAULT_REFERRER_POLICY = "strict-origin-when-cross-origin"
_PROBE_PATHS = ("/health", "/admin/health")


def settings(config: dict) -> Dict[str, Any]:
    raw = config.get("security_headers")
    raw = raw if isinstance(raw, dict) else {}
    try:
        max_age = int(raw.get("hsts_max_age", DEFAULT_HSTS_MAX_AGE))
    except (TypeError, ValueError):
        max_age = DEFAULT_HSTS_MAX_AGE
    return {
        "enabled": bool(raw.get("enabled", False)),
        "hsts_max_age": max(0, max_age),
        "hsts_include_subdomains": bool(raw.get("hsts_include_subdomains", False)),
        "referrer_policy": str(raw.get("referrer_policy") or DEFAULT_REFERRER_POLICY),
        "https_redirect": bool(raw.get("https_redirect", False)),
        "redirect_host": str(raw.get("redirect_host") or "").strip(),
    }


def _proxy_fix_on() -> bool:
    return str(os.environ.get("POTATO_PROXY_FIX", "")).strip().lower() in (
        "1", "true", "yes", "on")


def _live() -> Dict[str, Any]:
    from potato.server_utils.config_module import config
    return settings(config)


def add_headers(response):
    """``after_request``: the headers, when enabled. Settings are read per
    request, so one process serving several configs (the test harness)
    applies each its own."""
    s = _live()
    if not s["enabled"]:
        return response
    from flask import request
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if s["referrer_policy"]:
        response.headers.setdefault("Referrer-Policy", s["referrer_policy"])
    if request.is_secure and s["hsts_max_age"] > 0:
        value = f"max-age={s['hsts_max_age']}"
        if s["hsts_include_subdomains"]:
            value += "; includeSubDomains"
        response.headers.setdefault("Strict-Transport-Security", value)
    return response


def redirect_to_https():
    """``before_request``: plain HTTP to HTTPS, when enabled."""
    s = _live()
    if not (s["enabled"] and s["https_redirect"]):
        return None
    from flask import current_app, redirect, request
    if request.is_secure or request.path in _PROBE_PATHS:
        return None
    # The host to send the browser to: a configured one when there is one.
    # request.host comes from the Host header, which the client chooses.
    host = s["redirect_host"] or current_app.config.get("SERVER_NAME")
    if not host:
        host = request.host
        if not _PLAIN_HOST.fullmatch(host or ""):
            # "evil.example:443@x" is a valid Host header and, pasted into
            # a URL, a different host. Only a bare name or address passes.
            from flask import abort
            abort(400)
    path = request.full_path if request.query_string else request.path
    return redirect(f"https://{host}{request.script_root}{path}", code=308)


#: A host name or IPv4 address, or a bracketed IPv6 address, and a port.
_PLAIN_HOST = re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?")


def install(app, config: Optional[dict] = None) -> None:
    if config is not None:
        s = settings(config)
        if s["enabled"] and s["https_redirect"] and not _proxy_fix_on():
            logger.warning(
                "security_headers.https_redirect is on but POTATO_PROXY_FIX is "
                "not set. Behind a proxy that terminates TLS, Potato then sees "
                "every request as plain HTTP and redirects it forever. Set "
                "POTATO_PROXY_FIX=1 (see docs/deployment/reverse-proxy.md), or "
                "turn https_redirect off and redirect at the proxy.")
    if getattr(app, "_potato_security_headers", False):
        return
    app._potato_security_headers = True
    app.after_request(add_headers)
    app.before_request_funcs.setdefault(None, []).insert(0, redirect_to_https)
