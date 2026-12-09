"""
The live coding agent's checkpoints and the claude_sdk backend (potato-website,
2.16.0 docs review):

- CheckpointManager.cleanup() was never called, so in trusted mode every
  session left a potato-agent-* branch in the operator's repository (with the
  checkout switched to it). When it was called, it checked out whichever other
  branch `git branch --list` printed first, not the one the session started
  from, and it would delete a branch a restarted session had not created.
- The claude_sdk backend ignored ai_config, max_turns and the system prompt,
  inject_instruction was a no-op, and it passed a dict where the SDK takes
  ClaudeAgentOptions and read typed messages as dicts.
"""

import dataclasses
import os
import subprocess
import sys
import time
import types

import pytest

from potato.coding_agent_checkpoint import CheckpointManager
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


def _git(cwd, *args):
    return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.fixture
def repo():
    d = create_test_directory("coding_agent_release_repo")
    _git(d, "init", "-q", "-b", "zeta")
    _git(d, "config", "user.email", "t@example.com")
    _git(d, "config", "user.name", "T")
    with open(os.path.join(d, "main.py"), "w") as fh:
        fh.write("x = 1\n")
    _git(d, "add", "-A")
    _git(d, "commit", "-qm", "initial")
    # Sorts before "zeta" and before "potato-agent-*": the old cleanup went here.
    _git(d, "branch", "aaa")
    yield d
    cleanup_test_directory(d)


def _branches(d):
    return sorted(b.strip("* ").strip() for b in _git(d, "branch", "--list").splitlines())


class TestCheckpointCleanup:
    def test_cleanup_returns_to_the_starting_branch_and_keeps_the_work(self, repo):
        with open(os.path.join(repo, "notes.txt"), "w") as fh:
            fh.write("uncommitted before the session\n")
        cm = CheckpointManager(repo, "session-abcdef123456")
        assert cm.init()
        with open(os.path.join(repo, "main.py"), "w") as fh:
            fh.write("x = 2\n")
        assert cm.create_checkpoint(0, "Edit")
        assert any(b.startswith("potato-agent-") for b in _branches(repo))

        cm.cleanup()
        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "zeta"
        assert _branches(repo) == ["aaa", "zeta"]
        assert _git(repo, "log", "--format=%s", "zeta") == "initial"
        # The agent's edit and the operator's uncommitted file are still there.
        assert open(os.path.join(repo, "main.py")).read() == "x = 2\n"
        assert open(os.path.join(repo, "notes.txt")).read().startswith("uncommitted")
        # Once only: a late tool result does not make the branch again.
        assert cm.create_checkpoint(1, "Edit") is None
        cm.cleanup()
        assert _branches(repo) == ["aaa", "zeta"]

    def test_a_detached_head_goes_back_to_its_commit(self, repo):
        head = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "-q", "--detach")
        cm = CheckpointManager(repo, "session-detached00")
        assert cm.init()
        cm.cleanup()
        assert _git(repo, "rev-parse", "HEAD") == head
        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
        assert _branches(repo)[-2:] == ["aaa", "zeta"]
        assert not any(b.startswith("potato-agent-") for b in _branches(repo))

    def test_a_branch_the_session_did_not_create_is_kept(self, repo):
        existing = "potato-agent-" + "session-keep00"[:12]
        _git(repo, "branch", existing)
        cm = CheckpointManager(repo, "session-keep00")
        assert cm.init()
        cm.cleanup()
        assert existing in _branches(repo)

    def test_a_repository_it_initialised_is_removed_and_the_files_kept(self, monkeypatch):
        d = create_test_directory("coding_agent_release_plain")
        # tests/output is inside Potato's own repository: stop git finding it.
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.dirname(d))
        try:
            with open(os.path.join(d, "a.txt"), "w") as fh:
                fh.write("a\n")
            cm = CheckpointManager(d, "session-plain0000")
            if not cm.init():
                pytest.skip("git could not commit here (no identity configured)")
            assert os.path.isdir(os.path.join(d, ".git"))
            cm.cleanup()
            assert not os.path.exists(os.path.join(d, ".git"))
            assert open(os.path.join(d, "a.txt")).read() == "a\n"
        finally:
            cleanup_test_directory(d)


