"""Unit tests for coding-agent proxies.

The planner LLM is replaced with a deterministic stub queue so each test
controls exactly which actions get executed. The subprocess proxy runs
real `python` / `bash` commands; the docker proxy is exercised via
mocked subprocess calls so the test suite doesn't require a Docker
daemon.
"""
import json
import os
import shutil
from unittest.mock import patch, MagicMock

import contextlib

import pytest


@contextlib.contextmanager
def _patch_run(**kwargs):
    """One mock for subprocess.run and run_capped: step commands go through
    run_capped (output capped), docker info/kill through subprocess.run."""
    mock = MagicMock(**kwargs)
    with patch("potato.agent_proxy.coding_proxy.subprocess.run", mock), \
            patch("potato.agent_proxy.coding_proxy.run_capped", mock):
        yield mock

from potato.agent_proxy import AgentProxyFactory
from potato.agent_proxy.coding_proxy import (
    CodingAgentProxy,
    DockerCodingAgentProxy,
    SubprocessCodingAgentProxy,
    _ExecResult,
)


def _stub_planner(*plan_dicts):
    """Build a stub LLM that returns the given dicts in order, one per call.

    The dicts are the {thought, action} objects the real planner returns.
    """
    queue = list(plan_dicts)

    def chat_query(messages):
        if not queue:
            return json.dumps({"thought": "", "action": {"type": "finish", "code": "done"}})
        return json.dumps(queue.pop(0))

    stub = MagicMock()
    stub.chat_query.side_effect = chat_query
    return stub


@pytest.fixture
def subprocess_proxy():
    proxy = SubprocessCodingAgentProxy({
        "type": "subprocess_coding",
        "llm": {"endpoint_type": "ollama", "model": "stub"},
        "execution": {"per_step_timeout": 5, "max_output_chars": 2000},
    })
    return proxy


class TestRegistration:
    def test_subprocess_coding_registered(self):
        assert "subprocess_coding" in AgentProxyFactory.get_supported_types()

    def test_docker_coding_registered(self):
        assert "docker_coding" in AgentProxyFactory.get_supported_types()


class TestSubprocessCodingAgentProxy:
    def test_python_action_runs_and_captures_stdout(self, subprocess_proxy):
        plan = {"thought": "compute", "action": {"type": "python", "code": "print(2 + 2)"}}
        subprocess_proxy._llm = _stub_planner(plan)
        ctx = subprocess_proxy.start_session("Compute 2+2")
        try:
            resp = subprocess_proxy.send_message("please compute 2+2", ctx)
            assert resp.message.role == "agent"
            assert "4" in resp.message.content
            assert "[exit=0]" in resp.message.content
        finally:
            subprocess_proxy.end_session(ctx)
            assert not os.path.exists(ctx["workspace"])

    def test_shell_action_runs_in_workspace(self, subprocess_proxy):
        plan = {"thought": "list files", "action": {"type": "shell", "code": "echo hello && ls"}}
        subprocess_proxy._llm = _stub_planner(plan)
        ctx = subprocess_proxy.start_session("list things")
        try:
            resp = subprocess_proxy.send_message("ls the workspace", ctx)
            assert "hello" in resp.message.content
            assert "[exit=0]" in resp.message.content
        finally:
            subprocess_proxy.end_session(ctx)

    def test_starter_files_written_to_workspace(self):
        proxy = SubprocessCodingAgentProxy({
            "llm": {"endpoint_type": "ollama"},
            "execution": {
                "per_step_timeout": 5,
                "starter_files": {"hello.txt": "world\n"},
            },
        })
        proxy._llm = _stub_planner({
            "thought": "read", "action": {"type": "shell", "code": "cat hello.txt"},
        })
        ctx = proxy.start_session("starter")
        try:
            resp = proxy.send_message("read it", ctx)
            assert "world" in resp.message.content
        finally:
            proxy.end_session(ctx)

    def test_finish_action_marks_session_done(self, subprocess_proxy):
        plan = {"thought": "all good", "action": {"type": "finish", "code": "Sum is 4"}}
        subprocess_proxy._llm = _stub_planner(plan)
        ctx = subprocess_proxy.start_session("compute 2+2")
        try:
            resp = subprocess_proxy.send_message("please compute 2+2", ctx)
            assert resp.done is True
            assert "Sum is 4" in resp.message.content
            assert ctx["finished"] is True
            # Subsequent send_message returns done=True without re-planning
            resp2 = subprocess_proxy.send_message("hi", ctx)
            assert resp2.done is True
        finally:
            subprocess_proxy.end_session(ctx)

    def test_timeout_terminates_long_running_code(self):
        proxy = SubprocessCodingAgentProxy({
            "llm": {"endpoint_type": "ollama"},
            "execution": {"per_step_timeout": 1, "max_output_chars": 500},
        })
        plan = {"thought": "loop", "action": {"type": "python", "code": "while True: pass"}}
        proxy._llm = _stub_planner(plan)
        ctx = proxy.start_session("infinite loop")
        try:
            resp = proxy.send_message("loop forever", ctx)
            assert "timeout" in resp.message.content.lower()
        finally:
            proxy.end_session(ctx)

    def test_invalid_action_type_falls_through(self, subprocess_proxy):
        plan = {"thought": "?", "action": {"type": "magic", "code": "do stuff"}}
        subprocess_proxy._llm = _stub_planner(plan)
        ctx = subprocess_proxy.start_session("test")
        try:
            resp = subprocess_proxy.send_message("hi", ctx)
            assert "invalid action type" in resp.message.content.lower()
        finally:
            subprocess_proxy.end_session(ctx)

    def test_planner_failure_aborts_session(self, subprocess_proxy):
        subprocess_proxy._llm = MagicMock()
        subprocess_proxy._llm.chat_query.side_effect = RuntimeError("model down")
        ctx = subprocess_proxy.start_session("test")
        try:
            resp = subprocess_proxy.send_message("hi", ctx)
            assert resp.message.role == "error"
            assert ctx["finished"] is True
        finally:
            subprocess_proxy.end_session(ctx)

    def test_output_truncation(self):
        proxy = SubprocessCodingAgentProxy({
            "llm": {"endpoint_type": "ollama"},
            "execution": {"per_step_timeout": 5, "max_output_chars": 100},
        })
        plan = {
            "thought": "spam", "action": {"type": "python", "code": "print('x' * 5000)"},
        }
        proxy._llm = _stub_planner(plan)
        ctx = proxy.start_session("spam")
        try:
            resp = proxy.send_message("spam", ctx)
            assert "truncated" in resp.message.content
            # Make sure we don't dump 5000 characters
            assert resp.message.content.count("x") < 1000
        finally:
            proxy.end_session(ctx)

    def test_end_session_removes_workspace(self, subprocess_proxy):
        ctx = subprocess_proxy.start_session("noop")
        ws = ctx["workspace"]
        assert os.path.isdir(ws)
        subprocess_proxy.end_session(ctx)
        assert not os.path.isdir(ws)


