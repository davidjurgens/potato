"""
Client ID Metadata Documents, redirect matching and PKCE for the MCP OAuth
server. The fetch is stubbed where the test is about what the document says;
the SSRF case runs the real guard, which refuses before any connection.
"""

import base64
import hashlib
import json
import time

import pytest

from potato.mcp_server import oauth, oauth_store
from tests.helpers.test_utils import create_test_directory

CLIENT = "https://connector.example/oauth/client.json"


class _Response:
    def __init__(self, body, url=CLIENT, status=200):
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.url = url
        self.status_code = status
        self.headers = {}
        self.closed = False

    def iter_content(self, chunk_size=1024):
        yield self._body

    def close(self):
        self.closed = True


@pytest.fixture
def config(monkeypatch):
    cfg = {"task_dir": create_test_directory(f"mcp_oauth_cimd_{time.time_ns()}"),
           "mcp": {"enabled": True, "oauth": {"enabled": True}}}
    monkeypatch.setattr(oauth, "_config", lambda: cfg)
    return cfg


def _serve(monkeypatch, response):
    calls = []

    def fake_fetch(url, **kwargs):
        calls.append((url, kwargs))
        if isinstance(response, Exception):
            raise response
        return response

    from potato.server_utils import url_guard
    monkeypatch.setattr(url_guard, "fetch", fake_fetch)
    return calls


def _doc(**overrides):
    doc = {"client_id": CLIENT, "client_name": "Connector",
           "redirect_uris": ["https://connector.example/callback"]}
    doc.update(overrides)
    return doc


class TestClientMetadataDocuments:
    def test_a_good_document_is_accepted_and_cached(self, config, monkeypatch):
        calls = _serve(monkeypatch, _Response(_doc()))
        client = oauth.resolve_client(CLIENT)
        assert client["client_name"] == "Connector"
        assert client["redirect_uris"] == ["https://connector.example/callback"]
        assert calls[0][1]["max_bytes"] == oauth.CLIENT_DOC_MAX_BYTES
        # Second lookup is served from the store, not fetched again.
        oauth.resolve_client(CLIENT)
        assert len(calls) == 1

    def test_the_document_must_name_its_own_url(self, config, monkeypatch):
        _serve(monkeypatch, _Response(_doc(client_id="https://other.example/c.json")))
        with pytest.raises(oauth.ClientError, match="same client_id"):
            oauth.resolve_client(CLIENT)

    def test_a_redirect_to_another_document_is_refused(self, config, monkeypatch):
        _serve(monkeypatch, _Response(_doc(), url="https://other.example/c.json"))
        with pytest.raises(oauth.ClientError, match="redirected"):
            oauth.resolve_client(CLIENT)

    def test_unsafe_redirect_uris_are_refused(self, config, monkeypatch):
        for bad in ("javascript:alert(1)", "http://evil.example/cb",
                    "https://connector.example/cb#frag"):
            _serve(monkeypatch, _Response(_doc(redirect_uris=[bad])))
            with pytest.raises(oauth.ClientError, match="unsafe redirect"):
                oauth.resolve_client(CLIENT)

    def test_confidential_clients_are_refused(self, config, monkeypatch):
        _serve(monkeypatch, _Response(_doc(token_endpoint_auth_method="client_secret_basic")))
        with pytest.raises(oauth.ClientError, match="public clients"):
            oauth.resolve_client(CLIENT)

    def test_a_non_json_document_is_refused(self, config, monkeypatch):
        _serve(monkeypatch, _Response(b"<html>hi</html>"))
        with pytest.raises(oauth.ClientError, match="not JSON"):
            oauth.resolve_client(CLIENT)

    def test_a_non_https_client_id_is_refused_before_any_fetch(self, config, monkeypatch):
        calls = _serve(monkeypatch, _Response(_doc()))
        for bad in ("http://connector.example/c.json", "https://connector.example/",
                    "not a url"):
            with pytest.raises(oauth.ClientError, match="https URL"):
                oauth.resolve_client(bad)
        assert calls == []

    def test_the_host_allowlist_applies(self, config, monkeypatch):
        config["mcp"]["oauth"]["allowed_client_hosts"] = ["claude.ai"]
        calls = _serve(monkeypatch, _Response(_doc()))
        with pytest.raises(oauth.ClientError, match="allowed_client_hosts"):
            oauth.resolve_client(CLIENT)
        assert calls == []

    def test_a_private_address_is_never_fetched(self, config):
        # The real guard: 127.0.0.1 and metadata addresses are refused.
        for url in ("https://127.0.0.1/client.json",
                    "https://169.254.169.254/latest/meta-data"):
            with pytest.raises(oauth.ClientError, match="could not fetch"):
                oauth.resolve_client(url)


    def test_the_fetch_error_does_not_describe_the_network(self, config):
        # url_guard says what a name resolves to; that stays in the log.
        with pytest.raises(oauth.ClientError) as e:
            oauth.resolve_client("https://localhost/client.json")
        assert "127.0.0.1" not in str(e.value)
        assert "loopback" not in str(e.value)

    def test_adding_the_allowlist_drops_a_cached_client(self, config, monkeypatch):
        _serve(monkeypatch, _Response(_doc()))
        oauth.resolve_client(CLIENT)
        config["mcp"]["oauth"]["allowed_client_hosts"] = ["claude.ai"]
        with pytest.raises(oauth.ClientError, match="allowed_client_hosts"):
            oauth.resolve_client(CLIENT)

    def test_with_an_allowlist_a_self_registered_client_is_refused(self, config):
        from potato.mcp_server import oauth_store

        oauth_store.save_client(config, "dyn_x", {"client_id": "dyn_x", "client_name": "x",
                                                  "redirect_uris": ["https://x.example/cb"]},
                                dynamic=True)
        assert oauth.resolve_client("dyn_x")["client_id"] == "dyn_x"
        config["mcp"]["oauth"]["allowed_client_hosts"] = ["claude.ai"]
        with pytest.raises(oauth.ClientError, match="allowed_client_hosts"):
            oauth.resolve_client("dyn_x")


