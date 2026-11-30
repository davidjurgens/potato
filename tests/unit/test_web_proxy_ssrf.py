"""
SSRF through the web-agent proxy and the shared URL guard (GHSA-hh7f-fmp2-c679).

The proxy checked the caller's hostname once and gave the URL to ``requests``.
Two inputs got through and returned the internal response:

- a public URL that redirects to loopback, because ``requests`` followed the
  redirect unchecked;
- ``http://127.0.0.1:<port>\\@x.invalid/...``, which ``urllib.parse`` reads as
  host ``x.invalid`` and urllib3 connects to as ``127.0.0.1:<port>``.

The guard's allowlist had the second hole too: an allowlisted host is not
pinned, so the caller's string reached urllib3 as written.

Every test here runs a real listener standing in for an internal service and
asserts it received no request. A 403 alone would not show that; the
connection could have been made before the refusal.
"""

import http.server
import socket
import threading

import pytest
from flask import Flask

from potato.server_utils import url_guard
from potato.web_proxy import web_proxy_bp


class _Listener:
    """A loopback HTTP server that records the paths it was asked for."""

    def __init__(self, handler_body):
        hits = self.hits = []
        self.headers = []

        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _serve(self, send_body):
                hits.append(self.path)
                outer.headers.append(dict(self.headers))
                handler_body(self, send_body)

            def do_GET(self):
                self._serve(True)

            def do_HEAD(self):
                self._serve(False)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _secret(handler, send_body):
    body = b"INTERNAL-ONLY-SECRET"
    handler.send_response(200)
    handler.send_header("Content-Type", "text/plain")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if send_body:
        handler.wfile.write(body)


@pytest.fixture
def internal():
    listener = _Listener(_secret)
    yield listener
    listener.close()


def _redirector(location):
    def handle(handler, send_body):
        handler.send_response(302)
        handler.send_header("Location", location)
        handler.send_header("Content-Length", "0")
        handler.end_headers()
    return handle


@pytest.fixture
def public_name(monkeypatch):
    """Make ``attacker.test`` pass the guard as a public host on loopback.

    Only that name is faked. Every other host, including the 127.0.0.1 a
    redirect points at, goes through the guard's real resolution check.
    """
    real = url_guard.resolve_public_addresses

    def resolve(hostname, port):
        if hostname == "attacker.test":
            return [(socket.AF_INET, "127.0.0.1")]
        return real(hostname, port)

    monkeypatch.setattr(url_guard, "resolve_public_addresses", resolve)


@pytest.fixture
def client():
    app = Flask(__name__)
    app.secret_key = "test-secret"
    app.register_blueprint(web_proxy_bp)
    app.add_url_rule("/login", "login", lambda: "login")
    c = app.test_client()
    with c.session_transaction() as s:
        s["username"] = "mallory"
    return c


class TestProxyBypasses:
    def test_backslash_with_an_unresolvable_host(self, client, internal):
        resp = client.get(
            "/api/web_agent/proxy/http://127.0.0.1:%d%%5C@x.invalid/%%2E%%2E/latest/meta-data/iam"
            % internal.port
        )
        assert resp.status_code == 403
        assert b"INTERNAL-ONLY-SECRET" not in resp.data
        assert internal.hits == []

    def test_backslash_with_a_public_host(self, client, internal, public_name):
        # Failing closed on unresolvable names does not cover this one: the
        # host the check sees resolves, and urllib3 still connects to loopback.
        resp = client.get(
            "/api/web_agent/proxy/http://127.0.0.1:%d%%5C@attacker.test/latest/meta-data/"
            % internal.port
        )
        assert resp.status_code == 403
        assert internal.hits == []

    def test_redirect_to_loopback(self, client, internal, public_name):
        attacker = _Listener(_redirector(
            "http://127.0.0.1:%d/latest/meta-data/" % internal.port))
        try:
            resp = client.get(
                "/api/web_agent/proxy/http://attacker.test:%d/r" % attacker.port)
        finally:
            attacker.close()
        assert attacker.hits == ["/r"]          # the redirect was really served
        assert resp.status_code == 403
        assert b"INTERNAL-ONLY-SECRET" not in resp.data
        assert internal.hits == []

    def test_check_frameable_does_not_follow_a_redirect_to_loopback(
            self, client, internal, public_name):
        attacker = _Listener(_redirector(
            "http://127.0.0.1:%d/admin" % internal.port))
        try:
            resp = client.get("/api/web_agent/check_frameable",
                              query_string={"url": "http://attacker.test:%d/r" % attacker.port})
        finally:
            attacker.close()
        assert attacker.hits == ["/r"]
        assert resp.get_json()["frameable"] is False
        assert internal.hits == []


