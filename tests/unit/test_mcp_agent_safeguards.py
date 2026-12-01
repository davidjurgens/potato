"""
The pieces that keep an agent on the live MCP surface inside its grant:
pseudonyms for people, rate limits, token binding, scope and expiry.
"""

import os
import stat
import time
from datetime import timedelta

import pytest

from potato.mcp_server import pseudonyms, rate_limit
from potato.mcp_server.principal import Principal, from_token_record, resolve_principal
from potato.server_utils.agent_tokens import (
    issue_token, load_tokens, parse_duration, token_file_path, verify_token)
from tests.helpers.test_utils import create_test_directory

MACHINE = "gpt-x"


@pytest.fixture
def config():
    return {
        "task_dir": create_test_directory(f"mcp_safeguards_{time.time_ns()}"),
        "machine_annotators": {"enabled": True,
                               "annotators": [{"id": MACHINE, "kind": "llm"}]},
        "mcp": {"enabled": True, "tools": ["get_status", "get_next_item"]},
    }


class TestPseudonyms:
    def test_stable_across_instances_and_reversible_only_with_the_key(self, config):
        a = pseudonyms.Pseudonymizer(config, ["alice@uni.edu", "bob"])
        b = pseudonyms.Pseudonymizer(config, ["bob", "alice@uni.edu"])
        alias = a.display("alice@uni.edu")
        assert alias.startswith("annotator_") and "alice" not in alias
        assert b.display("alice@uni.edu") == alias
        assert b.resolve(alias) == "alice@uni.edu"

        other = dict(config, task_dir=create_test_directory(f"mcp_ps_{time.time_ns()}"))
        assert pseudonyms.Pseudonymizer(other, ["alice@uni.edu"]).display(
            "alice@uni.edu") != alias

    def test_the_key_is_private_to_the_owner(self, config):
        pseudonyms.state_key(config)
        mode = os.stat(os.path.join(config["task_dir"], pseudonyms.KEY_FILE)).st_mode
        assert stat.S_IMODE(mode) == 0o600

    def test_a_real_name_is_not_accepted_back(self, config):
        ps = pseudonyms.Pseudonymizer(config, ["alice"])
        assert ps.resolve("alice") is None
        assert ps.resolve("annotator_00000000") is None

    def test_machines_keep_their_id(self, config):
        ps = pseudonyms.Pseudonymizer(config, [MACHINE, "alice"])
        assert ps.display(MACHINE) == MACHINE
        assert ps.resolve(MACHINE) == MACHINE

    def test_expose_usernames_turns_it_off(self, config):
        config["mcp"]["expose_usernames"] = True
        ps = pseudonyms.Pseudonymizer(config, ["alice"])
        assert ps.display("alice") == "alice" and ps.resolve("alice") == "alice"
        assert not os.path.exists(os.path.join(config["task_dir"], pseudonyms.KEY_FILE))

    def test_scrub_reaches_nested_keys_and_values(self, config):
        from potato.mcp_server.live_handlers import _scrub
        ps = pseudonyms.Pseudonymizer(config, ["alice", MACHINE])
        out = _scrub({"by": {"alice": 1, MACHINE: 2}, "who": ["alice"],
                      "note": "alice wrote this"}, ps)
        alias = ps.display("alice")
        assert out["by"] == {alias: 1, MACHINE: 2}
        assert out["who"] == [alias]
        # Free text is not rewritten: exact matches only.
        assert out["note"] == "alice wrote this"