class TestReadDeadline:
    def test_a_slow_body_is_cut_off(self, monkeypatch):
        import itertools

        from potato.server_utils import url_guard

        clock = itertools.count(0, 3)  # every chunk arrives three seconds later
        monkeypatch.setattr("time.monotonic", lambda: next(clock))

        class Slow:
            closed = False

            def iter_content(self, chunk_size):
                while True:
                    yield b"x"

            def close(self):
                self.closed = True

        slow = Slow()
        with pytest.raises(url_guard.URLNotAllowed, match="longer than"):
            url_guard.read_capped(slow, 1024, deadline=10)
        assert slow.closed


class TestRedirectMatching:
    def test_exact_match(self):
        assert oauth._redirect_allowed(["https://a.example/cb"], "https://a.example/cb")
        assert not oauth._redirect_allowed(["https://a.example/cb"], "https://a.example/cb2")
        assert not oauth._redirect_allowed(["https://a.example/cb"],
                                           "https://a.example:444/cb")

    def test_loopback_ignores_only_the_port(self):
        registered = ["http://127.0.0.1:1/cb"]
        assert oauth._redirect_allowed(registered, "http://127.0.0.1:5555/cb")
        assert not oauth._redirect_allowed(registered, "http://127.0.0.1:5555/other")
        assert not oauth._redirect_allowed(registered, "http://localhost:5555/cb")
        assert not oauth._redirect_allowed(registered, "https://127.0.0.1:5555/cb")


class TestPkce:
    def test_s256(self):
        verifier = "a" * 64
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        assert oauth._pkce_ok(verifier, challenge)
        assert not oauth._pkce_ok("b" * 64, challenge)
        assert not oauth._pkce_ok("a" * 10, challenge)  # too short to be a verifier


