"""One cross-site request check for every state-changing route.

``same_origin_required`` guarded 66 of about 318 state-changing routes; the
rest relied on the session cookie's SameSite attribute, which crowd
deployments leave unset (an iframe on the platform needs the cookie). A page
on another site could then post a plain HTML form to an admin route as the
admin (snapshots, cache clear, data-source refresh, codebook confirm) or to
an annotator's /annotate.

:func:`csrf_origin_gate` runs before every request. A POST, PUT, PATCH or
DELETE that carries the session cookie must not name another origin in
``Origin`` or ``Referer`` (see :func:`origin_check.is_same_origin`). Requests
that authenticate with a header (``X-API-Key``, ``Authorization``,
``X-Agent-Token``) are not browser-forgeable and pass, as do requests with
no session cookie (webhooks, the training protocol, MCP clients).

Behind a reverse proxy that terminates TLS, the app may see ``http`` and
port 80 while the browser sends ``https://host``. When the request came
through a proxy (it carries ``X-Forwarded-For`` or ``-Proto``) the host
names alone are compared, so a deployment without ``POTATO_PROXY_FIX`` keeps
working; another site is still refused.
"""

from __future__ import annotations

from urllib.parse import urlsplit

_UNSAFE = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_HEADER_AUTH = ("X-API-Key", "Authorization", "X-Agent-Token")

#: Checked with or without a cookie. A page on another site posting the
#: sign-in forms signs the visitor in to the attacker's account (login CSRF),
#: and whatever they annotate next is filed under it. Logout: a cross-site
#: POST arrives without the Lax cookie, and the empty session it clears is
#: answered with a Set-Cookie that deletes the real one.
ALWAYS_CHECKED_ENDPOINTS = frozenset({"auth", "register", "passwordless_login",
                                      "logout", "clerk_login"})

#: Endpoints a browser posts to from another site by design.
EXEMPT_ENDPOINTS = frozenset({
    # The identity provider posts the SAML response from its own origin;
    # the signed __Host- request cookie and the signature protect it.
    "saml_acs",
    # The MCP consent and grant pages send Referrer-Policy: no-referrer, so
    # the browser posts their forms with "Origin: null". Each form carries a
    # single-use nonce bound to the session, which is the CSRF check there.
    "mcp_oauth.authorize",
    "mcp_oauth.revoke_grant_route",
})


def _host(url):
    try:
        return (urlsplit(url).hostname or "").lower() or None
    except ValueError:
        return None


def _proxied_same_host(req) -> bool:
    if not (req.headers.get("X-Forwarded-For") or req.headers.get("X-Forwarded-Proto")):
        return False
    ours = (req.host.split(":")[0] or "").lower()
    for header in ("Origin", "Referer"):
        value = req.headers.get(header)
        if value and _host(value) != ours:
            return False
    return True


def cross_site_navigation(req) -> bool:
    """Whether a GET was started by a page on another site.

    ``Sec-Fetch-Site`` answers it in current browsers; without it, an
    ``Origin`` or ``Referer`` naming another origin does. A typed address or
    a bookmark (``none``, or no headers at all) is not cross-site.
    """
    site = (req.headers.get("Sec-Fetch-Site") or "").lower()
    if site in ("cross-site", "same-site"):
        return True
    if site in ("same-origin", "none"):
        return False
    from potato.server_utils.origin_check import is_same_origin
    return not (is_same_origin(req) or _proxied_same_host(req))


def csrf_origin_gate():
    """``before_request`` hook: 403 for a cross-site write that rides the cookie."""
    from flask import current_app, jsonify, request

    if request.method not in _UNSAFE:
        return None
    if request.endpoint in EXEMPT_ENDPOINTS:
        return None
    cookie_name = current_app.config.get("SESSION_COOKIE_NAME", "session")
    if cookie_name not in request.cookies and request.endpoint not in ALWAYS_CHECKED_ENDPOINTS:
        return None
    if any(request.headers.get(h) for h in _HEADER_AUTH):
        return None
    from potato.server_utils.origin_check import is_same_origin
    if is_same_origin(request) or _proxied_same_host(request):
        return None
    return jsonify({"error": "Cross-origin request rejected"}), 403
