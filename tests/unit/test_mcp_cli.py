"""
`potato mcp` commands for tokens, grants and client configs.

The config blocks are parsed back with the reader each client uses (JSON, or
TOML for Codex), since a block that prints but does not parse is the failure
a person hits first.
"""

import json
import sys
import time

import pytest
import yaml

from potato.mcp_server import cli
from tests.helpers.test_utils import create_test_directory

MACHINE = "bot-1"


@pytest.fixture
def config_file():
    task_dir = create_test_directory(f"mcp_cli_{time.time_ns()}")
    path = f"{task_dir}/config.yaml"
    with open(path, "w") as f:
        yaml.safe_dump({
            "annotation_task_name": "CLI", "task_dir": ".",
            "machine_annotators": {"enabled": True,
                                   "annotators": [{"id": MACHINE, "kind": "llm"}]},
            "mcp": {"enabled": True, "tools": ["get_status", "get_next_item"]},
        }, f)
    return path


def _run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


class TestTokens:
    def test_a_token_bound_to_a_machine(self, config_file, capsys):
        code, out, err = _run(capsys, "issue-token", "--config", config_file,
                              "--name", "labeller", "--machine-id", MACHINE,
                              "--tools", "get_next_item", "--expires", "7d")
        assert code == 0
        token = out.strip()
        assert f"as the machine annotator {MACHINE!r}" in err
        assert token not in err

        from potato.server_utils.agent_tokens import verify_token
        record = verify_token(token, cli._load_task_config(config_file))
        assert record.machine_id == MACHINE
        assert record.tools == ["get_next_item"]
        assert record.expires

    def test_an_unbound_token_is_said_to_be_read_only(self, config_file, capsys):
        code, _, err = _run(capsys, "issue-token", "--config", config_file,
                            "--name", "reader")
        assert code == 0
        assert "cannot record annotations" in err

    def test_an_undeclared_machine_is_refused(self, config_file, capsys):
        code, out, err = _run(capsys, "issue-token", "--config", config_file,
                              "--name", "x", "--machine-id", "alice")
        assert code == 1 and out == ""
        assert "alice" in err

    def test_the_listing_shows_binding_and_expiry(self, config_file, capsys):
        _run(capsys, "issue-token", "--config", config_file, "--name", "labeller",
             "--machine-id", MACHINE, "--expires", "1d")
        _run(capsys, "issue-token", "--config", config_file, "--name", "reader")
        code, out, _ = _run(capsys, "tokens", "--config", config_file)
        assert code == 0
        rows = {line.split()[0]: line for line in out.splitlines()[1:]}
        assert MACHINE in rows["labeller"] and "active" in rows["labeller"]
        assert "never" in rows["reader"]

    def test_an_expired_token_is_listed_as_expired(self, config_file, capsys, monkeypatch):
        _run(capsys, "issue-token", "--config", config_file, "--name", "old",
             "--expires", "1m")
        from potato.server_utils import agent_tokens
        real = agent_tokens.TokenRecord.is_expired
        monkeypatch.setattr(agent_tokens.TokenRecord, "is_expired",
                            lambda self, now=None: bool(self.expires) or real(self))
        _, out, _ = _run(capsys, "tokens", "--config", config_file)
        assert "expired" in out


class TestGrants:
    def test_list_and_revoke(self, config_file, capsys):
        from potato.mcp_server import oauth_store
        config = cli._load_task_config(config_file)
        grant = oauth_store.create_grant(
            config, client_id="https://c.example/c.json", client_name="Claude",
            machine_id=MACHINE, role="annotator", tools=["get_next_item"], days=3,
            approved_by="admin-key")

        code, out, _ = _run(capsys, "grants", "--config", config_file)
        assert code == 0 and grant in out and "Claude" in out and "active" in out

        code, out, _ = _run(capsys, "revoke-grant", "--config", config_file, grant)
        assert code == 0 and "Revoked" in out
        _, out, _ = _run(capsys, "grants", "--config", config_file)
        assert grant not in out
        _, out, _ = _run(capsys, "grants", "--config", config_file, "--all")
        assert grant in out and "revoked" in out

        code, _, err = _run(capsys, "revoke-grant", "--config", config_file, grant)
        assert code == 1 and "No active grant" in err


class TestClientConfigs:
    @pytest.mark.parametrize("client", ["claude-code", "cursor"])
    def test_http_json_clients(self, capsys, client):
        code, out, _ = _run(capsys, "config", "--client", client,
                            "--url", "https://study.example.org/")
        assert code == 0
        entry = json.loads(out)["mcpServers"]["potato"]
        assert entry["url"] == "https://study.example.org/mcp"
        assert "POTATO_AGENT_TOKEN" in entry["headers"]["Authorization"]

    def test_claude_desktop_bridges_over_stdio(self, capsys):
        # Its config file only starts local processes.
        code, out, err = _run(capsys, "config", "--client", "claude-desktop",
                              "--url", "https://study.example.org/mcp")
        assert code == 0
        entry = json.loads(out)["mcpServers"]["potato"]
        assert entry["args"][-3:] == ["connect", "--url", "https://study.example.org"]
        assert "custom connector" in err

    def test_codex_is_toml(self, capsys):
        tomllib = pytest.importorskip("tomllib")
        _, out, _ = _run(capsys, "config", "--client", "codex",
                         "--url", "https://study.example.org")
        server = tomllib.loads(out)["mcp_servers"]["potato"]
        assert server == {"url": "https://study.example.org/mcp",
                          "bearer_token_env_var": "POTATO_AGENT_TOKEN"}

        _, out, _ = _run(capsys, "config", "--client", "codex", "--root", ".")
        server = tomllib.loads(out)["mcp_servers"]["potato"]
        assert server["command"] == sys.executable
        assert server["args"][:4] == ["-m", "potato", "mcp", "serve"]

    def test_the_default_is_a_local_server(self, capsys):
        _, out, _ = _run(capsys, "config")
        entry = json.loads(out)["mcpServers"]["potato"]
        assert entry["args"][:4] == ["-m", "potato", "mcp", "serve"]

    def test_tools_prints_the_prefixed_names(self, capsys):
        _, out, _ = _run(capsys, "tools")
        assert "potato__validate_config" in out
        assert "\n  validate_config" not in out


def test_config_warns_about_a_plain_http_study(capsys):
    from argparse import Namespace

    from potato.mcp_server.cli import cmd_config

    cmd_config(Namespace(client="claude-code", url="http://study.example.org"))
    assert "https" in capsys.readouterr().err
    cmd_config(Namespace(client="claude-code", url="http://localhost:8000"))
    assert "Warning" not in capsys.readouterr().err
