"""
Tests for the live MCP control surface.

This is the only part of the agent work that can lose someone's data, so the
tests are mostly about refusals: what happens when the token is missing, wrong,
revoked, under-privileged, or asking for something the admin never granted.

Three properties matter more than the rest, and each has a test that fails loudly
if it regresses:

  * Debug mode does not unlock anything. `validate_admin_api_key()` returns True
    unconditionally under `debug: true` and `RBACManager.check()` passes
    everything but ADJUDICATE, so any accidental reuse of either would hand a
    debug server's full control to anyone who can reach the port.
  * A destructive tool needs two separate opt-ins plus `confirm: true`.
  * Every attempt, allowed or refused, lands in the audit log.
"""

import json

import pytest
from flask import Flask

from potato.mcp_server.live_tools import (
    DESTRUCTIVE_TOOL_NAMES,
    TOOL_NAMES,
    TOOLS,
    describe_tools,
)
from potato.mcp_server.routes import mcp_bp, register_mcp_routes
from potato.mcp_server.server import check_sdk_available, sdk_problem
from potato.server_utils.agent_tokens import (
    issue_token,
    list_tokens,
    revoke_token,
    verify_token,
)
from potato.server_utils.config_module import (
    ConfigValidationError,
    validate_mcp_config,
)


def _base_config(tmp_path, **mcp):
    return {
        "annotation_task_name": "Test",
        "task_dir": str(tmp_path),
        "output_annotation_dir": str(tmp_path / "out"),
        "item_properties": {"id_key": "id", "text_key": "text"},
        "mcp": {"enabled": True, **mcp},
    }


@pytest.fixture
def app(tmp_path):
    """A Flask app with the MCP surface mounted and a token issued."""
    config = _base_config(
        tmp_path,
        tools=["get_status", "search_items", "delete_annotations"],
        destructive=["delete_annotations"],
        audit_log=str(tmp_path / "audit.jsonl"),
    )
    flask_app = Flask(__name__)
    flask_app.config["mcp_task_config"] = config
    flask_app.register_blueprint(mcp_bp)

    token = issue_token("test-agent", role="admin", config=config)
    return flask_app, config, token