def _failing_on(cm, monkeypatch, verb):
    real = cm._run_git

    def run(*args):
        if args and args[0] == verb:
            raise subprocess.CalledProcessError(1, ["git", *args], stderr="refused")
        return real(*args)
    monkeypatch.setattr(cm, "_run_git", run)


class TestAFailedInitLeavesNothing:
    """potato-skill: init() ran `git init`, failed on the first commit (no
    git identity, user.useConfigOnly) and returned False without marking
    itself initialised, so cleanup() returned early and the .git stayed for
    the next session to find."""

    def test_a_repository_made_before_the_failure_is_removed(self, monkeypatch):
        d = create_test_directory("coding_agent_release_failinit")
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.dirname(d))
        try:
            with open(os.path.join(d, "a.txt"), "w") as fh:
                fh.write("a\n")
            cm = CheckpointManager(d, "session-failinit00")
            _failing_on(cm, monkeypatch, "commit")
            assert cm.init() is False
            assert sorted(os.listdir(d)) == ["a.txt"]
            cm.cleanup()
            assert sorted(os.listdir(d)) == ["a.txt"]
        finally:
            cleanup_test_directory(d)

    def test_a_branch_made_before_a_failed_first_checkpoint_is_removed(self, repo, monkeypatch):
        cm = CheckpointManager(repo, "session-failcp0000")
        _failing_on(cm, monkeypatch, "commit")
        cm.init()
        cm.cleanup()
        assert _branches(repo) == ["aaa", "zeta"]
        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "zeta"


def test_a_repository_with_no_commits_gets_checkpoints_and_is_left_unborn(monkeypatch):
    """potato-skill: rev-parse cannot name HEAD before the first commit, so
    init() returned False and the runner ran without checkpoints, silently."""
    d = create_test_directory("coding_agent_release_unborn")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.dirname(d))
    try:
        _git(d, "init", "-q", "-b", "trunk")
        _git(d, "config", "user.email", "t@example.com")
        _git(d, "config", "user.name", "T")
        with open(os.path.join(d, "a.py"), "w") as fh:
            fh.write("a = 1\n")
        cm = CheckpointManager(d, "session-unborn0000")
        assert cm.init()
        with open(os.path.join(d, "a.py"), "w") as fh:
            fh.write("a = 2\n")
        assert cm.create_checkpoint(0, "Edit")
        assert cm.rollback_to(-1)
        assert open(os.path.join(d, "a.py")).read() == "a = 1\n"
        cm.cleanup()
        assert _git(d, "symbolic-ref", "--short", "HEAD") == "trunk"
        assert subprocess.run(["git", "-C", d, "rev-parse", "--verify", "-q", "HEAD"],
                              capture_output=True).returncode != 0      # still unborn
        assert _git(d, "branch", "--list") == ""
        assert _git(d, "status", "--porcelain") == "?? a.py"
        assert os.path.isdir(os.path.join(d, ".git"))                   # the user's repo stays
    finally:
        cleanup_test_directory(d)


def test_a_workspace_inside_a_larger_repository_leaves_that_repository_alone():
    """A sandbox copy sits in .potato-sandboxes beside the working directory,
    so in an operator's project repository it is a subdirectory of that
    repository. init() switched the project's branch and committed its whole
    tree; rollback ran `git reset --hard` on it."""
    outer = create_test_directory("coding_agent_release_outer")
    try:
        _git(outer, "init", "-q", "-b", "main")
        _git(outer, "config", "user.email", "t@example.com")
        _git(outer, "config", "user.name", "T")
        with open(os.path.join(outer, "secret.txt"), "w") as fh:
            fh.write("project file\n")
        _git(outer, "add", "-A")
        _git(outer, "commit", "-qm", "project")
        with open(os.path.join(outer, "uncommitted.txt"), "w") as fh:
            fh.write("u\n")
        work = os.path.join(outer, ".potato-sandboxes", "abc")
        os.makedirs(work)
        with open(os.path.join(work, "a.py"), "w") as fh:
            fh.write("a = 1\n")

        cm = CheckpointManager(work, "session-outer0000")
        assert cm.init()
        with open(os.path.join(work, "a.py"), "w") as fh:
            fh.write("a = 2\n")
        cm.create_checkpoint(0, "Edit")
        assert cm.rollback_to(-1)
        assert open(os.path.join(work, "a.py")).read() == "a = 1\n"

        assert _branches(outer) == ["main"]
        assert _git(outer, "rev-parse", "--abbrev-ref", "HEAD") == "main"
        assert _git(outer, "log", "--format=%s") == "project"
        assert _git(outer, "diff", "--cached", "--name-only") == ""
        assert os.path.exists(os.path.join(outer, "uncommitted.txt"))
        cm.cleanup()
        assert not os.path.exists(os.path.join(work, ".git"))
        assert _branches(outer) == ["main"]
    finally:
        cleanup_test_directory(outer)


