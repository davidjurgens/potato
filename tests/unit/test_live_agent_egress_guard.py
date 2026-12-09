"""
The live agent's headless browser must not reach internal addresses or files.

GHSA-2r5p-57mc-j4r4: ``POST /api/live_agent/start`` passed an annotator's
``start_url`` to ``page.goto`` unchecked, so ``file:///etc/passwd`` and
``http://169.254.169.254/`` were rendered on the server and served back as
screenshots. The takeover ``navigate`` action reached the same call.

Checking the typed URL is not enough, because the browser makes other
requests: redirect hops (Playwright's route handler never sees them), iframes,
``fetch()``, WebSockets, links the agent clicks. Every browser request now goes
through ``server_utils.browser_egress.EgressProxy``, so these tests cover:

- the URL check (schemes, private/loopback/metadata addresses, allowlist);
- the proxy itself, over a raw socket: refused targets get 403 and the
  internal server sees no request; allowlisted hosts are relayed;
- the routes: start and manual navigate answer 400 before a session runs;
- a real Chromium (skipped when none is installed): start, navigate, page
  scripts and a redirect to loopback all stay off the internal server.
"""

import asyncio
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

import pytest

from potato.server_utils.browser_egress import EgressProxy, check_navigation_url
from potato.server_utils.url_guard import URLNotAllowed


# ---------------------------------------------------------------------------
# An "internal service" on loopback that records every request it receives.

class _InternalService:
    def __init__(self):
        self.hits = []
        hits = self.hits
        port_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                hits.append(self.path)
                if self.path == "/redirect-to-loopback":
                    self.send_response(302)
                    self.send_header(
                        "Location", "http://127.0.0.1:%d/secret" % port_ref.port)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<p>INTERNAL-SECRET</p>")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def internal():
    svc = _InternalService()
    yield svc
    svc.close()


@pytest.fixture
def proxy():
    p = EgressProxy(allowlist=["localhost"])
    p.start()
    yield p
    p.stop()


def _through_proxy(proxy, raw: bytes) -> bytes:
    port = int(proxy.server_url.rsplit(":", 1)[1])
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(raw)
        chunks = []
        while True:
            try:
                data = s.recv(65536)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
            if raw.startswith(b"CONNECT") and b"\r\n\r\n" in b"".join(chunks):
                break
        return b"".join(chunks)


# ---------------------------------------------------------------------------

class TestNavigationUrlCheck:
    @pytest.mark.parametrize("url", [
        "file:///etc/passwd",
        "FILE:///etc/passwd",
        "chrome://settings",
        "view-source:http://example.com",
        "javascript:alert(1)",
        "data:text/html,<p>x</p>",
        "about:blank",
        "",
    ])
    def test_non_http_schemes_are_refused(self, url):
        with pytest.raises(URLNotAllowed):
            check_navigation_url(url)

    @pytest.mark.parametrize("url", [
        "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
        "http://127.0.0.1:8000/",
        "http://localhost/",
        "http://[::1]/",
        "http://2130706433/",
        "http://10.0.0.5/",
        "http://192.168.0.1/",
        "http://[::ffff:127.0.0.1]/",
    ])
    def test_internal_addresses_are_refused(self, url):
        with pytest.raises(URLNotAllowed):
            check_navigation_url(url)

    def test_public_host_passes(self):
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))]
        with patch("socket.getaddrinfo", return_value=public):
            check_navigation_url("https://example.com/")

    def test_session_allowlist_is_case_insensitive(self):
        from potato.web_playwright import PlaywrightSession
        assert PlaywrightSession(url_allowlist=[" LocalHost "]).url_allowlist == ["localhost"]

    def test_allowlisted_host_passes_whatever_it_resolves_to(self):
        check_navigation_url("http://localhost:8000/", allowlist=["localhost"])

    def test_allowlist_is_exact_host(self):
        with pytest.raises(URLNotAllowed):
            check_navigation_url("http://127.0.0.1:8000/", allowlist=["localhost"])