def _post(client, tool, token=None, payload=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(
        f"/api/mcp/tools/{tool}", headers=headers, json=payload or {}
    )


class TestToolRegistry:
    def test_registry_is_not_empty(self):
        assert TOOL_NAMES and DESTRUCTIVE_TOOL_NAMES

    def test_every_tool_declares_a_real_permission(self):
        from potato.server_utils.rbac import Permission

        for tool in TOOLS.values():
            assert tool.permission in Permission.ALL, (
                f"{tool.name} declares {tool.permission!r}, which is not an "
                f"RBAC permission"
            )

    def test_destructive_names_are_a_subset(self):
        assert set(DESTRUCTIVE_TOOL_NAMES) <= set(TOOL_NAMES)

    def test_every_tool_has_a_handler(self):
        """A tool nobody can call is a lie in the manifest."""
        from potato.mcp_server.live_handlers import HANDLERS

        flask_app = Flask(__name__)
        flask_app.register_blueprint(mcp_bp)
        routes = {str(rule) for rule in flask_app.url_map.iter_rules()}
        assert "/api/mcp/tools/<tool_name>" in routes
        for name in TOOL_NAMES:
            assert callable(HANDLERS.get(name)), f"{name} has no handler"

    def test_an_unknown_tool_is_a_json_404(self, app):
        flask_app, _, token = app
        r = _post(flask_app.test_client(), "no_such_tool", token)
        assert r.status_code == 404
        assert "error" in r.get_json()

    def test_describe_tools_narrows_to_the_grant(self):
        described = describe_tools(["get_status"])
        assert [t["name"] for t in described] == ["get_status"]


class TestConfigValidation:
    def test_absent_block_is_fine(self):
        validate_mcp_config({})

    def test_disabled_block_is_not_checked(self):
        validate_mcp_config({"mcp": {"enabled": False, "tools": ["nonsense"]}})

    def test_unknown_tool_raises(self):
        """An allowlist typo must fail at boot, not warn.

        Everything else in config_module only warns on an unrecognized key. For
        a security allowlist that would mean an admin believes they granted
        something they did not.
        """
        with pytest.raises(ConfigValidationError) as excinfo:
            validate_mcp_config({"mcp": {"enabled": True, "tools": ["get_statuss"]}})
        assert "get_statuss" in str(excinfo.value)
        assert "get_status" in str(excinfo.value), "should list the valid names"

    def test_destructive_must_also_be_granted(self):
        with pytest.raises(ConfigValidationError) as excinfo:
            validate_mcp_config({"mcp": {
                "enabled": True,
                "tools": ["get_status"],
                "destructive": ["delete_annotations"],
            }})
        assert "must appear in both" in str(excinfo.value)

    def test_destructive_must_name_a_destructive_tool(self):
        with pytest.raises(ConfigValidationError) as excinfo:
            validate_mcp_config({"mcp": {
                "enabled": True,
                "tools": ["get_status"],
                "destructive": ["get_status"],
            }})
        assert "not destructive" in str(excinfo.value)

    def test_debug_plus_mcp_raises(self):
        with pytest.raises(ConfigValidationError) as excinfo:
            validate_mcp_config({
                "debug": True,
                "mcp": {"enabled": True, "tools": ["get_status"]},
            })
        assert "debug" in str(excinfo.value)

    def test_debug_is_allowed_when_stated_explicitly(self):
        validate_mcp_config({
            "debug": True,
            "mcp": {"enabled": True, "tools": ["get_status"], "allow_debug": True},
        })

    def test_wrong_types_raise(self):
        for block in ({"tools": "get_status"}, {"scope": []}, {"auth": "x"}):
            with pytest.raises(ConfigValidationError):
                validate_mcp_config({"mcp": {"enabled": True, **block}})


class TestRegistration:
    def test_disabled_means_no_routes(self, tmp_path):
        flask_app = Flask(__name__)
        config = _base_config(tmp_path)
        config["mcp"]["enabled"] = False
        assert register_mcp_routes(flask_app, config) is False
        assert not [
            r for r in flask_app.url_map.iter_rules() if "/api/mcp" in str(r)
        ]

    def test_debug_refuses_registration(self, tmp_path):
        """Second line of defence, in case validation was bypassed."""
        flask_app = Flask(__name__)
        config = _base_config(tmp_path, tools=["get_status"])
        config["debug"] = True
        assert register_mcp_routes(flask_app, config) is False

    def test_debug_with_allow_debug_registers(self, tmp_path):
        flask_app = Flask(__name__)
        config = _base_config(tmp_path, tools=["get_status"], allow_debug=True)
        config["debug"] = True
        assert register_mcp_routes(flask_app, config) is True

    def test_enabled_registers(self, tmp_path):
        flask_app = Flask(__name__)
        assert register_mcp_routes(
            flask_app, _base_config(tmp_path, tools=["get_status"])
        ) is True


class TestTokens:
    def test_issue_then_verify(self, tmp_path):
        config = _base_config(tmp_path)
        token = issue_token("agent-a", role="admin", config=config)
        record = verify_token(token, config)
        assert record and record.name == "agent-a" and record.role == "admin"

    def test_token_is_not_stored_in_plaintext(self, tmp_path):
        config = _base_config(tmp_path)
        token = issue_token("agent-a", config=config)
        with open(tmp_path / "mcp_tokens.json", encoding="utf-8") as f:
            assert token not in f.read()

    def test_wrong_token_is_refused(self, tmp_path):
        config = _base_config(tmp_path)
        issue_token("agent-a", config=config)
        assert verify_token("not-the-token", config) is None
        assert verify_token("", config) is None
        assert verify_token(None, config) is None

    def test_revocation(self, tmp_path):
        config = _base_config(tmp_path)
        token = issue_token("agent-a", config=config)
        assert revoke_token("agent-a", config) == 1
        assert verify_token(token, config) is None

    def test_invalid_role_is_refused(self, tmp_path):
        with pytest.raises(ValueError):
            issue_token("agent-a", role="superuser", config=_base_config(tmp_path))

    def test_unnamed_token_is_refused(self, tmp_path):
        """A token you cannot name is a token you cannot revoke."""
        with pytest.raises(ValueError):
            issue_token("  ", config=_base_config(tmp_path))

    def test_listing_never_leaks_a_token(self, tmp_path):
        config = _base_config(tmp_path)
        token = issue_token("agent-a", config=config)
        assert all(token not in json.dumps(r) for r in list_tokens(config))

    def test_admin_key_header_is_not_accepted(self, tmp_path):
        """X-API-Key carries the shared superuser key; it must not work here."""
        from potato.server_utils.agent_tokens import extract_bearer

        assert extract_bearer({"X-API-Key": "some-admin-key"}) is None
        assert extract_bearer({"Authorization": "Bearer abc"}) == "abc"
        assert extract_bearer({"X-Agent-Token": "abc"}) == "abc"


class TestTheGate:
    def test_no_token_is_401(self, app):
        flask_app, _, _ = app
        response = _post(flask_app.test_client(), "get_status")
        assert response.status_code == 401

    def test_bad_token_is_401(self, app):
        flask_app, _, _ = app
        response = _post(flask_app.test_client(), "get_status", token="nope")
        assert response.status_code == 401

    def test_revoked_token_is_401(self, app):
        flask_app, config, token = app
        revoke_token("test-agent", config)
        assert _post(flask_app.test_client(), "get_status", token=token).status_code == 401

    def test_ungranted_tool_is_403_and_says_what_is_granted(self, app):
        flask_app, _, token = app
        response = _post(flask_app.test_client(), "get_agreement", token=token)
        assert response.status_code == 403
        body = response.get_json()
        assert "not in mcp.tools" in body["error"]
        assert "get_status" in body["granted_tools"]

    def test_unknown_tool_is_404(self, app):
        flask_app, _, token = app
        response = _post(flask_app.test_client(), "no_such_tool", token=token)
        assert response.status_code in (404, 405)

    def test_destructive_without_confirm_is_refused(self, app):
        flask_app, _, token = app
        response = _post(
            flask_app.test_client(), "delete_annotations", token=token,
            payload={"annotator": "u", "instance_id": "1"},
        )
        assert response.status_code == 400
        assert "confirm" in response.get_json()["error"]

    def test_destructive_not_opted_in_is_refused(self, tmp_path):
        """Granted in mcp.tools but absent from mcp.destructive."""
        config = _base_config(
            tmp_path, tools=["delete_annotations"],
            audit_log=str(tmp_path / "audit.jsonl"),
        )
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("agent", role="admin", config=config)

        response = _post(
            flask_app.test_client(), "delete_annotations", token=token,
            payload={"annotator": "u", "instance_id": "1", "confirm": True},
        )
        assert response.status_code == 403
        assert "mcp.destructive" in response.get_json()["error"]

    def test_role_without_the_permission_is_refused(self, tmp_path):
        config = _base_config(
            tmp_path, tools=["search_items"], audit_log=str(tmp_path / "audit.jsonl")
        )
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("weak", role="annotator", config=config)

        response = _post(flask_app.test_client(), "search_items", token=token)
        assert response.status_code == 403
        assert "does not carry" in response.get_json()["error"]

    def test_scope_restricts_the_target_user(self, tmp_path):
        config = _base_config(
            tmp_path, tools=["delete_annotations"],
            destructive=["delete_annotations"],
            scope={"users": ["alice"]},
            audit_log=str(tmp_path / "audit.jsonl"),
        )
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("agent", role="admin", config=config)

        response = _post(
            flask_app.test_client(), "delete_annotations", token=token,
            payload={"annotator": "bob", "instance_id": "1", "confirm": True},
        )
        assert response.status_code == 403
        assert "scope" in response.get_json()["error"]


    def test_the_manifest_names_the_scope_by_stand_ins(self, tmp_path):
        config = _base_config(tmp_path, tools=["get_status"],
                              scope={"users": ["alice@example.com"]})
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("agent", role="admin", config=config)
        body = flask_app.test_client().get(
            "/api/mcp/manifest", headers={"Authorization": f"Bearer {token}"}).get_json()
        assert "alice" not in json.dumps(body)
        assert body["scope"]["users"][0].startswith("annotator_")

    def test_a_scope_given_as_one_string_is_not_a_substring_match(self, tmp_path):
        config = _base_config(
            tmp_path, tools=["delete_annotations"],
            destructive=["delete_annotations"], expose_usernames=True,
            scope={"users": "alice_smith"},
            audit_log=str(tmp_path / "audit.jsonl"),
        )
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("agent", role="admin", config=config)
        response = _post(
            flask_app.test_client(), "delete_annotations", token=token,
            payload={"annotator": "alice", "instance_id": "1", "confirm": True})
        assert response.status_code == 403


class TestDebugDoesNotUnlockAnything:
    """The property this whole design turns on.

    `validate_admin_api_key()` returns True under debug for local requests and
    `RBACManager.check()` passes everything but ADJUDICATE. If the MCP gate ever
    consults either, a debug server becomes remote control with no lock.
    """

    def test_debug_server_still_refuses_a_missing_token(self, tmp_path):
        config = _base_config(
            tmp_path, tools=["get_status"], allow_debug=True,
            audit_log=str(tmp_path / "audit.jsonl"),
        )
        config["debug"] = True
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        assert register_mcp_routes(flask_app, config) is True

        assert _post(flask_app.test_client(), "get_status").status_code == 401

    def test_debug_server_still_refuses_a_bad_token(self, tmp_path):
        config = _base_config(
            tmp_path, tools=["get_status"], allow_debug=True,
            audit_log=str(tmp_path / "audit.jsonl"),
        )
        config["debug"] = True
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        register_mcp_routes(flask_app, config)

        response = _post(flask_app.test_client(), "get_status", token="bogus")
        assert response.status_code == 401

    def test_verify_token_never_reads_debug(self, tmp_path):
        config = _base_config(tmp_path)
        config["debug"] = True
        assert verify_token("anything-at-all", config) is None


class TestAuditLog:
    def _entries(self, path):
        with open(path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_refusals_are_recorded(self, app, tmp_path):
        flask_app, config, _ = app
        _post(flask_app.test_client(), "get_status")

        entries = self._entries(config["mcp"]["audit_log"])
        assert any(e["event"] == "auth_failed" for e in entries), (
            "a refused call left no trace"
        )

    def test_ungranted_calls_name_the_agent(self, app, tmp_path):
        flask_app, config, token = app
        _post(flask_app.test_client(), "get_agreement", token=token)

        entries = self._entries(config["mcp"]["audit_log"])
        denied = [e for e in entries if e["event"] == "not_granted"]
        assert denied and denied[-1]["agent"] == "test-agent"

    def test_entries_are_one_json_object_per_line(self, app):
        flask_app, config, token = app
        _post(flask_app.test_client(), "get_status", token=token)

        with open(config["mcp"]["audit_log"], encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    assert isinstance(json.loads(line), dict)


class TestManifest:
    def test_requires_a_token(self, app):
        flask_app, _, _ = app
        assert flask_app.test_client().get("/api/mcp/manifest").status_code == 401

    def test_reports_only_the_granted_tools(self, app):
        flask_app, _, token = app
        response = flask_app.test_client().get(
            "/api/mcp/manifest", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200
        body = response.get_json()
        assert {t["name"] for t in body["tools"]} == {
            "get_status", "search_items", "delete_annotations"
        }
        assert body["destructive_enabled"] == ["delete_annotations"]
        assert body["agent"] == "test-agent"

    def test_a_destructive_tool_not_opted_in_is_not_offered(self, tmp_path):
        """Every call to it is refused, so listing it offered a tool the
        credential could not call. tools/list on /mcp reads the same filter."""
        config = _base_config(tmp_path, tools=["get_status", "delete_annotations"],
                              audit_log=str(tmp_path / "audit.jsonl"))
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("agent", role="admin", config=config)
        response = flask_app.test_client().get(
            "/api/mcp/manifest", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        assert {t["name"] for t in response.get_json()["tools"]} == {"get_status"}


class TestGetConfigRedaction:
    def test_secrets_are_not_returned(self, tmp_path):
        config = _base_config(
            tmp_path, tools=["get_config"], audit_log=str(tmp_path / "audit.jsonl")
        )
        config["secret_key"] = "super-secret"
        config["admin_api_key"] = "admin-secret"
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("agent", role="admin", config=config)

        response = _post(flask_app.test_client(), "get_config", token=token)
        assert response.status_code == 200
        body = json.dumps(response.get_json())
        assert "super-secret" not in body
        assert "admin-secret" not in body

    def test_nested_and_env_expanded_secrets_are_not_returned(
            self, tmp_path, monkeypatch):
        """The secrets that matter sit below the top level, and a ${VAR} in
        the YAML is already its value by the time the tool reads the dict."""
        monkeypatch.setenv("MY_LLM_API_KEY", "sk-env-expanded-0001")
        config = _base_config(
            tmp_path, tools=["get_config"], audit_log=str(tmp_path / "audit.jsonl")
        )
        config.update({
            "ai_support": {"enabled": True, "endpoint_type": "openai",
                           "ai_config": {"model": "gpt-x",
                                         "api_key": "sk-nested-0002",
                                         "max_tokens": 400}},
            "database": {"type": "mysql", "username": "potato",
                         "password": "db-pass-0003"},
            "authentication": {
                "database_url": "postgresql://potato:url-pass-0004@db:5432/p",
                "providers": {"google": {"client_id": "visible-client-id",
                                         "client_secret": "oidc-secret-0005"}}},
            "crowdsourcing": {"prolific": {"token": "prolific-0006"}},
            "webhooks": [{"url": "https://hooks.example/x",
                          "headers": {"X-Api-Key": "hook-0007"}}],
            # An ordinary key name holding an expanded ${MY_LLM_API_KEY}.
            "labeling_engine": {"sources": [{"id": "s1",
                                             "options": {"auth": "sk-env-expanded-0001"}}]},
            "require_password": True,
        })
        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("agent", role="admin", config=config)

        response = _post(flask_app.test_client(), "get_config", token=token)
        assert response.status_code == 200
        returned = response.get_json()["config"]
        body = json.dumps(returned)
        for secret in ("sk-nested-0002", "db-pass-0003", "url-pass-0004",
                       "oidc-secret-0005", "prolific-0006", "hook-0007",
                       "sk-env-expanded-0001"):
            assert secret not in body, secret
        # What is not a secret is still there to read.
        assert returned["ai_support"]["ai_config"]["model"] == "gpt-x"
        assert returned["ai_support"]["ai_config"]["max_tokens"] == 400
        assert returned["database"]["username"] == "potato"
        assert returned["authentication"]["database_url"] == \
            "postgresql://potato:[redacted]@db:5432/p"
        assert returned["authentication"]["providers"]["google"]["client_id"] == \
            "visible-client-id"
        assert returned["require_password"] is True
        assert "mcp" not in returned
        # The live config is untouched.
        assert config["database"]["password"] == "db-pass-0003"


class TestRemoteBridge:
    """`potato mcp connect` fronts a remote instance's surface over stdio.

    The bridge holds no policy: the tool list comes from the remote manifest and
    every refusal is the remote server's. These tests pin that, because a bridge
    that guessed at permissions locally would either hide tools an agent has or
    advertise ones it does not.
    """

    def _client(self, monkeypatch, responses):
        """A PotatoClient whose HTTP layer returns canned responses."""
        import io as _io
        import urllib.request

        from potato.mcp_server.connect import PotatoClient

        def fake_urlopen(request, timeout=None):
            path = request.full_url.split("://", 1)[1].split("/", 1)[1]
            body = json.dumps(responses["/" + path]).encode()

            class Response:
                def read(self_inner):
                    return body

                def __enter__(self_inner):
                    return self_inner

                def __exit__(self_inner, *a):
                    return False

            return Response()

        monkeypatch.setattr("potato.mcp_server.connect._OPENER.open", fake_urlopen)
        return PotatoClient("https://example.test", "tok")

    def test_manifest_and_call_send_the_bearer_token(self, monkeypatch):
        import urllib.request

        from potato.mcp_server.connect import PotatoClient

        seen = {}

        def fake_urlopen(request, timeout=None):
            seen["auth"] = request.headers.get("Authorization")
            seen["method"] = request.method

            class Response:
                def read(self_inner):
                    return b"{}"

                def __enter__(self_inner):
                    return self_inner

                def __exit__(self_inner, *a):
                    return False

            return Response()

        monkeypatch.setattr("potato.mcp_server.connect._OPENER.open", fake_urlopen)
        PotatoClient("https://example.test", "sekrit").call("get_status", {})
        assert seen["auth"] == "Bearer sekrit"
        assert seen["method"] == "POST"

    def test_refusal_body_is_passed_through(self, monkeypatch):
        """A 403 body says which check failed; a status code alone does not."""
        import urllib.error
        import urllib.request

        from potato.mcp_server.connect import PotatoClient

        body = json.dumps({"error": "'x' is not in mcp.tools"}).encode()

        def fake_urlopen(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, 403, "Forbidden", {}, __import__("io").BytesIO(body)
            )

        monkeypatch.setattr("potato.mcp_server.connect._OPENER.open", fake_urlopen)
        result = PotatoClient("https://example.test", "tok").call("x", {})
        assert "not in mcp.tools" in result["error"]

    def test_unreachable_host_raises_remote_error(self, monkeypatch):
        import urllib.error
        import urllib.request

        from potato.mcp_server.connect import PotatoClient, RemoteError

        def fake_urlopen(request, timeout=None):
            raise urllib.error.URLError("connection refused")

        monkeypatch.setattr("potato.mcp_server.connect._OPENER.open", fake_urlopen)
        with pytest.raises(RemoteError):
            PotatoClient("https://example.test", "tok").manifest()

    def test_summary_names_every_granted_tool(self):
        from potato.mcp_server.connect import summarize

        text = summarize({
            "task": "T", "agent": "a", "role": "admin",
            "tools": [
                {"name": "get_status", "summary": "s", "destructive": False},
                {"name": "delete_annotations", "summary": "d", "destructive": True},
            ],
            "destructive_enabled": ["delete_annotations"],
            "scope": {"users": ["alice"]},
        })
        assert "potato__get_status" in text
        assert "[destructive]" in text
        assert "Limited to 1 annotator" in text and "alice" not in text


def _bridged(destructive_enabled=None):
    import asyncio

    from mcp.server.mcpserver import MCPServer

    from potato.mcp_server.connect import PotatoClient, _register_forwarder

    server = MCPServer("t")
    for entry in describe_tools():
        _register_forwarder(server, PotatoClient("https://x", "tok"), entry,
                            destructive_enabled)
    return {t.name: t for t in asyncio.run(server.list_tools())}


@pytest.mark.skipif(not check_sdk_available(), reason=sdk_problem() or "")
class TestBridgedToolListing:
    def test_argument_descriptions_reach_the_schema(self):
        """They were declared on the server and dropped by the bridge, so an
        agent never saw the shape `answers` takes."""
        props = _bridged()["potato__submit_annotation"].input_schema["properties"]
        assert "{scheme: answer}" in props["answers"]["description"]
        assert "username" not in props

    def test_the_description_does_not_repeat_the_arguments(self):
        assert "Arguments:" not in _bridged()["potato__search_items"].description

    def test_read_and_destructive_hints(self):
        tools = _bridged()
        assert tools["potato__get_status"].annotations.read_only_hint
        # Needs EXPORT_DATA, but only reads: build_certificate(save=False).
        assert tools["potato__engine_certificate"].annotations.read_only_hint
        assert not tools["potato__add_items"].annotations.read_only_hint
        assert tools["potato__delete_annotations"].annotations.destructive_hint
        assert not tools["potato__add_items"].annotations.destructive_hint

    def test_a_destructive_tool_the_task_did_not_enable_says_it_is_refused(self):
        off = _bridged(destructive_enabled=[])["potato__delete_annotations"]
        on = _bridged(destructive_enabled=["delete_annotations"])["potato__delete_annotations"]
        assert "refused" in off.description
        assert "refused" not in on.description
        assert "confirm" in on.description


@pytest.mark.skipif(not check_sdk_available(), reason=sdk_problem() or "")
def test_a_refused_tool_call_is_an_error_result_over_the_bridge(monkeypatch):
    """Found by potato-skill (C8): the stdio bridge returned a permission
    refusal with isError false."""
    import asyncio
    import io
    import urllib.error
    import urllib.request

    from mcp.client import Client
    from mcp.server.mcpserver import MCPServer

    from potato.mcp_server.connect import PotatoClient, _register_forwarder

    body = json.dumps({"error": "'x' is not in mcp.tools"}).encode()

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, io.BytesIO(body))

    monkeypatch.setattr("potato.mcp_server.connect._OPENER.open", fake_urlopen)
    server = MCPServer("t")
    _register_forwarder(server, PotatoClient("https://example.test", "tok"),
                        {"name": "x", "summary": "s", "parameters": []})

    async def call():
        async with Client(server) as c:
            return await c.call_tool("potato__x", {})
    result = asyncio.run(call())
    assert result.is_error and "not in mcp.tools" in result.content[0].text


def test_get_item_on_an_unknown_id_is_a_404(tmp_path):
    """Found by potato-skill: the real item store raises KeyError from
    get_item, so the 404 branch never ran and an agent got an HTML 500."""
    from potato.item_state_management import (
        clear_item_state_manager, init_item_state_manager)
    config = _base_config(tmp_path, tools=["get_item"])
    config["annotation_schemes"] = []
    flask_app = Flask(__name__)
    flask_app.config["mcp_task_config"] = config
    flask_app.register_blueprint(mcp_bp)
    token = issue_token("test-agent", role="admin", config=config)
    clear_item_state_manager()
    try:
        init_item_state_manager(config)
        r = _post(flask_app.test_client(), "get_item", token, {"instance_id": "nope"})
        assert r.status_code == 404
        assert "No such item: nope" in r.get_json()["error"]
    finally:
        clear_item_state_manager()


class TestDeleteReachesTheItemSide:
    """Found by potato-skill: delete_annotations cleared the user's answers but
    left them in the item's annotator set, so the item still counted them
    toward its cap, and get_item and search_items still listed them."""

    @pytest.fixture
    def surface(self, tmp_path):
        from potato.item_state_management import (
            clear_item_state_manager, init_item_state_manager)
        from potato.phase import UserPhase
        from potato.user_state_management import (
            clear_user_state_manager, init_user_state_manager)

        config = _base_config(
            tmp_path, tools=["submit_annotation", "delete_annotations", "get_item"],
            destructive=["delete_annotations"],
            audit_log=str(tmp_path / "audit.jsonl"))
        config["num_annotators_per_item"] = 2
        config["annotation_schemes"] = [
            {"name": "decision", "annotation_type": "radio",
             "description": "d", "labels": ["Accept", "Reject"]}]

        clear_item_state_manager()
        clear_user_state_manager()
        ism = init_item_state_manager(config)
        ism.add_item("P01", {"id": "P01", "text": "first"})
        usm = init_user_state_manager(config)
        for name in ("r1", "r2"):
            usm.add_user(name)
            state = usm.get_user_state(name)
            state.current_phase_and_page = (UserPhase.ANNOTATION, None)
            ism.assign_instances_to_user(state)

        flask_app = Flask(__name__)
        flask_app.config["mcp_task_config"] = config
        flask_app.register_blueprint(mcp_bp)
        token = issue_token("test-agent", role="admin", config=config)
        client = flask_app.test_client()
        # People's answers, written the way /updateinstance writes them.
        from potato.annotation_commit import finish_annotation_write
        from potato.item_state_management import Label
        for name in ("r1", "r2"):
            state = usm.get_user_state(name)
            state.set_annotation("P01", {Label("decision", "Accept"): "Accept"}, [], {})
            finish_annotation_write(state, "P01", name)
        from potato.mcp_server.pseudonyms import for_study
        names = for_study(config)
        yield client, token, ism, usm, names
        clear_item_state_manager()
        clear_user_state_manager()

    def _delete(self, client, token, annotator):
        response = _post(client, "delete_annotations", token, {
            "annotator": annotator, "instance_id": "P01", "confirm": True})
        assert response.status_code == 200, response.get_json()

    def test_the_annotator_leaves_the_item(self, surface):
        client, token, ism, usm, names = surface
        self._delete(client, token, names.display("r1"))
        assert ism.get_annotators_for_item("P01") == {"r2"}
        assert not usm.get_user_state("r1").has_annotated("P01")
        item = _post(client, "get_item", token, {"instance_id": "P01"}).get_json()
        assert item["annotators"] == [names.display("r2")]

    def test_a_real_name_is_refused_while_names_are_hidden(self, surface):
        client, token, ism, _usm, _names = surface
        response = _post(client, "delete_annotations", token, {
            "annotator": "r1", "instance_id": "P01", "confirm": True})
        assert response.status_code == 404
        assert ism.get_annotators_for_item("P01") == {"r1", "r2"}

    def test_the_item_is_no_longer_complete(self, surface):
        """r1 still holds the assignment, so the item stays spoken for
        (saturated); it is no longer finished."""
        client, token, ism, _usm, names = surface
        assert ism._item_is_complete("P01")
        self._delete(client, token, names.display("r1"))
        assert not ism._item_is_complete("P01")

    def test_an_unknown_item_is_a_404(self, surface):
        client, token, ism, _usm, names = surface
        response = _post(client, "delete_annotations", token, {
            "annotator": names.display("r1"), "instance_id": "no_such_item",
            "confirm": True})
        assert response.status_code == 404
        assert "No such item" in response.get_json()["error"]
        assert ism.get_annotators_for_item("P01") == {"r1", "r2"}


@pytest.mark.skipif(not check_sdk_available(), reason=sdk_problem() or "")
def test_the_bridge_sends_only_what_the_caller_set():
    """The SDK fills omitted optionals with their declared defaults; the audit
    log listed `dry_run` on every submit until the forwarder dropped them."""
    import asyncio

    from mcp.client import Client
    from mcp.server.mcpserver import MCPServer

    from potato.mcp_server.live_server import register_live_tool

    sent = []
    server = MCPServer("t")
    entry = next(t for t in describe_tools() if t["name"] == "submit_annotation")
    register_live_tool(server, entry, lambda name, payload, ctx=None: sent.append(payload) or "{}")

    async def go():
        async with Client(server) as c:
            await c.call_tool("potato__submit_annotation",
                              {"instance_id": "1", "answers": {"q": "a"}})
            await c.call_tool("potato__submit_annotation",
                              {"instance_id": "1", "answers": {"q": "a"}, "dry_run": True})
    asyncio.run(go())
    assert sent[0] == {"instance_id": "1", "answers": {"q": "a"}}
    assert sent[1]["dry_run"] is True


class TestConnectSendsTheTokenOnlyToTheStudy:
    def test_a_redirect_is_not_followed(self):
        """A stub at one address redirects to another; the second must never
        see the token."""
        import http.server
        import threading

        from potato.mcp_server.connect import PotatoClient, RemoteError

        seen = []

        class Catch(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        catcher = http.server.HTTPServer(("127.0.0.1", 0), Catch)

        class Bounce(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{catcher.server_port}/x")
                self.end_headers()

            do_POST = do_GET

            def log_message(self, *a):
                pass

        bouncer = http.server.HTTPServer(("127.0.0.1", 0), Bounce)
        for srv in (catcher, bouncer):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            client = PotatoClient(f"http://127.0.0.1:{bouncer.server_port}", "SECRET")
            with pytest.raises(RemoteError, match="redirected"):
                client.manifest()
            with pytest.raises(RemoteError, match="redirected"):
                client.call("get_status", {})
        finally:
            catcher.shutdown()
            bouncer.shutdown()
        assert seen == []

    @pytest.mark.parametrize("url", ["http://study.example.org", "ftp://x", "study.example",
                                     "http://evil.localhost"])
    def test_a_token_is_not_sent_in_the_clear(self, url):
        from potato.mcp_server.connect import PotatoClient, RemoteError

        with pytest.raises(RemoteError, match="https"):
            PotatoClient(url, "tok")

    @pytest.mark.parametrize("url", ["http://localhost:8000", "http://127.0.0.1:8000",
                                     "http://[::1]:8000", "https://study.example.org"])
    def test_https_or_this_machine_is_accepted(self, url):
        from potato.mcp_server.connect import PotatoClient

        PotatoClient(url, "tok")


@pytest.mark.skipif(sdk_problem() is not None, reason="needs the mcp SDK")
def test_a_refused_bridge_says_why_instead_of_closing(tmp_path):
    """Under an MCP client, a bridge that exited on a revoked token showed
    only "Connection closed". It now serves the local tools and a status tool
    carrying the study's reason."""
    import asyncio

    from mcp.client import Client

    from potato.mcp_server.connect import build_unconnected_server

    problem = "https://study.example refused the token: revoked"
    server = build_unconnected_server("https://study.example", problem,
                                      root=str(tmp_path))

    async def drive():
        async with Client(server) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            result = await c.call_tool("potato__connection_status", {})
            return names, result
    names, result = asyncio.run(drive())
    assert "potato__connection_status" in names
    assert "potato__validate_config" in names
    status = json.loads(result.content[0].text)
    assert status == {"connected": False, "url": "https://study.example",
                      "problem": problem}
