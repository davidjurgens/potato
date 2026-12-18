"""
Redirects from a URL data source, and the headers that follow them.

``URLSource`` fetched with ``urllib.request.urlopen``, which follows redirects
itself and copies every header but Content-Length and Content-Type to the
next hop. A configured public URL that answered 302 to loopback got a request
to loopback carrying the source's ``Authorization`` and ``X-Api-Key``; the one
address check ran on the connected socket after that request had been sent.

Each test runs real listeners and asserts what they received. An exception
from the source alone would not show that nothing was sent; the old code
raised too, after the internal listener had the credentials.
"""

import socket

import pytest

from potato.data_sources.base import SourceConfig
from potato.data_sources.sources.url_source import URLSource, is_private_ip
from potato.server_utils import url_guard
from tests.unit.test_web_proxy_ssrf import _Listener, _redirector

CREDENTIALS = {"Authorization": "Bearer CANARY-TOKEN", "X-Api-Key": "CANARY-KEY"}


def _jsonl(handler, send_body):
    body = b'{"id": "1", "text": "hello"}\n'
    handler.send_response(200)
    handler.send_header("Content-Type", "application/x-ndjson")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if send_body:
        handler.wfile.write(body)


@pytest.fixture
def listeners():
    made = []

    def make(body):
        listener = _Listener(body)
        made.append(listener)
        return listener

    yield make
    for listener in made:
        listener.close()


@pytest.fixture
def public_names(monkeypatch):
    """``data.test`` and ``elsewhere.test`` pass the guard as public hosts
    on loopback. Every other name, including a literal 127.0.0.1 in a
    redirect, goes through the real check."""
    real = url_guard.resolve_public_addresses

    def resolve(hostname, port):
        if hostname in ("data.test", "elsewhere.test"):
            return [(socket.AF_INET, "127.0.0.1")]
        return real(hostname, port)

    monkeypatch.setattr(url_guard, "resolve_public_addresses", resolve)


def _source(url, **extra):
    return URLSource(SourceConfig.from_dict(
        {"type": "url", "id": "remote", "url": url, "headers": dict(CREDENTIALS), **extra}))


class TestRedirectToInternal:
    def test_redirect_to_loopback_is_never_requested(self, listeners, public_names):
        internal = listeners(_jsonl)
        public = listeners(_redirector("http://127.0.0.1:%d/internal.json" % internal.port))

        with pytest.raises(ValueError, match="loopback"):
            _source("http://data.test:%d/data.json" % public.port)._fetch_data()

        assert public.hits == ["/data.json"]
        assert internal.hits == []

    @pytest.mark.parametrize("address", [
        "::ffff:127.0.0.1", "0.0.0.1", "100.64.0.1", "64:ff9b::a9fe:a9fe",
        "127.0.0.1", "169.254.169.254", "10.0.0.1",
    ])
    def test_internal_spellings_count_as_private(self, address):
        assert is_private_ip(address) is True

    def test_public_address_is_not_private(self):
        assert is_private_ip("8.8.8.8") is False


class TestCredentialHeaders:
    def test_dropped_on_a_redirect_to_another_host(self, listeners, public_names):
        target = listeners(_jsonl)
        public = listeners(_redirector("http://elsewhere.test:%d/data.json" % target.port))

        items = _source("http://data.test:%d/start" % public.port)._fetch_data()

        assert items == [{"id": "1", "text": "hello"}]
        assert public.headers[0]["Authorization"] == "Bearer CANARY-TOKEN"
        received = target.headers[0]
        assert "Authorization" not in received
        assert "X-Api-Key" not in received
        assert received["User-Agent"] == "Potato-Annotation-Tool/1.0"

    def test_kept_on_a_redirect_within_the_same_origin(self, listeners, public_names):
        def same_host(handler, send_body):
            if handler.path == "/start":
                _redirector("/data.json")(handler, send_body)
            else:
                _jsonl(handler, send_body)

        site = listeners(same_host)

        _source("http://data.test:%d/start" % site.port)._fetch_data()

        assert site.hits == ["/start", "/data.json"]
        assert site.headers[1]["Authorization"] == "Bearer CANARY-TOKEN"
        assert site.headers[1]["X-Api-Key"] == "CANARY-KEY"

    def test_dropped_on_a_redirect_to_another_port(self, listeners, public_names):
        # Same host name, different port: a different origin.
        target = listeners(_jsonl)
        public = listeners(_redirector("http://data.test:%d/data.json" % target.port))

        _source("http://data.test:%d/start" % public.port)._fetch_data()

        assert "Authorization" not in target.headers[0]
        assert "X-Api-Key" not in target.headers[0]

    def test_dropped_even_with_the_address_check_off(self, listeners):
        # block_private_ips: false is the operator trusting internal hosts,
        # not handing the source's credentials to whatever it redirects to.
        target = listeners(_jsonl)
        public = listeners(_redirector("http://localhost:%d/data.json" % target.port))

        _source("http://127.0.0.1:%d/start" % public.port,
                block_private_ips=False)._fetch_data()

        assert target.hits == ["/data.json"]
        assert "Authorization" not in target.headers[0]
        assert "X-Api-Key" not in target.headers[0]