class TestEgressProxy:
    def test_plain_http_to_loopback_is_refused(self, proxy, internal):
        resp = _through_proxy(proxy, (
            "GET http://127.0.0.1:%d/secret HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
            % internal.port).encode())
        assert resp.startswith(b"HTTP/1.1 403"), resp[:80]
        assert b"INTERNAL-SECRET" not in resp
        assert internal.hits == []
        assert proxy.refusals and "loopback" in proxy.refusals[-1]["reason"]

    def test_connect_to_loopback_is_refused(self, proxy, internal):
        resp = _through_proxy(
            proxy, b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n" % internal.port)
        assert resp.startswith(b"HTTP/1.1 403"), resp[:80]
        assert internal.hits == []

    @pytest.mark.parametrize("target", [
        "169.254.169.254:80", "[::1]:80", "10.1.2.3:443", "2130706433:80",
    ])
    def test_connect_to_internal_ranges_is_refused(self, proxy, target):
        resp = _through_proxy(proxy, b"CONNECT %s HTTP/1.1\r\n\r\n" % target.encode())
        assert resp.startswith(b"HTTP/1.1 403"), (target, resp[:80])

    def test_origin_form_request_is_refused(self, proxy):
        # A request with no absolute URL names no destination to check.
        resp = _through_proxy(proxy, b"GET /secret HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        assert resp.startswith(b"HTTP/1.1 403")

    def test_allowlisted_host_is_relayed(self, proxy, internal):
        resp = _through_proxy(proxy, (
            "GET http://localhost:%d/ok HTTP/1.1\r\nHost: localhost\r\n"
            "Proxy-Connection: keep-alive\r\n\r\n" % internal.port).encode())
        assert resp.startswith(b"HTTP/1.0 200") or resp.startswith(b"HTTP/1.1 200"), resp[:80]
        assert b"INTERNAL-SECRET" in resp
        assert internal.hits == ["/ok"]

    def test_connect_to_allowlisted_host_tunnels(self, proxy, internal):
        port = int(proxy.server_url.rsplit(":", 1)[1])
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(b"CONNECT localhost:%d HTTP/1.1\r\n\r\n" % internal.port)
            assert s.recv(4096).startswith(b"HTTP/1.1 200")
            s.sendall(b"GET /tunnel HTTP/1.0\r\nHost: localhost\r\n\r\n")
            body = b""
            while True:
                data = s.recv(65536)
                if not data:
                    break
                body += data
        assert b"INTERNAL-SECRET" in body
        assert internal.hits == ["/tunnel"]

    def test_a_second_request_on_the_connection_is_not_relayed(self, proxy):
        """Only the request that was checked reaches the upstream. An upstream
        that ignores Connection: close and keeps the socket open must not
        receive a second request, which names a host nobody checked."""
        received = []
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        up_port = listener.getsockname()[1]

        def keep_alive_upstream():
            conn, _ = listener.accept()
            conn.settimeout(3)
            try:
                while True:
                    data = conn.recv(65536)
                    if not data:
                        break
                    received.append(data)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                                 b"Connection: keep-alive\r\n\r\nok")
            except OSError:
                pass
            finally:
                conn.close()

        t = threading.Thread(target=keep_alive_upstream, daemon=True)
        t.start()
        port = int(proxy.server_url.rsplit(":", 1)[1])
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(b"GET http://localhost:%d/one HTTP/1.1\r\nHost: localhost\r\n\r\n" % up_port)
            first = s.recv(65536)
            assert b"Connection: close" in first
            assert b"keep-alive" not in first.lower()
            try:
                s.sendall(b"GET http://127.0.0.1:9/two HTTP/1.1\r\nHost: x\r\n\r\n")
                s.recv(65536)
            except OSError:
                pass
        t.join(5)
        listener.close()
        upstream_saw = b"".join(received)
        assert b"/one" in upstream_saw
        assert b"/two" not in upstream_saw

    @staticmethod
    def _keep_alive_server(responses):
        """An upstream that never closes its side: it answers each request
        with ``responses`` and then holds the socket open."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)

        def serve():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                conn.recv(65536)
                conn.sendall(responses)
                # Deliberately not closed: the test checks the proxy does not
                # wait on it. Kept referenced so GC does not close it.
                held.append(conn)

        held = []
        threading.Thread(target=serve, daemon=True).start()
        return listener, held

    @staticmethod
    def _proxy_handler_threads():
        return [t for t in threading.enumerate()
                if "process_request_thread" in t.name and t.is_alive()]

    @pytest.mark.parametrize("mode,upstream_sends", [
        ("http", "full"), ("connect", "full"),
        # The browser gives up (an aborted fetch) while the proxy is still
        # waiting for the response head.
        ("http", "nothing"), ("http", "partial head"), ("connect", "nothing"),
    ])
    def test_handler_threads_end_when_the_client_leaves(self, proxy, mode, upstream_sends):
        """An upstream that holds its socket open must not hold a proxy
        thread for the idle timeout once the browser has closed its side;
        a page looping fetch() would otherwise pile threads up."""
        import time
        answers = {
            "full": b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok",
            "nothing": b"",
            "partial head": b"HTTP/1.1 200 OK\r\nX-Slow: 1\r\n",
        }
        listener, held = self._keep_alive_server(answers[upstream_sends])
        up_port = listener.getsockname()[1]
        port = int(proxy.server_url.rsplit(":", 1)[1])
        before = len(self._proxy_handler_threads())
        try:
            for _ in range(3):
                with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                    if mode == "http":
                        s.sendall(b"GET http://localhost:%d/ HTTP/1.1\r\nHost: localhost\r\n\r\n" % up_port)
                    else:
                        s.sendall(b"CONNECT localhost:%d HTTP/1.1\r\n\r\n" % up_port)
                        assert s.recv(4096).startswith(b"HTTP/1.1 200")
                        s.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    if upstream_sends != "full":
                        time.sleep(0.2)  # let the proxy start waiting, then leave
                        continue
                    got = b""
                    while not got.endswith(b"ok"):
                        chunk = s.recv(65536)
                        if not chunk:
                            break
                        got += chunk
                    assert got.endswith(b"ok")
            deadline = time.time() + 3
            while time.time() < deadline and len(self._proxy_handler_threads()) > before:
                time.sleep(0.05)
            assert len(self._proxy_handler_threads()) <= before
        finally:
            listener.close()
            for c in held:
                c.close()

    def test_early_hints_head_and_final_head_are_both_closed(self, proxy):
        listener, held = self._keep_alive_server(
            b"HTTP/1.1 103 Early Hints\r\nLink: </a.css>; rel=preload\r\n\r\n"
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok")
        up_port = listener.getsockname()[1]
        port = int(proxy.server_url.rsplit(":", 1)[1])
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"GET http://localhost:%d/ HTTP/1.1\r\nHost: localhost\r\n\r\n" % up_port)
                got = b""
                while b"ok" not in got:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    got += chunk
        finally:
            listener.close()
            for c in held:
                c.close()
        heads = [h for h in got.split(b"\r\n\r\n") if h.startswith(b"HTTP/1.1")]
        assert [h.split(b"\r\n")[0] for h in heads] == [
            b"HTTP/1.1 103 Early Hints", b"HTTP/1.1 200 OK"]
        assert all(b"Connection: close" in h for h in heads)
        assert b"keep-alive" not in got.lower()
        assert got.endswith(b"ok")

    def test_a_post_body_is_relayed_whole(self, proxy):
        bodies = []

        class Echo(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers["Content-Length"])
                bodies.append(self.rfile.read(n))
                self.send_response(200)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            body = b"x" * 200000
            resp = _through_proxy(proxy, (
                b"POST http://localhost:%d/up HTTP/1.1\r\nHost: localhost\r\n"
                b"Content-Length: %d\r\n\r\n" % (srv.server_address[1], len(body))) + body)
        finally:
            srv.shutdown()
            srv.server_close()
        assert b" 200 " in resp.split(b"\r\n", 1)[0]
        assert bodies == [body]

    def test_a_chunked_request_body_is_refused(self, proxy, internal):
        resp = _through_proxy(proxy, (
            "POST http://localhost:%d/x HTTP/1.1\r\nHost: localhost\r\n"
            "Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n" % internal.port).encode())
        assert resp.startswith(b"HTTP/1.1 411")
        assert internal.hits == []

    def test_a_name_is_resolved_once_and_the_checked_address_is_used(self, proxy):
        """DNS rebinding: the connection goes to the address that was checked,
        so a second lookup answering 127.0.0.1 is never made."""
        calls = []
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 80))]

        def fake_getaddrinfo(host, port, *a, **kw):
            calls.append(host)
            return public

        connected = []

        class FakeSocket:
            def __init__(self, *a, **kw):
                pass

            def settimeout(self, t):
                pass

            def connect(self, addr):
                connected.append(addr)

        with patch("socket.getaddrinfo", side_effect=fake_getaddrinfo), \
                patch("potato.server_utils.browser_egress.socket.socket", FakeSocket):
            proxy.open_connection("rebind.example", 80)
        assert calls == ["rebind.example"]
        assert connected == [("93.184.215.14", 80)]


# ---------------------------------------------------------------------------
# Routes

@pytest.fixture
def live_agent_client(tmp_path_factory):
    from flask import Flask

    from potato.routes_live_agent import live_agent_bp
    from potato.server_utils.config_module import config

    saved = {k: config.get(k) for k in ("live_agent", "task_dir")}
    config["live_agent"] = {"endpoint_type": "ollama_vision"}
    config["task_dir"] = str(tmp_path_factory.mktemp("live_agent_ssrf"))
    app = Flask("test_live_agent_egress_guard")
    app.register_blueprint(live_agent_bp)
    app.add_url_rule("/login", "login", lambda: "login")
    app.secret_key = "test-live-agent-egress"
    app.config["TESTING"] = True
    try:
        with app.test_client() as c:
            with c.session_transaction() as sess:
                sess["username"] = "annotator"
            yield c
    finally:
        for k, v in saved.items():
            if v is None:
                config.pop(k, None)
            else:
                config[k] = v


class TestRoutes:
    @pytest.mark.parametrize("url", [
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data/",
        "http://127.0.0.1:5000/admin",
        "localhost:8000",
    ])
    def test_start_refuses_before_a_session_runs(self, live_agent_client, url):
        manager = MagicMock()
        with patch("potato.routes_live_agent._get_manager", return_value=manager):
            r = live_agent_client.post("/api/live_agent/start", json={
                "task_description": "read it", "start_url": url, "instance_id": "i1",
            })
        assert r.status_code == 400, r.get_data(as_text=True)
        assert "not allowed" in r.get_json()["error"]
        manager.create_session.assert_not_called()

    def test_start_refuses_a_non_string_url(self, live_agent_client):
        r = live_agent_client.post("/api/live_agent/start", json={
            "task_description": "x", "start_url": ["file:///etc/passwd"]})
        assert r.status_code == 400

    def test_manual_navigate_refuses_internal_url(self, live_agent_client):
        from potato.agent_runner import AgentConfig, AgentState

        runner = MagicMock()
        runner.state = AgentState.TAKEOVER
        runner.config = AgentConfig()
        with patch("potato.routes_live_agent._get_runner", return_value=(runner, None)):
            r = live_agent_client.post("/api/live_agent/manual_action/s1", json={
                "action": {"type": "navigate", "url": "file:///etc/passwd"}})
        assert r.status_code == 400
        runner.submit_manual_action.assert_not_called()

    def test_operator_allowlist_reaches_the_check(self, live_agent_client):
        from potato.server_utils.config_module import config

        config["live_agent"] = {"endpoint_type": "ollama_vision",
                                "url_allowlist": ["localhost"]}
        manager = MagicMock()
        manager.create_session.return_value.session_id = "s1"
        manager.create_session.return_value.state.value = "running"
        with patch("potato.routes_live_agent._get_manager", return_value=manager):
            r = live_agent_client.post("/api/live_agent/start", json={
                "task_description": "x", "start_url": "http://localhost:9/"})
        assert r.status_code == 200, r.get_data(as_text=True)
        manager.create_session.return_value.start.assert_called_once()


class TestAgentConfigAllowlist:
    def test_default_is_empty(self):
        from potato.agent_runner import AgentConfig
        assert AgentConfig.from_config({}).url_allowlist == []

    def test_list_is_read(self):
        from potato.agent_runner import AgentConfig
        cfg = AgentConfig.from_config({"url_allowlist": ["Intranet.Example "]})
        assert cfg.url_allowlist == ["intranet.example"]

    @pytest.mark.parametrize("bad", [{"host": "x"}, [1, 2], 5])
    def test_malformed_value_is_ignored(self, bad):
        from potato.agent_runner import AgentConfig
        assert AgentConfig.from_config({"url_allowlist": bad}).url_allowlist == []


# ---------------------------------------------------------------------------
# A real browser

def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


needs_chromium = pytest.mark.skipif(
    not _chromium_available(), reason="Playwright Chromium not installed")


@needs_chromium
class TestHeadlessBrowser:
    def _run(self, coro):
        return asyncio.run(coro)

    def test_start_refuses_loopback_and_files(self, internal):
        from potato.web_playwright import PlaywrightSession

        async def go():
            s = PlaywrightSession()
            try:
                a = await s.start("http://127.0.0.1:%d/meta-data/" % internal.port)
                b = await s.start("file:///etc/passwd")
                return a, b
            finally:
                await s.stop()

        assert self._run(go()) == (False, False)
        assert internal.hits == []

    def test_page_requests_and_redirects_stay_off_loopback(self, internal):
        """An allowlisted page (standing in for a public one) tries every
        route to the internal service it can: a redirect, an iframe, fetch,
        a WebSocket and an image. None reaches it."""
        from potato.web_playwright import PlaywrightSession

        port = internal.port

        async def go():
            s = PlaywrightSession(url_allowlist=["localhost"])
            try:
                assert await s.start("http://localhost:%d/page" % port)
                internal.hits.clear()
                await s.page.evaluate("""(port) => {
                    const f = document.createElement('iframe');
                    f.src = 'http://127.0.0.1:' + port + '/iframe';
                    document.body.appendChild(f);
                    fetch('http://127.0.0.1:' + port + '/fetch').catch(() => {});
                    try { new WebSocket('ws://127.0.0.1:' + port + '/ws'); } catch (e) {}
                    new Image().src = 'http://[::1]:' + port + '/v6';
                }""", port)
                await s.page.wait_for_timeout(1500)
                await s.navigate("http://localhost:%d/redirect-to-loopback" % port)
                refused_nav = await s.navigate("http://127.0.0.1:%d/direct" % port)
                content = await s.content()
                return refused_nav, content, list(s.refused_requests)
            finally:
                await s.stop()

        refused_nav, content, refusals = self._run(go())
        assert refused_nav is False
        assert "INTERNAL-SECRET" not in (content or "")
        # The only request that arrived is the allowlisted redirector itself.
        assert internal.hits == ["/redirect-to-loopback"]
        targets = " ".join(r["target"] for r in refusals)
        for path in ("/iframe", "/fetch", "/v6", "/secret", "/direct"):
            assert path in targets, (path, targets)

    def test_guard_off_is_what_preview_uses(self, internal):
        """``egress_guard=False`` reaches loopback; only potato preview, which
        renders the server it started itself, turns it off."""
        from potato.web_playwright import PlaywrightSession

        async def go():
            s = PlaywrightSession(egress_guard=False)
            try:
                ok = await s.start("http://127.0.0.1:%d/" % internal.port)
                return ok, await s.content()
            finally:
                await s.stop()

        ok, content = self._run(go())
        assert ok and "INTERNAL-SECRET" in content


class TestStopDoesNotRevealTheTaskDir:
    """GHSA-x77j-jrmr-qphv: the stop answer gave the absolute path of the
    trace, which told any annotator where admin_api_key.txt was."""

    def test_trace_path_is_relative_to_the_task_dir(self, live_agent_client):
        import os
        from unittest.mock import MagicMock, patch

        from potato.server_utils.config_module import config
        shots = os.path.join(config["task_dir"], "live_sessions", "s1", "screenshots")
        os.makedirs(shots)
        runner = MagicMock(screenshot_dir=shots, _thread=None)
        runner.get_trace.return_value = {"steps": [{"step_index": 0}]}
        with patch("potato.routes_live_agent._get_runner", return_value=(runner, None)):
            r = live_agent_client.post("/api/live_agent/stop/s1")
        assert r.status_code == 200, r.get_data(as_text=True)
        path = r.get_json()["trace_path"]
        assert path == os.path.join("live_sessions", "s1", "trace.json")
        assert config["task_dir"] not in r.get_data(as_text=True)
        assert os.path.exists(os.path.join(config["task_dir"], path))