class TestProxyStillWorks:
    def test_links_are_rewritten_against_the_hostname(self, client, public_name):
        def page(handler, send_body):
            body = b'<html><body><a href="/next">n</a></body></html>'
            handler.send_response(200)
            handler.send_header("Content-Type", "text/html; charset=utf-8")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            if send_body:
                handler.wfile.write(body)

        site = _Listener(page)
        try:
            resp = client.get("/api/web_agent/proxy/http://attacker.test:%d/" % site.port)
        finally:
            site.close()
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        # The fetch connected to the pinned 127.0.0.1; a link built from that
        # would point the next request at a bare IP and fail TLS on https.
        assert "http://attacker.test:%d/next" % site.port in html
        assert "127.0.0.1" not in html
        assert site.headers[0]["Host"] == "attacker.test:%d" % site.port

    def test_body_over_the_cap_is_refused(self, client, public_name, monkeypatch):
        def big(handler, send_body):
            # No Content-Length, so only the cap applied while reading stops it.
            handler.send_response(200)
            handler.send_header("Content-Type", "application/octet-stream")
            handler.send_header("Connection", "close")
            handler.end_headers()
            if send_body:
                handler.wfile.write(b"x" * 4096)

        monkeypatch.setattr(url_guard, "DEFAULT_MAX_BYTES", 1024)
        site = _Listener(big)
        try:
            resp = client.get("/api/web_agent/proxy/http://attacker.test:%d/big" % site.port)
        finally:
            site.close()
        assert resp.status_code == 502
        assert b"x" * 2048 not in resp.data

    def test_check_frameable_sends_a_head(self, client, public_name):
        site = _Listener(_secret)
        try:
            resp = client.get("/api/web_agent/check_frameable",
                              query_string={"url": "http://attacker.test:%d/" % site.port})
        finally:
            site.close()
        assert resp.get_json() == {"frameable": True, "reason": "OK"}
        assert site.hits == ["/"]


class TestGuardDirectly:
    """The same holes at the shared guard, which /api/audio/proxy uses."""

    def test_allowlisted_host_behind_a_backslash(self, internal):
        with pytest.raises(url_guard.URLNotAllowed):
            url_guard.fetch("http://127.0.0.1:%d\\@media.example.org/../secret" % internal.port,
                            allowlist=["media.example.org"])
        assert internal.hits == []

    def test_redirect_to_an_allowlisted_host_behind_a_backslash(self, internal, public_name):
        attacker = _Listener(_redirector(
            "http://127.0.0.1:%d\\@media.example.org/secret" % internal.port))
        try:
            with pytest.raises(url_guard.URLNotAllowed):
                url_guard.fetch("http://attacker.test:%d/r" % attacker.port,
                                allowlist=["media.example.org"])
        finally:
            attacker.close()
        assert attacker.hits == ["/r"]
        assert internal.hits == []

    def test_userinfo_is_not_sent_as_the_host_header(self, public_name):
        site = _Listener(_secret)
        try:
            resp = url_guard.fetch("http://user:pw@attacker.test:%d/" % site.port)
            resp.close()
        finally:
            site.close()
        assert site.headers[0]["Host"] == "attacker.test:%d" % site.port

    def test_userinfo_is_dropped_for_an_allowlisted_host(self):
        # An allowlisted host is not pinned, so requests used to see the raw
        # URL and send its user:password as Basic auth.
        site = _Listener(_secret)
        try:
            resp = url_guard.fetch("http://user:pw@127.0.0.1:%d/a" % site.port,
                                   allowlist=["127.0.0.1"])
            resp.close()
        finally:
            site.close()
        assert "Authorization" not in site.headers[0]
        assert resp.url == "http://127.0.0.1:%d/a" % site.port

    def test_proxied_links_do_not_carry_userinfo(self, client, public_name):
        def page(handler, send_body):
            body = b'<html><body><a href="next">n</a></body></html>'
            handler.send_response(200)
            handler.send_header("Content-Type", "text/html")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            if send_body:
                handler.wfile.write(body)

        site = _Listener(page)
        try:
            resp = client.get("/api/web_agent/proxy/http://u:p@attacker.test:%d/dir/" % site.port)
        finally:
            site.close()
        html = resp.get_data(as_text=True)
        assert "http://attacker.test:%d/dir/next" % site.port in html
        assert "u:p@" not in html

    def test_final_url_names_the_host_not_the_pinned_address(self, public_name):
        site = _Listener(_secret)
        try:
            resp = url_guard.fetch("http://attacker.test:%d/a" % site.port)
            resp.close()
        finally:
            site.close()
        assert resp.url == "http://attacker.test:%d/a" % site.port

    @pytest.mark.parametrize("url", [
        "http://bücher.de/x",            # urllib3 punycodes it; still the same host
        "http://EXAMPLE.com:8080/x",
        "http://[2001:db8::1]:8080/x",
        "http://user:pw@example.com/",
    ])
    def test_ordinary_urls_are_not_called_ambiguous(self, url):
        from urllib.parse import urlparse
        url_guard._parsers_agree(url, urlparse(url))
