"""No route serves study content to a caller without a session.

The media family (``/media/<path>`` and its proxy, tiles, IIIF, point
clouds, depth maps, episodes, trace screenshots and waveforms) and the QDA
status and codebook routes answered anonymous callers. Each route guards
itself -- the global before_request only times out sessions -- so a route
that forgets is open to the internet. This sweep walks the live url_map, so
a route added tomorrow is checked the day it is registered.

Every GET route is called with no cookie. It may refuse (401, 403, 404,
405), redirect to the login page, or report bad input (400). A 200 is
allowed only for an endpoint on :data:`PUBLIC_ENDPOINTS`, each of which
has a reason next to it.
"""

import os
import re

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

SCHEMES = [{"name": "rating", "annotation_type": "radio", "labels": ["good", "bad"],
            "description": "Rating"}]

#: Endpoints that answer 200 without a session, and why that is right.
PUBLIC_ENDPOINTS = {
    # Sign-in, registration and password reset pages.
    "home", "auth", "register", "passwordless_login", "forgot_password",
    "reset_password", "reset_password_with_token", "logout", "login",
    # Liveness probe: says "ok" and nothing else.
    "health",
    # Static assets: the app's own code, styles, vendored libraries.
    "static", "serve_vendor_static", "serve_plugin_static", "favicon",
    "robots_txt",
}

#: Endpoints the sweep does not call: they end the process.
SKIP = {"shutdown"}

#: Endpoint prefixes that are public by design, with the reason.
PUBLIC_PREFIXES = (
    # OAuth discovery and client registration for MCP clients (RFC 8414,
    # RFC 7591): public metadata, no study data.
    "mcp_oauth.",
    # Pocket's PWA manifest and service worker: the app shell.
    "pocket.manifest", "pocket.service_worker",
)

#: A 200 body may be the sign-in page (many page routes render it for a
#: caller with no session), or say a feature is off.
LOGIN_PAGE = re.compile(r'id="login-content"|id="adminLoginForm"')
REFUSAL_TEXT = re.compile(r"not enabled|authenticat|unauthori", re.I)


def _fill(rule):
    path = rule.rule
    for arg in rule.arguments:
        path = re.sub(r"<(?:[^:<>]+:)?%s>" % re.escape(arg), "x", path)
    return path


class TestAnonymousAccessSweep:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        d = create_test_directory("anonymous_access_sweep")
        data = create_test_data_file(d, [{"id": "item1", "text": "anoncanary text",
                                          "image": "/media/heldout.jpg"}])
        os.makedirs(os.path.join(d, "media"), exist_ok=True)
        with open(os.path.join(d, "media", "heldout.jpg"), "wb") as f:
            f.write(b"\xff\xd8\xff\xe0ANONCANARYIMAGE")
        cfg = create_test_config(
            d, SCHEMES, data_files=[data], admin_api_key="anon-sweep-key",
            additional_config={
                "media_directory": "media",
                "rooms": {"enabled": True},
                "qda_mode": {"enabled": True},
                "sessions": {"enabled": True},
            })
        srv = FlaskTestServer(port=9864, config_file=cfg)
        if not srv.start():
            pytest.fail("server did not start")
        request.cls.app = srv._wsgi_server.app
        request.cls.base = srv.base_url
        yield
        srv.stop()
        cleanup_test_directory(d)

    def test_media_needs_a_session(self):
        r = requests.get(f"{self.base}/media/heldout.jpg", timeout=10)
        assert r.status_code == 401
        assert b"ANONCANARYIMAGE" not in r.content
        # Positive control: a signed-in participant gets the file.
        s = requests.Session()
        s.post(f"{self.base}/register", data={"email": "viewer", "pass": "pw"}, timeout=10)
        s.post(f"{self.base}/auth", data={"email": "viewer", "pass": "pw"}, timeout=10)
        r = s.get(f"{self.base}/media/heldout.jpg", timeout=10)
        assert r.status_code == 200 and b"ANONCANARYIMAGE" in r.content

    def test_qda_status_needs_a_session(self):
        r = requests.get(f"{self.base}/qda/status", timeout=10)
        assert r.status_code == 401
        assert "task_dir" not in r.text

    def test_every_media_endpoint_is_gated(self):
        from potato.server_utils.media_access import MEDIA_ENDPOINTS
        endpoints = {rule.endpoint for rule in self.app.url_map.iter_rules()}
        media_like = {e for e in endpoints
                      if any(rule.rule.startswith(("/media/", "/api/episode", "/screenshots/"))
                             for rule in self.app.url_map.iter_rules(e))}
        # /media/volume and its tools carry their own login check
        # (tests/server/test_volume_tools_server.py checks the newer ones).
        media_like -= {"media_volume", "media_volume_interpolate", "media_volume_prefill",
                       "media_volume_threshold", "media_volume_grow_cut", "media_volume_overlay",
                       "media_volume_transform"}
        assert media_like <= MEDIA_ENDPOINTS, sorted(media_like - MEDIA_ENDPOINTS)
        assert MEDIA_ENDPOINTS <= endpoints, sorted(MEDIA_ENDPOINTS - endpoints)

    def test_no_route_answers_an_anonymous_caller(self):
        open_routes = []
        for rule in self.app.url_map.iter_rules():
            if "GET" not in rule.methods or rule.endpoint in SKIP:
                continue
            if rule.endpoint in PUBLIC_ENDPOINTS or rule.endpoint.startswith(PUBLIC_PREFIXES):
                continue
            r = requests.get(self.base + _fill(rule), timeout=30, allow_redirects=False)
            if r.status_code != 200:
                continue
            body = r.text
            if "anoncanary" in body.lower() or "ANONCANARYIMAGE" in body:
                open_routes.append((rule.rule, "STUDY CONTENT"))
            elif not (LOGIN_PAGE.search(body) or REFUSAL_TEXT.search(body[:500])):
                open_routes.append((rule.rule, body[:80].replace("\n", " ")))
        assert not open_routes, (
            "Routes answering 200 to a caller with no session. Add a login "
            "check, or add the endpoint to PUBLIC_ENDPOINTS with the reason:\n"
            + "\n".join(f"  {p}: {why}" for p, why in open_routes))