# -- every release path of a runner ------------------------------------------

class _NoopBackend:
    def __init__(self, config):
        self.config = config

    def set_sandbox(self, sandbox):
        self.sandbox = sandbox

    def start(self, task, working_dir, system_prompt=""):
        pass

    def get_events(self):
        return iter(())

    def stop(self):
        pass


class _FailingBackend(_NoopBackend):
    def start(self, task, working_dir, system_prompt=""):
        raise RuntimeError("backend could not start")


@pytest.fixture
def trusted_runner(repo, monkeypatch):
    from potato import coding_agent_backend
    from potato.coding_agent_runner import CodingAgentConfig, CodingAgentRunner
    from potato.sandbox import settings as sandbox_settings
    from potato.sandbox.settings import SandboxSettings
    monkeypatch.setitem(coding_agent_backend.BACKEND_REGISTRY, "noop_test", _NoopBackend)
    monkeypatch.setitem(coding_agent_backend.BACKEND_REGISTRY, "failing_test", _FailingBackend)
    monkeypatch.setattr(sandbox_settings, "working_dir_problem", lambda *a, **k: None)

    def make(backend="noop_test"):
        cfg = CodingAgentConfig(
            backend_type=backend, working_dir=repo,
            sandbox=SandboxSettings.from_config({
                "sandbox_mode": "trusted", "acknowledge_untrusted_code_execution": True}))
        return CodingAgentRunner("runner-session-1234", cfg, "")
    return make


@pytest.mark.parametrize("release", ["stop", "cleanup", "release_sandbox"])
def test_every_release_path_removes_the_checkpoint_branch(repo, trusted_runner, release):
    runner = trusted_runner()
    runner.start("task")
    assert any(b.startswith("potato-agent-") for b in _branches(repo))
    getattr(runner, release)()
    assert _branches(repo) == ["aaa", "zeta"]
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "zeta"


def test_a_session_that_fails_to_start_releases_what_it_made(repo, trusted_runner):
    from potato.coding_agent_runner import CodingAgentState
    runner = trusted_runner("failing_test")
    with pytest.raises(RuntimeError):
        runner.start("task")
    # The reaper only takes finished sessions; an IDLE one would be kept forever.
    assert runner.state == CodingAgentState.ERROR
    assert _branches(repo) == ["aaa", "zeta"]
    assert runner._sandbox is None


# -- claude_sdk ------------------------------------------------------------------

def _fake_sdk(script):
    """A stand-in for claude_agent_sdk 0.2.x: typed options and messages."""
    sdk = types.ModuleType("claude_agent_sdk")

    @dataclasses.dataclass
    class ClaudeAgentOptions:
        cwd: object = None
        max_turns: object = None
        model: object = None
        system_prompt: object = None
        env: dict = dataclasses.field(default_factory=dict)

    @dataclasses.dataclass
    class TextBlock:
        text: str

    @dataclasses.dataclass
    class ToolUseBlock:
        id: str
        name: str
        input: dict

    @dataclasses.dataclass
    class ToolResultBlock:
        tool_use_id: str
        content: object = None
        is_error: object = None

    @dataclasses.dataclass
    class AssistantMessage:
        content: list
        model: str = "m"
        message_id: object = None

    @dataclasses.dataclass
    class UserMessage:
        content: object

    @dataclasses.dataclass
    class ResultMessage:
        subtype: str = "success"
        is_error: bool = False
        result: object = None

    class ClaudeSDKClient:
        instances = []

        def __init__(self, options=None):
            self.options = options
            self.prompts = []
            ClaudeSDKClient.instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def query(self, prompt, session_id="default"):
            self.prompts.append(prompt)

        async def receive_response(self):
            for message in script(len(self.prompts), sdk):
                yield message

        async def interrupt(self):
            pass

    for obj in (ClaudeAgentOptions, TextBlock, ToolUseBlock, ToolResultBlock,
                AssistantMessage, UserMessage, ResultMessage, ClaudeSDKClient):
        setattr(sdk, obj.__name__, obj)
    return sdk


