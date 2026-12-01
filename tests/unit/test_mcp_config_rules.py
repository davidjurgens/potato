"""The `mcp:` keys added in 2.15: refusals at boot, with the fix in the message."""

import logging

import pytest

from potato.server_utils.config_module import (
    ConfigValidationError, validate_unknown_keys, validate_mcp_config)

MACHINES = {"enabled": True, "annotators": [{"id": "bot", "kind": "llm"}]}


def _check(mcp, **top):
    validate_mcp_config({"mcp": {"enabled": True, **mcp}, **top})


class TestToolNames:
    def test_a_renamed_tool_names_its_new_name(self):
        with pytest.raises(ConfigValidationError, match=r"list_items \(now search_items\)"):
            _check({"tools": ["list_items"]})

    def test_a_prefixed_name_explains_the_bare_form(self):
        with pytest.raises(ConfigValidationError, match="bare method names"):
            _check({"tools": ["potato__get_status"]})

    def test_writing_tools_need_a_declared_machine(self):
        with pytest.raises(ConfigValidationError, match="machine_annotators"):
            _check({"tools": ["get_status", "submit_annotation"]})
        with pytest.raises(ConfigValidationError):
            _check({"tools": ["get_next_item"]},
                   machine_annotators={"enabled": False, "annotators": [{"id": "b"}]})
        _check({"tools": ["submit_annotation"]}, machine_annotators=MACHINES)

    def test_reading_tools_need_no_machine(self):
        _check({"tools": ["get_status", "search_items", "get_task_spec"]})


class TestTransportKeys:
    @pytest.mark.parametrize("mcp, message", [
        ({"http": "yes"}, "mcp.http' must be a mapping"),
        ({"http": {"enabled": "true"}}, "mcp.http.enabled"),
        ({"http": {"public_url": "study.example.org"}}, "public_url"),
        ({"http": {"allowed_hosts": "a.example"}}, "allowed_hosts"),
        ({"oauth": {"max_role": "owner"}}, "max_role"),
        ({"oauth": {"max_grant_days": 0}}, "max_grant_days"),
        ({"oauth": {"access_token_minutes": True}}, "access_token_minutes"),
        ({"oauth": {"enabled": True}, "http": {"enabled": False}}, "mcp.http.enabled"),
        ({"rate_limit": {"calls_per_minute": -5}}, "calls_per_minute"),
        ({"app": {"enabled": 1}}, "mcp.app.enabled"),
        ({"expose_usernames": "no"}, "expose_usernames"),
        ({"scope": {"users": "alice_smith"}}, "scope.users"),
        ({"scope": {"users": [""]}}, "scope.users"),
    ])
    def test_bad_values_are_refused(self, mcp, message):
        with pytest.raises(ConfigValidationError, match=message):
            _check({"tools": ["get_status"], **mcp})

    def test_a_good_block_passes(self, caplog):
        with caplog.at_level(logging.WARNING):
            _check({"tools": ["get_status"], "expose_usernames": False,
                    "http": {"public_url": "https://study.example.org",
                             "allowed_hosts": ["study.example.org"]},
                    "oauth": {"enabled": True, "max_role": "adjudicator",
                              "max_grant_days": 14, "access_token_minutes": 30,
                              "allowed_client_hosts": ["claude.ai"]},
                    "rate_limit": {"calls_per_minute": 60, "writes_per_minute": 10},
                    "app": {"enabled": False}})
        assert not [r for r in caplog.records if "mcp" in r.getMessage()]

    def test_oauth_without_a_public_url_warns(self, caplog):
        with caplog.at_level(logging.WARNING):
            _check({"tools": ["get_status"], "oauth": {"enabled": True}})
        assert any("public_url" in r.getMessage() for r in caplog.records)

    def test_plain_http_warns_except_on_loopback(self, caplog):
        with caplog.at_level(logging.WARNING):
            _check({"tools": ["get_status"], "oauth": {"enabled": True},
                    "http": {"public_url": "http://localhost:8000"}})
        assert not [r for r in caplog.records if "https" in r.getMessage()]
        with caplog.at_level(logging.WARNING):
            _check({"tools": ["get_status"], "oauth": {"enabled": True},
                    "http": {"public_url": "http://study.example.org"}})
        assert any("https" in r.getMessage() for r in caplog.records)

    def test_the_keys_are_known(self, caplog):
        config = {"mcp": {"enabled": True, "expose_usernames": False,
                          "http": {"enabled": True, "public_url": "https://x.example",
                                   "allowed_hosts": [], "allowed_origins": []},
                          "oauth": {"enabled": False, "max_role": "admin",
                                    "max_grant_days": 1, "access_token_minutes": 5,
                                    "allow_dynamic_registration": False,
                                    "allowed_client_hosts": []},
                          "rate_limit": {"calls_per_minute": 1, "writes_per_minute": 1},
                          "app": {"enabled": True}},
                  "machine_annotators": {"phases": {"training": False}}}
        with caplog.at_level(logging.WARNING):
            validate_unknown_keys(config)
        assert not [r for r in caplog.records if "mcp" in r.getMessage()
                    or "machine_annotators" in r.getMessage()]
