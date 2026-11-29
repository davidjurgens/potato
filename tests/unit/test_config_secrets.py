"""redacted_config: every secret in a task config is replaced, nothing else is.

The MCP ``get_config`` tool returns this to agents. Each case below is a shape
a real secret takes in a Potato config.
"""

import pytest

from potato.server_utils.config_secrets import REDACTED, redacted_config

ENV = {"MY_TOKEN": "tok-env-123456", "SHORT_KEY": "abc", "PATH": "/usr/bin"}


def _r(config):
    return redacted_config(config, environ=ENV)


class TestSecretsAreRedacted:
    def test_a_list_under_a_secret_key(self):
        out = _r({"a": {"token": ["tok-1"], "api_keys": ["sk-1", "sk-2"]}})
        assert out["a"] == {"token": [REDACTED], "api_keys": [REDACTED, REDACTED]}

    def test_a_mapping_under_a_secret_key(self):
        out = _r({"credentials": {"user": "u", "key": "k", "rotate": True}})
        assert out["credentials"] == {"user": REDACTED, "key": REDACTED, "rotate": True}

    def test_a_token_used_as_the_url_user(self):
        out = _r({"repo": "https://ghp_abc123@github.com/o/r.git"})
        assert out["repo"] == f"https://{REDACTED}@github.com/o/r.git"

    def test_a_url_password_keeps_the_user_name(self):
        out = _r({"db": "postgresql://potato:pw@db:5432/p"})
        assert out["db"] == f"postgresql://potato:{REDACTED}@db:5432/p"

    @pytest.mark.parametrize("name", ["key", "token", "api_key", "access_token", "sig"])
    def test_a_secret_query_parameter(self, name):
        out = _r({"u": f"https://x.example/y?{name}=SECRET&page=2"})
        assert out["u"] == f"https://x.example/y?{name}={REDACTED}&page=2"

    def test_a_webhook_url_is_the_credential(self):
        out = _r({"webhooks": {"enabled": True, "endpoints": [
            {"url": "https://discord.com/api/webhooks/123/SECRETPATH", "secret": "s"}]}})
        endpoint = out["webhooks"]["endpoints"][0]
        assert endpoint == {"url": f"https://discord.com/{REDACTED}", "secret": REDACTED}

    def test_an_env_secret_inside_a_longer_string(self):
        out = _r({"headers": {"auth": "Bearer tok-env-123456"},
                  "opts": {"x": "tok-env-123456"}})
        assert out["headers"]["auth"] == f"Bearer {REDACTED}"
        assert out["opts"]["x"] == REDACTED

    def test_azure_names_and_connection_strings(self):
        out = _r({"Ocp-Apim-Subscription-Key": "az",
                  "conn": "AccountName=a;AccountKey=AK;EndpointSuffix=core"})
        assert out["Ocp-Apim-Subscription-Key"] == REDACTED
        assert out["conn"] == f"AccountName=a;AccountKey={REDACTED};EndpointSuffix=core"


class TestOrdinarySettingsSurvive:
    def test_option_names_that_look_like_secrets(self):
        config = {"item_properties": {"text_key": "text", "id_key": "id",
                                      "private_keys": ["email"]},
                  "ai_config": {"max_tokens": 400},
                  "require_password": True,
                  "writeback": {"secret_key_env": "LANGFUSE_SECRET"},
                  "u": "https://host:8080/@scope/pkg",
                  "short": "abc"}
        assert _r(config) == config

    def test_the_input_is_not_modified(self):
        config = {"database": {"password": "pw"}}
        _r(config)
        assert config == {"database": {"password": "pw"}}

    def test_dropped_and_internal_keys_are_left_out(self):
        out = redacted_config({"mcp": {"tools": []}, "_state": 1, "port": 8000},
                              drop={"mcp"}, environ={})
        assert out == {"port": 8000}