class _Sandbox:
    def __init__(self, isolated):
        self.is_isolated = isolated
        self.name = "container" if isolated else "trusted"


def _drain(backend, timeout=5.0):
    events, deadline = [], time.time() + timeout
    for event in backend.get_events():
        events.append(event)
        if time.time() > deadline:
            break
    return events


def _first_reply(n, sdk):
    if n == 1:
        return [sdk.AssistantMessage([sdk.TextBlock("Looking."),
                                      sdk.ToolUseBlock("t1", "Read", {"file_path": "a.py"})],
                                     message_id="m1"),
                sdk.UserMessage([sdk.ToolResultBlock("t1", "x = 1")]),
                sdk.AssistantMessage([sdk.TextBlock("Done.")], message_id="m2"),
                sdk.ResultMessage(result="Done.")]
    return [sdk.AssistantMessage([sdk.TextBlock("Followed up.")], message_id="m3"),
            sdk.ResultMessage(result="Followed up.")]


class TestClaudeSDKBackend:
    def _backend(self, monkeypatch, script=_first_reply, config=None, isolated=False):
        from potato.coding_agent_backends.claude_sdk_backend import ClaudeSDKBackend
        sdk = _fake_sdk(script)
        monkeypatch.setitem(sys.modules, "claude_agent_sdk", sdk)
        backend = ClaudeSDKBackend(config or {
            "ai_config": {"model": "claude-sonnet-5-5", "api_key": "sk-test"},
            "max_turns": 7})
        backend.set_sandbox(_Sandbox(isolated))
        return backend, sdk

    def test_the_configured_settings_reach_the_sdk(self, monkeypatch):
        backend, sdk = self._backend(monkeypatch)
        backend.start("Fix it", "/work", "Explain each step.")
        events = _drain(backend)
        options = sdk.ClaudeSDKClient.instances[-1].options
        assert isinstance(options, sdk.ClaudeAgentOptions)
        assert options.cwd == "/work" and options.max_turns == 7
        assert options.model == "claude-sonnet-5-5"
        assert options.env == {"ANTHROPIC_API_KEY": "sk-test"}
        assert options.system_prompt == {"type": "preset", "preset": "claude_code",
                                         "append": "Explain each step."}
        kinds = [e.event_type.value for e in events]
        assert kinds[-1] == "complete" and "error" not in kinds
        ends = [e.data for e in events if e.event_type.value == "tool_call_end"]
        assert ends == [{"turn_index": 0, "tool_index": 0, "tool": "Read",
                         "input": {"file_path": "a.py"}, "output": "x = 1",
                         "output_type": "code"}]
        turns = [e.data for e in events if e.event_type.value == "turn_end"]
        assert [t["content"] for t in turns] == ["Looking.", "Done."]

    def test_an_unset_api_key_reference_is_not_sent(self, monkeypatch):
        backend, sdk = self._backend(monkeypatch, config={
            "ai_config": {"api_key": "${ANTHROPIC_KEY_NOT_SET}"}})
        backend.start("t", "/w")
        _drain(backend)
        options = sdk.ClaudeSDKClient.instances[-1].options
        assert options.env == {} and options.model is None and options.max_turns == 50

    def test_an_injected_instruction_is_the_next_user_message(self, monkeypatch):
        import threading
        gate = threading.Event()

        def script(n, sdk):
            if n == 1:
                gate.wait(5)
            return _first_reply(n, sdk)

        backend, sdk = self._backend(monkeypatch, script=script)
        backend.start("Fix it", "/work")
        backend.inject_instruction("Also add a test.")
        gate.set()
        events = _drain(backend)
        assert sdk.ClaudeSDKClient.instances[-1].prompts == ["Fix it", "Also add a test."]
        assert any(e.data.get("text") == "Followed up." for e in events)
        history = backend.get_conversation_history()
        assert {"role": "user", "content": "Also add a test."} in history
        with pytest.raises(RuntimeError):
            backend.inject_instruction("too late")

    def test_an_instruction_after_the_last_queue_check_is_refused(self, monkeypatch):
        """potato-skill: between the loop finding the queue empty and the
        session finishing, the state was still running, so an instruction was
        accepted (no 409) and never sent. The empty check now closes the
        queue in the same locked step."""
        backend, _sdk = self._backend(monkeypatch)
        backend._state = "running"
        with backend._lock:          # what the loop does when it finds nothing queued
            backend._accepting = False
        assert backend.accepts_instructions() is False
        with pytest.raises(RuntimeError):
            backend.inject_instruction("too late")
        assert backend._instruction_queue == []

    def test_it_refuses_an_isolated_sandbox(self, monkeypatch):
        from potato.coding_agent_backends.claude_sdk_backend import ClaudeSDKUnavailable
        backend, sdk = self._backend(monkeypatch, isolated=True)
        with pytest.raises(ClaudeSDKUnavailable, match="sandbox_mode: trusted"):
            backend.start("t", "/w")
        assert sdk.ClaudeSDKClient.instances == []

    def test_without_the_sdk_it_says_how_to_install_it(self, monkeypatch):
        from potato.coding_agent_backends.claude_sdk_backend import (
            ClaudeSDKBackend, ClaudeSDKUnavailable)
        monkeypatch.setitem(sys.modules, "claude_agent_sdk", None)
        backend = ClaudeSDKBackend({})
        backend.set_sandbox(_Sandbox(False))
        with pytest.raises(ClaudeSDKUnavailable, match="pip install claude-agent-sdk"):
            backend.start("t", "/w")