class TestStore:
    def test_access_tokens_never_outlive_the_grant(self, config):
        grant = oauth_store.create_grant(
            config, client_id="c", client_name="c", machine_id=None, role="annotator",
            tools=["get_status"], days=0.01, approved_by="t")  # ~14 minutes
        tokens = oauth_store.issue_tokens(config, grant)
        assert tokens["expires_in"] <= 0.01 * 86400 + 1

    def test_an_expired_grant_issues_nothing_and_resolves_nobody(self, config, monkeypatch):
        grant = oauth_store.create_grant(
            config, client_id="c", client_name="c", machine_id=None, role="annotator",
            tools=None, days=1, approved_by="t")
        tokens = oauth_store.issue_tokens(config, grant)
        assert oauth_store.principal_for_access_token(tokens["access_token"], config)
        later = time.time() + 2 * 86400
        monkeypatch.setattr(oauth_store, "_now", lambda: later)
        assert oauth_store.principal_for_access_token(tokens["access_token"], config) is None
        with pytest.raises(ValueError):
            oauth_store.issue_tokens(config, grant)

    def test_secrets_are_stored_only_as_digests(self, config):
        grant = oauth_store.create_grant(
            config, client_id="c", client_name="c", machine_id=None, role="annotator",
            tools=None, days=1, approved_by="t")
        tokens = oauth_store.issue_tokens(config, grant)
        db = oauth_store._db(config)
        stored = [r["token_hash"] for r in db.execute("SELECT token_hash FROM oauth_tokens")]
        assert tokens["access_token"] not in stored
        assert oauth_store.digest(tokens["access_token"]) in stored

    def test_lowering_max_role_lowers_live_grants(self, config):
        config["mcp"]["oauth"]["max_role"] = "admin"
        grant = oauth_store.create_grant(
            config, client_id="c", client_name="c", machine_id=None, role="admin",
            tools=None, days=1, approved_by="t")
        tokens = oauth_store.issue_tokens(config, grant)
        assert oauth_store.principal_for_access_token(
            tokens["access_token"], config).role == "admin"
        config["mcp"]["oauth"]["max_role"] = "annotator"
        assert oauth_store.principal_for_access_token(
            tokens["access_token"], config).role == "annotator"

    def test_two_clients_with_one_name_do_not_share_a_rate_limit(self, config):
        keys = set()
        for client in ("https://a.example/c.json", "https://b.example/c.json"):
            grant = oauth_store.create_grant(
                config, client_id=client, client_name="Claude", machine_id=None,
                role="annotator", tools=None, days=1, approved_by="t")
            tokens = oauth_store.issue_tokens(config, grant)
            principal = oauth_store.principal_for_access_token(tokens["access_token"], config)
            assert principal.name == "oauth:Claude"
            keys.add(principal.limit_key)
        assert len(keys) == 2


class TestDynamicRegistration:
    def _client(self, config):
        from flask import Flask

        config["mcp"]["oauth"]["allow_dynamic_registration"] = True
        app = Flask(__name__)
        app.secret_key = "t"
        # The audit log goes under this config's task_dir, not the cwd.
        app.config["mcp_task_config"] = config
        app.register_blueprint(oauth.oauth_bp)
        return app.test_client()

    def _register(self, client):
        return client.post(oauth.REGISTER_PATH, json={
            "client_name": "x", "redirect_uris": ["http://127.0.0.1:5000/cb"]})

    @pytest.fixture(autouse=True)
    def fresh_counts(self):
        oauth._REGISTRATIONS.clear()
        yield
        oauth._REGISTRATIONS.clear()

    def test_one_address_gets_a_few_registrations(self, config, monkeypatch):
        monkeypatch.setattr(oauth, "DYNAMIC_CLIENTS_PER_ADDRESS_PER_HOUR", 2)
        client = self._client(config)
        assert self._register(client).status_code == 201
        assert self._register(client).status_code == 201
        assert self._register(client).status_code == 429
        # Another address still registers.
        other = client.post(oauth.REGISTER_PATH, environ_base={"REMOTE_ADDR": "10.0.0.9"},
                            json={"client_name": "x",
                                  "redirect_uris": ["http://127.0.0.1:5000/cb"]})
        assert other.status_code == 201

    def test_all_addresses_share_a_ceiling(self, config, monkeypatch):
        monkeypatch.setattr(oauth, "DYNAMIC_CLIENTS_PER_HOUR", 1)
        client = self._client(config)
        assert self._register(client).status_code == 201
        other = client.post(oauth.REGISTER_PATH, environ_base={"REMOTE_ADDR": "10.0.0.9"},
                            json={"client_name": "x",
                                  "redirect_uris": ["http://127.0.0.1:5000/cb"]})
        assert other.status_code == 429

    def test_a_client_nobody_approved_is_dropped_after_a_day(self, config, monkeypatch):
        from potato.mcp_server import oauth_store

        oauth_store.save_client(config, "dyn_old", {"client_id": "dyn_old"}, dynamic=True)
        oauth_store.save_client(config, "dyn_kept", {"client_id": "dyn_kept"}, dynamic=True)
        oauth_store.create_grant(config, client_id="dyn_kept", client_name="k",
                                 machine_id=None, role="annotator", tools=None, days=30,
                                 approved_by="t")
        later = time.time() + oauth_store.UNAPPROVED_CLIENT_SECONDS + 10
        monkeypatch.setattr(oauth_store, "_now", lambda: later)
        oauth_store.save_client(config, "dyn_new", {"client_id": "dyn_new"}, dynamic=True)
        assert oauth_store.get_client(config, "dyn_old") is None
        assert oauth_store.get_client(config, "dyn_kept") is not None
        assert oauth_store.get_client(config, "dyn_new") is not None

    def test_an_allowlist_closes_registration(self, config):
        client = self._client(config)
        config["mcp"]["oauth"]["allowed_client_hosts"] = ["claude.ai"]
        assert self._register(client).status_code == 403