class TestDockerCodingAgentProxy:
    def test_init_warns_when_docker_missing(self, caplog):
        with patch("potato.agent_proxy.coding_proxy.shutil.which", return_value=None):
            with caplog.at_level("WARNING", logger="potato.agent_proxy.coding_proxy"):
                DockerCodingAgentProxy({"llm": {}, "execution": {}, "docker": {}})
            assert any("docker" in r.message.lower() for r in caplog.records)

    def test_execute_invokes_docker_run_with_safe_flags(self, tmp_path):
        proxy = DockerCodingAgentProxy({
            "llm": {"endpoint_type": "ollama"},
            "execution": {"per_step_timeout": 5},
            "docker": {
                "image": "python:3.11-slim",
                "memory": "256m",
                "cpus": "0.5",
                "network": "none",
            },
        })
        ws = str(tmp_path)
        ctx = {"workspace": ws}
        completed = MagicMock()
        completed.stdout = "4\n"
        completed.stderr = ""
        completed.returncode = 0
        with _patch_run( return_value=completed) as run:
            result = proxy._execute("python", "print(2+2)", ctx)
            cmd = run.call_args.args[0]
            # Safe-by-default flags must be present
            assert "--rm" in cmd
            assert "--network=none" in cmd
            assert "--memory=256m" in cmd
            assert "--cpus=0.5" in cmd
            assert "--read-only" in cmd
            assert any(c.startswith(f"{ws}:") for c in cmd)  # workspace mount
            assert "python:3.11-slim" in cmd
            assert result.exit_code == 0
            assert "4" in result.stdout

    def test_execute_handles_docker_missing(self, tmp_path):
        proxy = DockerCodingAgentProxy({
            "llm": {"endpoint_type": "ollama"},
            "execution": {"per_step_timeout": 5},
            "docker": {"image": "python:3.11-slim"},
        })
        ws = str(tmp_path)
        with _patch_run(side_effect=FileNotFoundError("docker not on PATH"),
        ):
            result = proxy._execute("python", "print(1)", {"workspace": ws})
            assert result.error and "docker" in result.error
            assert result.exit_code is None


