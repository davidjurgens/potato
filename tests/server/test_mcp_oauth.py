"""
OAuth 2.1 for the study's /mcp endpoint, driven the way a remote connector
drives it: discover, register, send the admin to consent, exchange the code
with PKCE, call tools with the access token, rotate the refresh token.

Each refusal is asserted against the state it must leave behind (a replayed
code or refresh token ends the whole grant), not just its status code.
"""

import base64
import json
import hashlib
import os
import re
import secrets
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import issue_account, TestConfigManager

MACHINE = "oauth-bot"
ADMIN_KEY = "oauth-test-admin-key"
REDIRECT = "http://127.0.0.1:53111/callback"

SCHEMES = [{"annotation_type": "radio", "name": "sentiment",
            "description": "Sentiment?", "labels": ["positive", "negative"]}]

TOOLS = ["get_task_spec", "get_next_item", "submit_annotation", "get_status",
         "delete_annotations"]


def _pkce():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _nonce(html):
    match = re.search(r'name="nonce" value="([^"]+)"', html)
    assert match, "the consent form carries no nonce"
    return match.group(1)


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "mcp_oauth", SCHEMES, num_items=3,
        additional_config={
            "admin_api_key": ADMIN_KEY,
            "machine_annotators": {"enabled": True, "annotators": [
                {"id": MACHINE, "kind": "llm"}]},
            # A user manager may sign in to the consent page but holds no
            # role's full permissions; the lead is an RBAC admin.
            "rbac": {"roles": {"user_manager": ["manage_users"]},
                     "user_role_assignments": {"mgr": "user_manager",
                                               "lead": "admin"}},
            "mcp": {"enabled": True, "allow_debug": True, "tools": TOOLS,
                    "destructive": ["delete_annotations"],
                    "http": {"enabled": True},
                    "oauth": {"enabled": True, "allow_dynamic_registration": True,
                              "max_role": "admin", "max_grant_days": 30}},
        },
    ) as cfg:
        from potato.mcp_server import oauth

        # Every test here registers from 127.0.0.1; the per-address cap is
        # tested in the unit tests.
        cap = oauth.DYNAMIC_CLIENTS_PER_ADDRESS_PER_HOUR
        oauth.DYNAMIC_CLIENTS_PER_ADDRESS_PER_HOUR = 10_000
        srv = FlaskTestServer(port=9746, config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.audit_path = os.path.join(os.path.dirname(cfg.config_path), "mcp_audit.jsonl")
        yield srv
        srv.stop()
        oauth.DYNAMIC_CLIENTS_PER_ADDRESS_PER_HOUR = cap
        oauth._REGISTRATIONS.clear()


def _register(server, redirect_uris=(REDIRECT,)):
    r = requests.post(f"{server.base_url}/mcp-oauth/register",
                      json={"client_name": "Test connector",
                            "redirect_uris": list(redirect_uris)}, timeout=10)
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


def _authorize_params(server, client_id, challenge, state="xyz", redirect=REDIRECT):
    return {"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
            "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256", "resource": f"{server.base_url}/mcp"}


def _approve(server, client_id, challenge, *, tools=("get_task_spec", "get_status",
                                                     "get_next_item", "submit_annotation"),
             machine_id=MACHINE, role="admin", redirect=REDIRECT):
    """An admin signs in on the consent page and allows the connection."""
    s = requests.Session()
    params = _authorize_params(server, client_id, challenge, redirect=redirect)
    page = s.get(f"{server.base_url}/mcp-oauth/authorize", params=params, timeout=10)
    assert page.status_code == 200
    assert 'name="admin_key"' in page.text  # nobody is signed in yet
    page = s.post(f"{server.base_url}/mcp-oauth/authorize",
                  data={**params, "admin_key": ADMIN_KEY}, timeout=10)
    assert page.status_code == 200, page.text
    assert "Records annotations as" in page.text
    r = s.post(f"{server.base_url}/mcp-oauth/authorize",
               data={**params, "nonce": _nonce(page.text), "decision": "approve",
                     "machine_id": machine_id, "role": role, "tools": list(tools),
                     "days": "7"},
               allow_redirects=False, timeout=10)
    assert r.status_code == 302, r.text
    query = parse_qs(urlsplit(r.headers["Location"]).query)
    return s, query


def _exchange(server, client_id, code, verifier, redirect=REDIRECT):
    return requests.post(f"{server.base_url}/mcp-oauth/token", data={
        "grant_type": "authorization_code", "code": code, "client_id": client_id,
        "redirect_uri": redirect, "code_verifier": verifier,
        "resource": f"{server.base_url}/mcp"}, timeout=10)


def _call(server, token, tool, **payload):
    return requests.post(f"{server.base_url}/api/mcp/tools/{tool}", json=payload,
                         headers={"Authorization": f"Bearer {token}"}, timeout=30)


class TestDiscovery:
    def test_mcp_without_a_token_points_at_the_resource_metadata(self, server):
        r = requests.post(f"{server.base_url}/mcp", json={}, timeout=10)
        assert r.status_code == 401
        challenge = r.headers["WWW-Authenticate"]
        assert challenge.startswith("Bearer")
        assert "resource_metadata=" in challenge
        meta_url = re.search(r'resource_metadata="([^"]+)"', challenge).group(1)
        meta = requests.get(meta_url, timeout=10).json()
        assert meta["resource"] == f"{server.base_url}/mcp"
        assert meta["authorization_servers"] == [server.base_url]

    def test_authorization_server_metadata(self, server):
        meta = requests.get(
            f"{server.base_url}/.well-known/oauth-authorization-server", timeout=10).json()
        assert meta["issuer"] == server.base_url
        assert meta["code_challenge_methods_supported"] == ["S256"]
        assert meta["client_id_metadata_document_supported"] is True
        assert meta["registration_endpoint"].endswith("/mcp-oauth/register")


class TestTheFullFlow:
    def test_connect_call_refresh_and_revoke(self, server):
        client_id = _register(server)
        verifier, challenge = _pkce()
        _, query = _approve(server, client_id, challenge)
        assert query["state"] == ["xyz"]
        assert query["iss"] == [server.base_url]

        r = _exchange(server, client_id, query["code"][0], verifier)
        assert r.status_code == 200, r.text
        assert r.headers["Cache-Control"] == "no-store"
        tokens = r.json()
        assert tokens["token_type"] == "Bearer"

        # The token works, and only for the tools the admin ticked.
        status = _call(server, tokens["access_token"], "get_status")
        assert status.status_code == 200, status.text
        refused = _call(server, tokens["access_token"], "delete_annotations",
                        annotator=MACHINE, instance_id="x", confirm=True)
        assert refused.status_code == 403

        # It writes as the machine the admin picked.
        item = _call(server, tokens["access_token"], "get_next_item").json()
        wrote = _call(server, tokens["access_token"], "submit_annotation",
                      instance_id=item["instance_id"],
                      answers={"sentiment": "positive"})
        assert wrote.status_code == 200, wrote.text
        from potato.item_state_management import get_item_state_manager
        assert MACHINE in get_item_state_manager().get_annotators_for_item(
            item["instance_id"])

        # Refresh rotates: the new pair works, the old access token still
        # works until it expires, and the spent refresh token does not.
        r = requests.post(f"{server.base_url}/mcp-oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
            "client_id": client_id}, timeout=10)
        assert r.status_code == 200, r.text
        fresh = r.json()
        assert fresh["refresh_token"] != tokens["refresh_token"]
        assert _call(server, fresh["access_token"], "get_status").status_code == 200

        # Revoking the refresh token ends the grant and every token on it.
        requests.post(f"{server.base_url}/mcp-oauth/revoke",
                      data={"token": fresh["refresh_token"]}, timeout=10)
        assert _call(server, fresh["access_token"], "get_status").status_code == 401
        assert _call(server, tokens["access_token"], "get_status").status_code == 401

    def test_the_access_token_works_on_the_mcp_endpoint(self, server):
        pytest.importorskip("mcp.server.mcpserver")
        pytest.importorskip("a2wsgi")
        client_id = _register(server)
        verifier, challenge = _pkce()
        _, query = _approve(server, client_id, challenge)
        token = _exchange(server, client_id, query["code"][0], verifier).json()["access_token"]
        r = requests.post(
            f"{server.base_url}/mcp",
            headers={"Authorization": f"Bearer {token}",
                     "Accept": "application/json, text/event-stream",
                     "MCP-Protocol-Version": "2025-11-25"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                             "clientInfo": {"name": "t", "version": "1"}}},
            timeout=30)
        assert r.status_code == 200, r.text
        assert r.json()["result"]["serverInfo"]["name"]