class TestAllowedDomains:
    def test_redirect_off_the_list_is_never_requested(self, listeners, public_names):
        target = listeners(_jsonl)
        public = listeners(_redirector("http://elsewhere.test:%d/data.json" % target.port))

        with pytest.raises(ValueError, match="allowed hosts"):
            _source("http://data.test:%d/start" % public.port,
                    allowed_domains=["data.test"])._fetch_data()

        assert public.hits == ["/start"]
        assert target.hits == []

    def test_a_listed_host_is_fetched(self, listeners, public_names):
        site = listeners(_jsonl)
        items = _source("http://data.test:%d/data.json" % site.port,
                        allowed_domains=["data.test"])._fetch_data()
        assert items == [{"id": "1", "text": "hello"}]


    def test_a_single_host_as_a_string(self, listeners, public_names):
        site = listeners(_jsonl)
        source = _source("http://data.test:%d/data.json" % site.port,
                         allowed_domains="data.test")
        assert source.validate_config() == []
        assert source._fetch_data() == [{"id": "1", "text": "hello"}]

    def test_host_names_compare_in_lower_case(self, listeners, public_names):
        site = listeners(_jsonl)
        source = _source("http://DATA.test:%d/data.json" % site.port,
                         allowed_domains=["Data.Test"])
        assert source.validate_config() == []
        assert source._fetch_data() == [{"id": "1", "text": "hello"}]

    def test_validation_and_fetch_agree_on_an_unlisted_host(self):
        source = _source("http://other.test/data.json", allowed_domains=["DATA.test"])
        assert any("allowed domains" in e for e in source.validate_config())


class TestOptOut:
    def test_block_private_ips_false_still_reaches_loopback(self, listeners):
        site = listeners(_jsonl)
        items = _source("http://127.0.0.1:%d/data.json" % site.port,
                        block_private_ips=False)._fetch_data()
        assert items == [{"id": "1", "text": "hello"}]
        assert site.headers[0]["Authorization"] == "Bearer CANARY-TOKEN"

    def test_direct_loopback_is_refused_by_default(self, listeners):
        site = listeners(_jsonl)
        with pytest.raises(ValueError):
            _source("http://127.0.0.1:%d/data.json" % site.port)._fetch_data()
        assert site.hits == []


class TestResponseHandling:
    def test_http_error_is_a_runtime_error(self, listeners, public_names):
        def missing(handler, send_body):
            handler.send_response(404)
            handler.send_header("Content-Length", "0")
            handler.end_headers()

        site = listeners(missing)
        with pytest.raises(RuntimeError, match="HTTP error 404"):
            _source("http://data.test:%d/data.json" % site.port)._fetch_data()

    def test_oversized_body_is_refused(self, listeners, public_names, monkeypatch):
        def big(handler, send_body):
            body = b'{"id": "1", "text": "' + b"x" * 4096 + b'"}\n'
            handler.send_response(200)
            handler.send_header("Content-Type", "application/x-ndjson")
            handler.end_headers()   # no Content-Length: only the read cap stops it
            if send_body:
                handler.wfile.write(body)

        site = listeners(big)
        source = _source("http://data.test:%d/data.json" % site.port)
        source._max_size_bytes = 1024
        with pytest.raises(ValueError, match="size limit"):
            source._fetch_data()