class TestRateLimit:
    @pytest.fixture(autouse=True)
    def clean(self):
        rate_limit.reset()
        yield
        rate_limit.reset()

    def test_calls_run_out_and_refill(self):
        settings = {"rate_limit": {"calls_per_minute": 3}}
        for _ in range(3):
            assert rate_limit.check("a", settings, write=False, now=100.0) is None
        which, wait = rate_limit.check("a", settings, write=False, now=100.0)
        assert which == "calls_per_minute" and 0 < wait <= 20
        assert rate_limit.check("a", settings, write=False, now=100.0 + wait) is None

    def test_writes_have_their_own_bucket(self):
        settings = {"rate_limit": {"calls_per_minute": 100, "writes_per_minute": 1}}
        assert rate_limit.check("a", settings, write=True, now=0.0) is None
        assert rate_limit.check("a", settings, write=True, now=0.0)[0] == "writes_per_minute"
        assert rate_limit.check("a", settings, write=False, now=0.0) is None

    def test_each_credential_counts_alone(self):
        settings = {"rate_limit": {"calls_per_minute": 1}}
        assert rate_limit.check("a", settings, write=False, now=0.0) is None
        assert rate_limit.check("b", settings, write=False, now=0.0) is None

    def test_the_gate_answers_429_with_retry_after(self, config, tmp_path):
        from flask import Flask

        from potato.mcp_server.routes import mcp_bp
        config["mcp"]["rate_limit"] = {"calls_per_minute": 1}
        app = Flask(__name__)
        app.config["mcp_task_config"] = config
        app.register_blueprint(mcp_bp)
        token = issue_token("busy", role="admin", config=config)
        client = app.test_client()
        headers = {"Authorization": f"Bearer {token}"}
        client.post("/api/mcp/tools/get_status", json={}, headers=headers)
        r = client.post("/api/mcp/tools/get_status", json={}, headers=headers)
        assert r.status_code == 429
        assert float(r.headers["Retry-After"]) > 0


class TestTokens:
    def test_durations(self):
        assert parse_duration("30d") == timedelta(days=30)
        assert parse_duration("12h") == timedelta(hours=12)
        assert parse_duration("90m") == timedelta(minutes=90)
        assert parse_duration("2w") == timedelta(weeks=2)
        assert parse_duration("3") == timedelta(days=3)
        for bad in ("", "soon", "-1d", "0h"):
            with pytest.raises(ValueError):
                parse_duration(bad)

    def test_an_expired_token_is_no_token(self, config, monkeypatch):
        token = issue_token("t", config=config, expires_in="1h")
        assert verify_token(token, config) is not None
        from potato.server_utils import agent_tokens
        real = agent_tokens.TokenRecord.is_expired
        monkeypatch.setattr(agent_tokens.TokenRecord, "is_expired",
                            lambda self, now=None: real(
                                self, now=__import__("datetime").datetime.now(
                                    __import__("datetime").timezone.utc)
                                + timedelta(hours=2)))
        assert verify_token(token, config) is None
        assert resolve_principal(token, config) is None

    def test_binding_to_an_undeclared_machine_is_refused(self, config):
        with pytest.raises(ValueError, match="not declared"):
            issue_token("t", config=config, machine_id="alice")

    def test_tool_lists_are_checked(self, config):
        with pytest.raises(ValueError, match="names no tools"):
            issue_token("t", config=config, tools=[])
        with pytest.raises(ValueError, match="search_items"):
            issue_token("t", config=config, tools=["list_items"])
        token = issue_token("t", config=config, tools=["get_status"])
        principal = resolve_principal(token, config)
        assert principal.may_use("get_status") and not principal.may_use("get_next_item")

    def test_a_stored_empty_list_grants_nothing(self):
        from potato.server_utils.agent_tokens import TokenRecord
        record = TokenRecord(name="t", role="admin", created="2026-01-01T00:00:00",
                             tools=[])
        assert not from_token_record(record).may_use("get_status")

    def test_tokens_file_moves_the_store(self, config):
        config["mcp"]["auth"] = {"tokens_file": "agents.json"}
        issue_token("t", config=config)
        assert token_file_path(config) == os.path.join(config["task_dir"], "agents.json")
        assert os.path.exists(os.path.join(config["task_dir"], "agents.json"))
        assert len(load_tokens(config)) == 1

    def test_old_records_still_load(self, config):
        import json
        path = token_file_path(config)
        with open(path, "w") as f:
            # A 2.14 record: none of the binding fields.
            json.dump({"0" * 64: {"name": "old", "role": "admin",
                                  "created": "2025-01-01T00:00:00",
                                  "note": "", "revoked": False}}, f)
        record = load_tokens(config)["0" * 64]
        assert record.machine_id == "" and record.tools is None and not record.is_expired()