class TestDockerStepCodeIsOutOfTheContainersReach:
    """Code from one step must not be able to choose where the host writes the
    next step's code. The host wrote it to <workspace>/_action.py, which the
    container can replace with a symlink, so step N+1's code landed in any
    host file the server could write (a sandbox escape)."""

    def _proxy(self, rootless=False):
        proxy = DockerCodingAgentProxy({
            "llm": {"endpoint_type": "ollama"},
            "execution": {"per_step_timeout": 5},
            "docker": {"image": "python:3.11-slim"},
        })
        proxy._rootless_cached = rootless
        return proxy

    def _run_capturing(self, proxy, action_type, code, ws):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            mount = next(c for c in cmd if c.endswith(f":{proxy.ACTION_MOUNT}:ro"))
            host_dir = mount[: -len(f":{proxy.ACTION_MOUNT}:ro")]
            seen["host_dir"] = host_dir
            seen["files"] = {n: open(os.path.join(host_dir, n)).read()
                             for n in os.listdir(host_dir)}
            done = MagicMock()
            done.stdout, done.stderr, done.returncode = "", "", 0
            return done

        with _patch_run( side_effect=fake_run):
            proxy._execute(action_type, code, {"workspace": ws})
        return seen

    @pytest.mark.parametrize("action_type, name", [("python", "_action.py"),
                                                   ("shell", "_action.sh")])
    def test_a_planted_symlink_is_not_written_through(self, tmp_path, action_type, name):
        ws = tmp_path / "ws"
        ws.mkdir()
        canary = tmp_path / "host_file.py"
        canary.write_text("ORIGINAL\n")
        os.chmod(canary, 0o644)
        # What step N's code did inside the container.
        os.symlink(canary, ws / name)

        seen = self._run_capturing(self._proxy(), action_type, "print('step N+1')", str(ws))

        assert canary.read_text() == "ORIGINAL\n"
        assert os.stat(canary).st_mode & 0o777 == 0o644
        assert seen["files"] == {name: "print('step N+1')"}
        # The code is outside the workspace, mounted read-only, and gone after.
        assert not seen["host_dir"].startswith(str(ws))
        assert not os.path.exists(seen["host_dir"])
        assert seen["cmd"][-1] == f"{DockerCodingAgentProxy.ACTION_MOUNT}/{name}"

    def test_a_planted_fifo_does_not_hang_the_server(self, tmp_path):
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFOs on this platform")
        ws = tmp_path / "ws"
        ws.mkdir()
        os.mkfifo(ws / "_action.py")
        seen = self._run_capturing(self._proxy(), "python", "print(1)", str(ws))
        assert seen["files"] == {"_action.py": "print(1)"}

    def test_container_is_unprivileged(self, tmp_path):
        seen = self._run_capturing(self._proxy(), "python", "print(1)", str(tmp_path))
        cmd = seen["cmd"]
        assert "--cap-drop=ALL" in cmd
        assert "--security-opt=no-new-privileges" in cmd
        assert f"--pids-limit={DockerCodingAgentProxy.PIDS_LIMIT}" in cmd
        assert cmd[cmd.index("-e") + 1] == "HOME=/tmp"
        if hasattr(os, "getuid"):
            assert cmd[cmd.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"

    def test_rootless_docker_keeps_the_default_user(self, tmp_path):
        """On rootless Docker --user <host uid> maps to a subordinate uid that
        cannot open the 0700 workspace; container root is the host user there."""
        seen = self._run_capturing(self._proxy(rootless=True), "python", "print(1)", str(tmp_path))
        assert "--user" not in seen["cmd"]

    def test_rootless_is_detected_from_docker_info(self):
        proxy = self._proxy()
        proxy._rootless_cached = None
        info = MagicMock(stdout='["name=seccomp,profile=builtin","name=rootless"]')
        info.returncode = 0
        with _patch_run( return_value=info):
            assert proxy._rootless() is True

    def test_a_failed_docker_info_is_asked_again(self):
        proxy = self._proxy()
        proxy._rootless_cached = None
        down = MagicMock(stdout="", returncode=1)
        up = MagicMock(stdout='["name=rootless"]', returncode=0)
        with _patch_run( side_effect=[down, up]):
            assert proxy._rootless() is False
            assert proxy._rootless() is True

    def test_a_timed_out_step_kills_its_container(self, tmp_path):
        import subprocess as sp
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:2] == ["docker", "run"]:
                raise sp.TimeoutExpired(cmd, 5)
            return MagicMock(stdout="", stderr="", returncode=0)

        with _patch_run( side_effect=fake_run):
            result = self._proxy()._execute("python", "while True: pass", {"workspace": str(tmp_path)})
        assert result.timed_out
        name = calls[0][calls[0].index("--name") + 1]
        assert calls[1] == ["docker", "kill", name]