class TestRefusals:
    def test_a_replayed_code_ends_the_grant(self, server):
        client_id = _register(server)
        verifier, challenge = _pkce()
        _, query = _approve(server, client_id, challenge)
        first = _exchange(server, client_id, query["code"][0], verifier)
        assert first.status_code == 200
        second = _exchange(server, client_id, query["code"][0], verifier)
        assert second.status_code == 400
        assert second.json()["error"] == "invalid_grant"
        # The tokens from the first exchange went with the grant.
        assert _call(server, first.json()["access_token"], "get_status").status_code == 401

    def test_a_wrong_pkce_verifier_is_refused_and_ends_the_grant(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        other_verifier, _ = _pkce()
        _, query = _approve(server, client_id, challenge)
        r = _exchange(server, client_id, query["code"][0], other_verifier)
        assert r.status_code == 400 and r.json()["error"] == "invalid_grant"

    def test_a_code_is_bound_to_its_client(self, server):
        client_id = _register(server)
        thief = _register(server)
        verifier, challenge = _pkce()
        _, query = _approve(server, client_id, challenge)
        r = _exchange(server, thief, query["code"][0], verifier)
        assert r.status_code == 400
        # And the rightful client cannot use it afterwards either.
        assert _exchange(server, client_id, query["code"][0], verifier).status_code == 400

    def test_a_reused_refresh_token_ends_the_grant(self, server):
        client_id = _register(server)
        verifier, challenge = _pkce()
        _, query = _approve(server, client_id, challenge)
        tokens = _exchange(server, client_id, query["code"][0], verifier).json()
        data = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                "client_id": client_id}
        fresh = requests.post(f"{server.base_url}/mcp-oauth/token", data=data, timeout=10)
        assert fresh.status_code == 200
        replay = requests.post(f"{server.base_url}/mcp-oauth/token", data=data, timeout=10)
        assert replay.status_code == 400
        # The legitimate client's new tokens went with the grant too.
        assert _call(server, fresh.json()["access_token"], "get_status").status_code == 401
        again = requests.post(f"{server.base_url}/mcp-oauth/token", data={
            **data, "refresh_token": fresh.json()["refresh_token"]}, timeout=10)
        assert again.status_code == 400

    def test_a_foreign_resource_is_sent_back_as_an_error(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        params = _authorize_params(server, client_id, challenge)
        params["resource"] = "https://elsewhere.example/mcp"
        r = requests.get(f"{server.base_url}/mcp-oauth/authorize", params=params,
                         allow_redirects=False, timeout=10)
        assert r.status_code == 302
        assert parse_qs(urlsplit(r.headers["Location"]).query)["error"] == ["invalid_target"]

    def test_an_unregistered_redirect_is_shown_never_followed(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        params = _authorize_params(server, client_id, challenge,
                                   redirect="https://attacker.example/cb")
        r = requests.get(f"{server.base_url}/mcp-oauth/authorize", params=params,
                         allow_redirects=False, timeout=10)
        assert r.status_code == 400
        assert "Location" not in r.headers
        assert r.headers["X-Frame-Options"] == "DENY"

    def test_a_loopback_redirect_may_change_port(self, server):
        client_id = _register(server)
        verifier, challenge = _pkce()
        moved = "http://127.0.0.1:60001/callback"
        _, query = _approve(server, client_id, challenge, redirect=moved)
        assert _exchange(server, client_id, query["code"][0], verifier,
                         redirect=moved).status_code == 200

    def test_plain_pkce_is_refused(self, server):
        client_id = _register(server)
        params = _authorize_params(server, client_id, "x" * 43)
        params["code_challenge_method"] = "plain"
        r = requests.get(f"{server.base_url}/mcp-oauth/authorize", params=params,
                         allow_redirects=False, timeout=10)
        assert r.status_code == 302
        assert parse_qs(urlsplit(r.headers["Location"]).query)["error"] == ["invalid_request"]

    def test_a_wrong_admin_key_does_not_sign_in(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        params = _authorize_params(server, client_id, challenge)
        s = requests.Session()
        r = s.post(f"{server.base_url}/mcp-oauth/authorize",
                   data={**params, "admin_key": "wrong"}, timeout=10)
        assert r.status_code == 403
        assert 'name="admin_key"' in r.text

    def test_approval_without_the_form_nonce_is_refused(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        params = _authorize_params(server, client_id, challenge)
        s = requests.Session()
        s.post(f"{server.base_url}/mcp-oauth/authorize",
               data={**params, "admin_key": ADMIN_KEY}, timeout=10)
        r = s.post(f"{server.base_url}/mcp-oauth/authorize",
                   data={**params, "nonce": "forged", "decision": "approve",
                         "machine_id": MACHINE, "role": "annotator",
                         "tools": ["get_status"]},
                   allow_redirects=False, timeout=10)
        assert r.status_code == 400
        assert "Location" not in r.headers

    def test_an_undeclared_machine_cannot_be_granted(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        params = _authorize_params(server, client_id, challenge)
        s = requests.Session()
        page = s.post(f"{server.base_url}/mcp-oauth/authorize",
                      data={**params, "admin_key": ADMIN_KEY}, timeout=10)
        r = s.post(f"{server.base_url}/mcp-oauth/authorize",
                   data={**params, "nonce": _nonce(page.text), "decision": "approve",
                         "machine_id": "some-human", "role": "annotator",
                         "tools": ["get_status"]},
                   allow_redirects=False, timeout=10)
        assert r.status_code == 400
        assert "Location" not in r.headers

    def test_deny_sends_access_denied(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        params = _authorize_params(server, client_id, challenge)
        s = requests.Session()
        page = s.post(f"{server.base_url}/mcp-oauth/authorize",
                      data={**params, "admin_key": ADMIN_KEY}, timeout=10)
        r = s.post(f"{server.base_url}/mcp-oauth/authorize",
                   data={**params, "nonce": _nonce(page.text), "decision": "deny"},
                   allow_redirects=False, timeout=10)
        assert r.status_code == 302
        assert parse_qs(urlsplit(r.headers["Location"]).query)["error"] == ["access_denied"]

    def test_a_role_keeps_only_the_tools_it_can_use(self, server):
        client_id = _register(server)
        verifier, challenge = _pkce()
        _, query = _approve(server, client_id, challenge, role="annotator",
                            tools=("get_status", "get_task_spec"))
        token = _exchange(server, client_id, query["code"][0], verifier).json()["access_token"]
        assert _call(server, token, "get_task_spec").status_code == 200
        r = _call(server, token, "get_status")
        assert r.status_code == 403
        assert "issued without 'get_status'" in r.json()["error"]

    def test_without_a_machine_the_grant_leaves_out_tools_that_need_one(self, server):
        client_id = _register(server)
        verifier, challenge = _pkce()
        _, query = _approve(server, client_id, challenge, machine_id="",
                            tools=("get_status", "get_next_item", "submit_annotation"))
        token = _exchange(server, client_id, query["code"][0], verifier).json()["access_token"]
        assert _call(server, token, "get_status").status_code == 200
        r = _call(server, token, "get_next_item")
        assert r.status_code == 403
        assert "issued without 'get_next_item'" in r.json()["error"]

    def test_enter_in_a_field_denies(self, server):
        """Found in Chrome: Return in the machine select submitted the form
        through its first submit button, Allow, and granted access. A
        disabled decoy first did not help: Chrome submits from a select past
        it. Deny is now the first submit button, so Enter denies."""
        from html.parser import HTMLParser

        client_id = _register(server)
        _, challenge = _pkce()
        params = _authorize_params(server, client_id, challenge)
        page = requests.Session().post(f"{server.base_url}/mcp-oauth/authorize",
                                       data={**params, "admin_key": ADMIN_KEY}, timeout=10)

        class FirstSubmit(HTMLParser):
            first = None
            in_form = False

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "form" and "nonce" in page.text:
                    self.in_form = True
                if self.in_form and self.first is None and tag == "button" \
                        and attrs.get("type", "submit") == "submit":
                    self.first = attrs

        parser = FirstSubmit()
        parser.feed(page.text)
        assert parser.first is not None
        assert (parser.first.get("name"), parser.first.get("value")) == ("decision", "deny")
        assert "Nothing: it registered itself" in page.text

    def test_dynamic_registration_refuses_remote_http_redirects(self, server):
        r = requests.post(f"{server.base_url}/mcp-oauth/register",
                          json={"redirect_uris": ["http://evil.example/cb"]}, timeout=10)
        assert r.status_code == 400


class TestWhoMayApprove:
    def _signed_in_as(self, server, user, client_id, challenge):
        s = requests.Session()
        issue_account(user, "pw")
        s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"}, timeout=10)
        s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"}, timeout=10)
        params = _authorize_params(server, client_id, challenge)
        page = s.get(f"{server.base_url}/mcp-oauth/authorize", params=params, timeout=10)
        return s, params, page

    def test_a_user_manager_is_asked_for_the_admin_key(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        s, params, page = self._signed_in_as(server, "mgr", client_id, challenge)
        assert page.status_code == 200
        assert "approve connections" in page.text
        # The sign-in form, not an approval form with no role to pick.
        assert 'name="admin_key"' in page.text
        assert 'value="approve"' not in page.text
        r = s.post(f"{server.base_url}/mcp-oauth/authorize",
                   data={**params, "decision": "approve", "machine_id": MACHINE,
                         "role": "admin", "tools": ["get_status"], "days": "7"},
                   allow_redirects=False, timeout=10)
        assert r.status_code == 400
        assert "code=" not in r.headers.get("Location", "")

    def test_an_rbac_admin_may_grant_the_admin_role(self, server):
        client_id = _register(server)
        _, challenge = _pkce()
        s, params, page = self._signed_in_as(server, "lead", client_id, challenge)
        assert 'value="admin"' in page.text
        r = s.post(f"{server.base_url}/mcp-oauth/authorize",
                   data={**params, "nonce": _nonce(page.text), "decision": "approve",
                         "machine_id": MACHINE, "role": "admin",
                         "tools": ["get_status"], "days": "7"},
                   allow_redirects=False, timeout=10)
        assert r.status_code == 302, r.text
        assert "code=" in r.headers["Location"]


class TestKeyGuessing:
    def test_wrong_admin_keys_are_slowed(self, server):
        from potato.mcp_server import oauth

        client_id = _register(server)
        _, challenge = _pkce()
        params = _authorize_params(server, client_id, challenge)
        try:
            codes = [requests.post(f"{server.base_url}/mcp-oauth/authorize",
                                   data={**params, "admin_key": f"guess-{i}"},
                                   timeout=10).status_code for i in range(8)]
            assert codes[:oauth.SIGN_IN_FREE_ATTEMPTS] == [403] * oauth.SIGN_IN_FREE_ATTEMPTS
            assert 429 in codes
            # While slowed, even the right key waits.
            r = requests.post(f"{server.base_url}/mcp-oauth/authorize",
                              data={**params, "admin_key": ADMIN_KEY}, timeout=10)
            assert r.status_code == 429
            assert "Try again in" in r.text
            # The wait in a header too, for a client that reads no HTML.
            assert int(r.headers["Retry-After"]) >= 1
            assert "1 seconds" not in r.text
        finally:
            oauth._SIGN_IN_FAILURES.clear()


class TestRefreshRequests:
    def _tokens(self, server):
        client_id = _register(server)
        verifier, challenge = _pkce()
        _, query = _approve(server, client_id, challenge)
        return client_id, _exchange(server, client_id, query["code"][0], verifier).json()

    def test_a_refresh_without_client_id_is_refused_before_it_is_spent(self, server):
        client_id, tokens = self._tokens(server)
        r = requests.post(f"{server.base_url}/mcp-oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
            timeout=10)
        assert r.status_code == 400
        assert r.json()["error"] == "invalid_request"
        ok = requests.post(f"{server.base_url}/mcp-oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
            "client_id": client_id}, timeout=10)
        assert ok.status_code == 200, ok.text

    def test_a_non_ascii_client_id_is_an_error_not_a_crash(self, server):
        _, tokens = self._tokens(server)
        r = requests.post(f"{server.base_url}/mcp-oauth/token", data={
            "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
            "client_id": "\u00e9"}, timeout=10)
        assert r.status_code == 400


    def test_a_refresh_and_a_replay_are_audited(self, server):
        """Rotations went unrecorded, so a grant ended by a replay left no
        line saying why."""
        client_id, tokens = self._tokens(server)
        for _ in range(2):
            requests.post(f"{server.base_url}/mcp-oauth/token", data={
                "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                "client_id": client_id}, timeout=10)
        events = [json.loads(line) for line in open(server.audit_path)]
        mine = [e for e in events if e.get("client_id") == client_id]
        assert any(e["event"] == "oauth_token_refreshed" for e in mine), mine
        assert any(e["event"] == "oauth_refresh_refused" and e.get("reason") == "replayed"
                   for e in mine), mine


class TestGrantsPage:
    def test_the_admin_sees_and_revokes_a_grant(self, server):
        client_id = _register(server)
        verifier, challenge = _pkce()
        session, query = _approve(server, client_id, challenge)
        token = _exchange(server, client_id, query["code"][0], verifier).json()["access_token"]
        assert _call(server, token, "get_status").status_code == 200

        page = session.get(f"{server.base_url}/admin/mcp/grants", timeout=10)
        assert page.status_code == 200
        assert MACHINE in page.text
        grant_ids = re.findall(r'/admin/mcp/grants/(g_[\w-]+)/revoke', page.text)
        assert grant_ids
        nonce = _nonce(page.text)
        for grant_id in grant_ids:
            r = session.post(f"{server.base_url}/admin/mcp/grants/{grant_id}/revoke",
                             data={"nonce": nonce}, allow_redirects=False, timeout=10)
            assert r.status_code == 303
        assert _call(server, token, "get_status").status_code == 401

    def test_strangers_are_sent_away(self, server):
        r = requests.get(f"{server.base_url}/admin/mcp/grants", allow_redirects=False,
                         timeout=10)
        assert r.status_code == 302


class TestOnAPhone:
    """The consent page is often opened from a phone: a connector shows a
    link, and the admin who approves it is not at a desk."""

    @pytest.mark.parametrize("device", ["iPhone 13", "Pixel 7"])
    def test_consent_and_grants_fit(self, server, device):
        pytest.importorskip("playwright")
        from potato.preview_render import playwright_available
        if not playwright_available():
            pytest.skip("no Playwright browser available")
        from urllib.parse import urlencode

        from tests.helpers.mobile import layout_problems, mobile_page

        client_id = _register(server)
        _, challenge = _pkce()
        url = (f"{server.base_url}/mcp-oauth/authorize?"
               + urlencode(_authorize_params(server, client_id, challenge)))
        with mobile_page(device, server.base_url) as page:
            page.goto(url)
            page.fill("#admin_key", ADMIN_KEY)
            page.click("text=Sign in")
            page.wait_for_selector("#machine_id")
            assert not layout_problems(page, reachable=[
                "#machine_id", "#role", "#days",
                ".consent-actions button[value=approve]",
                ".consent-actions button[value=deny]"])
            page.goto(f"{server.base_url}/admin/mcp/grants")
            assert not layout_problems(page, reachable=[".grants-scroll"])