class TestTheGateForMachines:
    def test_a_write_needs_a_declared_machine_even_with_admin_role(self, config):
        from potato.mcp_server.live_handlers import Refusal, authorize
        from flask import Flask
        app = Flask(__name__)
        app.config["mcp_task_config"] = config
        config["mcp"]["tools"].append("submit_annotation")
        with app.test_request_context():
            nobody = Principal(name="t", role="admin")
            with pytest.raises(Refusal) as excinfo:
                authorize(nobody, "submit_annotation", {})
            assert excinfo.value.status == 403
            # A machine id the study no longer declares is refused too.
            gone = Principal(name="t", role="admin", machine_id="retired-bot")
            with pytest.raises(Refusal):
                authorize(gone, "submit_annotation", {})
            ok = Principal(name="t", role="admin", machine_id=MACHINE)
            assert authorize(ok, "submit_annotation", {}).name == "submit_annotation"

    def test_a_role_override_in_rbac_roles_is_not_a_backdoor(self, config):
        """A token's role is read from the built-in table, so a study that
        widens a role name in rbac.roles does not widen agent tokens."""
        from flask import Flask

        from potato.mcp_server.live_handlers import Refusal, authorize
        config["rbac"] = {"enabled": True, "roles": {"annotator": {
            "permissions": ["view_admin_dashboard"]}}}
        app = Flask(__name__)
        app.config["mcp_task_config"] = config
        with app.test_request_context():
            with pytest.raises(Refusal) as excinfo:
                authorize(Principal(name="t", role="annotator"), "get_status", {})
            assert excinfo.value.status == 403


class TestBehindAProxy:
    def test_the_bridge_goes_inside_proxy_fix(self):
        from flask import Flask
        from werkzeug.middleware.proxy_fix import ProxyFix

        from potato.mcp_server.wsgi_bridge import McpWsgiBridge, install

        app = Flask(__name__)
        app.wsgi_app = ProxyFix(app.wsgi_app)
        install(app, {"mcp": {"enabled": True}})
        assert isinstance(app.wsgi_app, ProxyFix)
        assert isinstance(app.wsgi_app.app, McpWsgiBridge)
        # Installing again updates the one bridge rather than stacking two.
        install(app, {"mcp": {"enabled": True, "tools": []}})
        assert isinstance(app.wsgi_app.app, McpWsgiBridge)
        assert not isinstance(app.wsgi_app.app.wsgi_app, McpWsgiBridge)
        assert app.wsgi_app.app.config["mcp"]["tools"] == []

    def test_without_a_proxy_it_wraps_the_app(self):
        from flask import Flask

        from potato.mcp_server.wsgi_bridge import McpWsgiBridge, install

        app = Flask(__name__)
        install(app, {"mcp": {"enabled": True}})
        assert isinstance(app.wsgi_app, McpWsgiBridge)


def test_sealed_request_state_belongs_to_one_credential():
    from types import SimpleNamespace

    from potato.mcp_server.live_server import _bind_principal

    def ctx(headers):
        return SimpleNamespace(request=SimpleNamespace(headers=headers))

    a = _bind_principal(ctx({"Authorization": "Bearer one"}))
    assert a == _bind_principal(ctx({"Authorization": "Bearer one"}))
    assert a != _bind_principal(ctx({"Authorization": "Bearer two"}))
    assert "one" not in a
    assert _bind_principal(ctx({})) is None
