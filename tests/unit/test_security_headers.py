"""
Opt-in security headers and the HTTP-to-HTTPS redirect (security_headers.py),
on a bare Flask app so the scheme can be set per request.
"""

from unittest.mock import patch

import pytest
from flask import Flask

from potato.server_utils import security_headers


def _app(settings):
    app = Flask(__name__)

    @app.route("/page")
    def page():
        return "ok"

    @app.route("/framed")
    def framed():
        return "ok", 200, {"Referrer-Policy": "no-referrer"}

    @app.route("/health")
    def health():
        return "ok"

    security_headers.install(app)
    patcher = patch("potato.server_utils.config_module.config", {"security_headers": settings})
    patcher.start()
    return app, patcher


@pytest.fixture
def make():
    patchers = []

    def build(settings):
        app, p = _app(settings)
        patchers.append(p)
        return app.test_client()
    yield build
    # Reverse order: two patches of the same attribute restore each other's
    # value, so stopping them first-to-last left the first fake config in
    # place for every later test in the process.
    for p in reversed(patchers):
        p.stop()


def test_off_by_default(make):
    r = make({}).get("/page")
    assert "X-Content-Type-Options" not in r.headers


def test_headers_when_on(make):
    c = make({"enabled": True})
    r = c.get("/page")
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "Strict-Transport-Security" not in r.headers          # plain HTTP
    secure = c.get("/page", base_url="https://study.example.org")
    assert secure.headers["Strict-Transport-Security"] == "max-age=31536000"
    assert "X-Frame-Options" not in secure.headers


def test_a_routes_own_header_wins(make):
    r = make({"enabled": True}).get("/framed")
    assert r.headers["Referrer-Policy"] == "no-referrer"


def test_subdomains_and_zero_max_age(make):
    c = make({"enabled": True, "hsts_include_subdomains": True})
    r = c.get("/page", base_url="https://x.org")
    assert r.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"
    c = make({"enabled": True, "hsts_max_age": 0})
    assert "Strict-Transport-Security" not in c.get("/page", base_url="https://x.org").headers


def test_https_redirect_keeps_the_method_and_spares_probes(make):
    c = make({"enabled": True, "https_redirect": True})
    r = c.post("/page?x=1")
    assert r.status_code == 308
    assert r.headers["Location"] == "https://localhost/page?x=1"
    assert c.get("/health").status_code == 200
    assert c.get("/page", base_url="https://localhost").status_code == 200


def test_redirect_needs_enabled(make):
    assert make({"https_redirect": True}).get("/page").status_code == 200


def test_redirect_goes_to_the_configured_host_not_the_host_header(make):
    c = make({"enabled": True, "https_redirect": True, "redirect_host": "study.example.org"})
    r = c.get("/page?a=b", headers={"Host": "evil.example.com"})
    assert r.headers["Location"] == "https://study.example.org/page?a=b"


def test_redirect_without_proxy_fix_warns_at_start(caplog, monkeypatch):
    monkeypatch.delenv("POTATO_PROXY_FIX", raising=False)
    app = Flask("w")
    with caplog.at_level("WARNING"):
        security_headers.install(app, {"security_headers": {"enabled": True,
                                                            "https_redirect": True}})
    assert "POTATO_PROXY_FIX" in caplog.text
    caplog.clear()
    monkeypatch.setenv("POTATO_PROXY_FIX", "1")
    with caplog.at_level("WARNING"):
        security_headers.install(Flask("w2"), {"security_headers": {"enabled": True,
                                                                    "https_redirect": True}})
    assert "POTATO_PROXY_FIX" not in caplog.text