class TestApproverRoles:
    @pytest.fixture
    def rbac(self, monkeypatch):
        from potato.server_utils.rbac import RBACManager

        manager = RBACManager({"rbac": {
            "roles": {"user_manager": ["manage_users"]},
            "user_role_assignments": {"mgr": "user_manager", "lead": "admin",
                                      "adj": "adjudicator"}}})
        monkeypatch.setattr("potato.server_utils.rbac.get_rbac_manager", lambda: manager)

    def test_the_admin_key_may_grant_any_role(self, rbac):
        assert oauth.approvable_roles("admin-key") == oauth.ROLE_ORDER

    def test_a_user_grants_only_roles_they_hold(self, rbac):
        assert oauth.approvable_roles("lead") == oauth.ROLE_ORDER
        assert oauth.approvable_roles("adj") == ("annotator", "adjudicator")
        assert oauth.approvable_roles("mgr") == ()

    def test_the_consent_choices_follow_the_approver(self, rbac, config):
        config["mcp"]["oauth"]["max_role"] = "admin"
        assert oauth._consent_choices("adj")["roles"] == ["annotator", "adjudicator"]
        assert oauth._consent_choices("mgr")["roles"] == []


class TestTheFetchHasAWallClock:
    def _drip_server(self, headers_first=True):
        import http.server
        import threading
        import time as _time

        stop = threading.Event()

        class Drip(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if headers_first:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                try:
                    for _ in range(200):  # one byte every 0.1 s, for 20 s
                        if stop.is_set():
                            return
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        _time.sleep(0.1)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Drip)
        server.stop = stop
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    @pytest.mark.parametrize("headers_first", [True, False])
    def test_a_dripping_document_is_cut_off_at_the_deadline(self, config, monkeypatch,
                                                            headers_first):
        import threading
        import time as _time

        import requests

        server = self._drip_server(headers_first)
        url = f"http://127.0.0.1:{server.server_port}/c.json"

        def fetch(_client_id, **kwargs):
            # The real guard refuses loopback, so the fetch is made through
            # its watched adapter directly; the timing is what is tested.
            session = requests.Session()
            session.mount("http://", url_guard._watched_adapter())
            url_guard._SOCKET_WATCH.on_socket = kwargs.get("on_socket")
            try:
                response = session.get(url, stream=True, timeout=5)
            finally:
                url_guard._SOCKET_WATCH.on_socket = None
            response.url = _client_id
            return response

        from potato.server_utils import url_guard
        monkeypatch.setattr(url_guard, "fetch", fetch)
        monkeypatch.setattr(oauth, "CLIENT_DOC_DEADLINE_SECONDS", 1)
        try:
            started = _time.monotonic()
            with pytest.raises(oauth.ClientError, match="could not fetch"):
                oauth.resolve_client(CLIENT)
            assert _time.monotonic() - started < 2
            # The socket was shut down, before or after the headers, so the
            # abandoned fetch ends too and gives its slot back.
            if True:
                deadline = _time.monotonic() + 5
                while any(t.name == "potato-cimd-fetch" for t in threading.enumerate()):
                    assert _time.monotonic() < deadline, "the fetch thread kept running"
                    _time.sleep(0.05)
        finally:
            server.stop.set()
            server.shutdown()

    def test_lookups_in_flight_are_capped(self, config, monkeypatch):
        held = []
        for _ in range(4):
            assert oauth._CLIENT_DOC_SLOTS.acquire(blocking=False)
            held.append(1)
        try:
            calls = _serve(monkeypatch, _Response(_doc()))
            with pytest.raises(oauth.ClientError, match="in progress"):
                oauth.resolve_client(CLIENT)
            assert calls == []
        finally:
            for _ in held:
                oauth._CLIENT_DOC_SLOTS.release()