# -- an instruction the backend cannot take ------------------------------------

class _EndedBackend(_NoopBackend):
    """A backend whose conversation is over (claude_sdk after its result)."""

    def accepts_instructions(self):
        return False

    def inject_instruction(self, text):
        raise RuntimeError("The Claude Code session has ended; start a new one.")

    def pause(self):
        pass

    def resume(self):
        pass

    def truncate_history(self, to_step):
        pass


def test_replay_with_instructions_is_refused_before_anything_is_rolled_back(repo, trusted_runner,
                                                                           monkeypatch):
    from potato import coding_agent_backend
    monkeypatch.setitem(coding_agent_backend.BACKEND_REGISTRY, "ended_test", _EndedBackend)
    runner = trusted_runner("ended_test")
    runner.start("task")
    with open(os.path.join(repo, "main.py"), "w") as fh:
        fh.write("x = 2\n")
    runner._checkpoint_mgr.create_checkpoint(0, "Edit")
    branches = list(runner.get_branches()) if hasattr(runner, "get_branches") else None
    with pytest.raises(RuntimeError, match="cannot take new instructions"):
        runner.replay_from_step(-1, instructions="try again")
    assert open(os.path.join(repo, "main.py")).read() == "x = 2\n"
    if branches is not None:
        assert list(runner.get_branches()) == branches
    runner.stop()


@pytest.mark.parametrize("route,body", [
    ("instruct", {"instruction": "more"}),
    ("replay", {"step_index": 0, "instructions": "more"}),
])
def test_the_routes_answer_409_when_the_backend_refuses(monkeypatch, route, body):
    from flask import Flask
    from potato import routes_live_coding_agent as r

    class Runner:
        def inject_instruction(self, text):
            raise RuntimeError("The Claude Code session has ended; start a new one.")

        def replay_from_step(self, *a, **k):
            raise RuntimeError("This agent's session has ended and cannot take new "
                               "instructions; start a new session.")

    monkeypatch.setattr(r, "_owned_session", lambda sid: Runner())
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(r.live_coding_agent_bp)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["username"] = "annotator"
    resp = client.post(f"/api/live_coding_agent/{route}/s1", json=body)
    assert resp.status_code == 409
    assert "ended" in resp.get_json()["error"]


# -- the manager's release paths ----------------------------------------------

class _TrackedRunner:
    def __init__(self, state, finished_at=0.0):
        self.state, self._finished_at, self._started_at = state, finished_at, finished_at
        self.cleaned = 0

    def cleanup(self):
        self.cleaned += 1


def _manager(runners, ttl=3600):
    """A manager without its background thread or atexit hook."""
    from potato.coding_agent_runner_manager import CodingAgentRunnerManager
    m = CodingAgentRunnerManager.__new__(CodingAgentRunnerManager)
    m._sessions = dict(runners)
    m._session_keys = {f"u:{sid}": sid for sid in runners}
    m._owners = {sid: "u" for sid in runners}
    m._max_sessions, m._session_ttl = 10, ttl
    return m


def test_the_reaper_releases_only_sessions_finished_past_the_ttl():
    """potato-skill: the reaper, eviction and the exit hook had no test."""
    from potato.coding_agent_runner import CodingAgentState as S
    old = _TrackedRunner(S.COMPLETED, time.time() - 7200)
    recent = _TrackedRunner(S.COMPLETED, time.time() - 60)
    running = _TrackedRunner(S.RUNNING, time.time() - 7200)
    m = _manager({"a": old, "b": recent, "c": running})
    m._reap_expired()
    assert (old.cleaned, recent.cleaned, running.cleaned) == (1, 0, 0)
    assert set(m._sessions) == {"b", "c"}


def test_eviction_releases_a_finished_session_and_never_a_live_one():
    from potato.coding_agent_runner import CodingAgentState as S
    live = _TrackedRunner(S.RUNNING)
    done = _TrackedRunner(S.ERROR)
    m = _manager({"a": live, "b": done})
    m._evict_oldest()
    assert (live.cleaned, done.cleaned) == (0, 1)
    assert set(m._sessions) == {"a"}
    m._evict_oldest()
    assert live.cleaned == 0 and set(m._sessions) == {"a"}


def test_the_exit_hook_releases_every_session_and_survives_a_failure():
    from potato.coding_agent_runner import CodingAgentState as S

    class _Broken(_TrackedRunner):
        def cleanup(self):
            raise RuntimeError("docker went away")
    a, b = _TrackedRunner(S.RUNNING), _TrackedRunner(S.PAUSED)
    m = _manager({"a": a, "x": _Broken(S.RUNNING), "b": b})
    m._release_all()
    assert (a.cleaned, b.cleaned) == (1, 1)


@pytest.mark.parametrize("mode", ["container", "bubblewrap"])
def test_claude_sdk_with_an_isolated_sandbox_is_refused_at_boot(mode, monkeypatch):
    """potato-website: the config loaded cleanly and the refusal came only at
    the first Start Agent. The sandbox's own preflight is never reached."""
    from potato import flask_server
    import potato.sandbox as sandbox_pkg
    monkeypatch.setattr(sandbox_pkg, "preflight", lambda s: pytest.fail("reached preflight"))
    config = {"live_coding_agent": {"backend_type": "claude_sdk", "sandbox_mode": mode,
                                    "working_dir": "./workspace"}}
    with pytest.raises(RuntimeError, match="claude_sdk"):
        flask_server._preflight_coding_agent_sandbox(config)


def test_claude_sdk_in_trusted_mode_passes_the_boot_check(monkeypatch):
    from potato import flask_server
    import potato.sandbox as sandbox_pkg
    import potato.sandbox.settings as sandbox_settings
    monkeypatch.setattr(sandbox_pkg, "preflight", lambda s: None)
    monkeypatch.setattr(sandbox_settings, "working_dir_problem", lambda *a, **k: None)
    flask_server._preflight_coding_agent_sandbox({"live_coding_agent": {
        "backend_type": "claude_sdk", "sandbox_mode": "trusted",
        "acknowledge_untrusted_code_execution": True, "working_dir": "./workspace"}})


def test_a_new_workspace_repository_needs_no_git_identity_on_the_host(monkeypatch):
    """init() makes its own repository for a workspace that is not one, and
    commits in it. On a host with no git identity (a server container, the
    CI runner) that commit failed and checkpointing turned off."""
    home = create_test_directory("coding_agent_no_identity_home")
    work = create_test_directory("coding_agent_no_identity_work")
    try:
        monkeypatch.setenv("HOME", home)
        monkeypatch.setenv("XDG_CONFIG_HOME", home)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.path.join(home, "none"))
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.path.dirname(work))
        # git otherwise guesses an identity from the account and host name,
        # which works on a Mac and fails on the Linux CI runner.
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "user.useConfigOnly")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
        for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                    "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL"):
            monkeypatch.delenv(var, raising=False)
        with open(os.path.join(work, "a.py"), "w") as fh:
            fh.write("a = 1\n")

        cm = CheckpointManager(work, "session-noident000")
        assert cm.init()
        with open(os.path.join(work, "a.py"), "w") as fh:
            fh.write("a = 2\n")
        assert cm.create_checkpoint(0, "Edit")
        assert cm.rollback_to(-1)
        assert open(os.path.join(work, "a.py")).read() == "a = 1\n"
    finally:
        cleanup_test_directory(work)
        cleanup_test_directory(home)
