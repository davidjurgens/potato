"""Host git never works on a workspace the sandbox is still changing.

git checks each path with lstat and then opens it. A process left running in
the sandbox (`cmd &` in a container) that kept swapping a workspace file
between a regular file and a symlink to a host file won that race: `git add`
stored the link's target -- the admin key, say -- as the file's content, and
the step's diff, which the annotator reads, showed it. Every host git call now
runs inside the sandbox's quiesced(): exec is locked out and the container is
paused (potato/sandbox/base.py, container.py; potato/coding_agent_git.py).
"""

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from potato.coding_agent_checkpoint import CheckpointManager
from potato.coding_agent_git import GitRunner
from potato.sandbox.base import SandboxError
from potato.sandbox.container import ContainerBackend
from potato.sandbox.settings import SandboxSettings
from potato.server_utils.container_utils import ContainerError
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

SECRET = "SECRET-ADMIN-KEY-0123456789"

# Flips ws/f between a regular file and a link to the host secret, forever.
SWAPPER = r"""
import os, sys
ws, target, scratch = sys.argv[1], sys.argv[2], sys.argv[3]
f = os.path.join(ws, "f")
reg, lnk = os.path.join(scratch, "r"), os.path.join(scratch, "l")
while True:
    try:
        with open(reg, "w") as h:
            h.write("benign\n")
        os.replace(reg, f)
        if os.path.lexists(lnk):
            os.unlink(lnk)
        os.symlink(target, lnk)
        os.replace(lnk, f)
    except OSError:
        pass
"""


@pytest.fixture
def setup():
    root = create_test_directory("coding_agent_checkpoint_race")
    ws = os.path.join(root, "ws")
    git_dir = os.path.join(root, "private.git")
    host = os.path.join(root, "host")
    os.makedirs(ws)
    os.makedirs(host)
    secret = os.path.join(host, "admin_api_key.txt")
    with open(secret, "w") as f:
        f.write(SECRET + "\n")
    with open(os.path.join(ws, "main.py"), "w") as f:
        f.write("print(1)\n")
    yield root, ws, git_dir, secret
    cleanup_test_directory(root)


@contextmanager
def _swapping(ws, secret):
    # Staging files sit beside the workspace (a git-ignored folder, inside a
    # real sandbox), so the only change git sees is the swap itself.
    scratch = os.path.join(os.path.dirname(ws), "scratch")
    os.makedirs(scratch, exist_ok=True)
    proc = subprocess.Popen([sys.executable, "-c", SWAPPER, ws, secret, scratch])
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait()


def _freezer(proc):
    """What `docker pause` does to the container: every process stops, and
    the host waits until it has."""
    @contextmanager
    def hold():
        os.kill(proc.pid, signal.SIGSTOP)
        os.waitpid(proc.pid, os.WUNTRACED)
        try:
            yield
        finally:
            os.kill(proc.pid, signal.SIGCONT)
    return hold


def _leaks(mgr, steps):
    for step in range(1, steps + 1):
        assert mgr.create_checkpoint(step, "bash"), f"step {step} got no checkpoint"
        diff = mgr.get_diff_since(0)
        if SECRET in diff:
            return True
        time.sleep(0.002)
    return False


def test_checkpoints_work_against_a_frozen_sandbox(setup):
    """With the swapper frozen for each checkpoint, every checkpoint
    succeeds and records f as what it is (a file or a link), never the
    content behind a link.

    Without the hold the race is real but narrow (roughly one leak in a few
    hundred checkpoints on an Apple Silicon laptop), too rare to show here
    reliably; the tests below pin down that the hold is always taken."""
    _root, ws, git_dir, secret = setup
    with _swapping(ws, secret) as proc:
        time.sleep(0.2)
        mgr = CheckpointManager(ws, "racesession1", git_dir=git_dir, hold=_freezer(proc))
        assert mgr.init()
        assert not _leaks(mgr, 25)
        assert mgr.get_file_at(25, "f") in ("benign\n", secret)


def test_every_git_command_runs_inside_the_hold(setup):
    _root, ws, git_dir, _secret = setup
    state = {"held": 0, "outside": [], "entered": 0}

    @contextmanager
    def hold():
        state["entered"] += 1
        state["held"] += 1
        try:
            yield
        finally:
            state["held"] -= 1

    runner = GitRunner(ws, git_dir, hold=hold)
    real_run = subprocess.run

    def spy(cmd, *a, **kw):
        if cmd and cmd[0] == "git" and not state["held"]:
            state["outside"].append(cmd)
        return real_run(cmd, *a, **kw)

    mgr = CheckpointManager(ws, "racesession2", git_dir=git_dir)
    mgr._git = runner
    with patch("potato.coding_agent_git.subprocess.run", side_effect=spy):
        assert mgr.init()
        before = state["entered"]
        with open(os.path.join(ws, "new.py"), "w") as f:
            f.write("x = 1\n")
        assert mgr.create_checkpoint(1, "write")
        # One pause for the whole checkpoint, not one per git command.
        assert state["entered"] == before + 1
        assert mgr.rollback_to(0)
    assert state["outside"] == []


def test_the_runner_hands_the_sandbox_hold_to_the_checkpoints():
    from potato.coding_agent_runner import CodingAgentConfig, CodingAgentRunner
    root = create_test_directory("coding_agent_checkpoint_race_runner")
    try:
        cfg = CodingAgentConfig.from_config(
            {"live_coding_agent": {"sandbox_mode": "container", "working_dir": root}})
        runner = CodingAgentRunner("s-hold", cfg)

        class Box:
            is_isolated = True

            def create(self, session_id):
                return root

            def describe(self):
                return "fake"

            @contextmanager
            def quiesced(self):
                yield

        box = Box()
        seen = {}

        class Mgr:
            def __init__(self, *a, **kw):
                seen.update(kw)
                self.git = None

            def init(self):
                return True

            def commit_at(self, step):
                return None

        with patch("potato.coding_agent_runner.create_backend", return_value=box), \
                patch("potato.coding_agent_runner.CheckpointManager", Mgr), \
                patch("potato.coding_agent_runner.BranchManager"), \
                patch("potato.coding_agent_runner.create_agent_backend",
                      side_effect=RuntimeError("stop here")), \
                patch("potato.sandbox.settings.working_dir_problem", return_value=None):
            with pytest.raises(RuntimeError, match="stop here"):
                runner.start("task")
        assert seen.get("hold") == box.quiesced
    finally:
        cleanup_test_directory(root)


# -- the container backend ------------------------------------------------

def _container(calls, fail=()):
    box = ContainerBackend(create_test_directory("coding_agent_race_box"),
                           SandboxSettings(mode="container"))
    box._created = True
    box._container = "potato-sbx-test"

    def run_cli(cli, args, check=True, timeout=120):
        calls.append(args[0] if args[0] != "exec" else "exec:stop")
        if args[0] in fail:
            raise ContainerError("%s not supported" % args[0])

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()
    return box, run_cli


def test_the_container_is_paused_for_the_hold_and_resumed_after():
    calls = []
    box, run_cli = _container(calls)
    with patch("potato.sandbox.container.run_cli", side_effect=run_cli):
        with box.quiesced():
            assert calls == ["pause"]
    assert calls == ["pause", "unpause"]


def test_a_container_that_cannot_pause_has_its_processes_stopped():
    calls = []
    box, run_cli = _container(calls, fail=("pause",))
    with patch("potato.sandbox.container.run_cli", side_effect=run_cli):
        with box.quiesced():
            # A pause that timed out may have paused it: unpause, then stop.
            assert calls == ["pause", "unpause", "exec:stop"]
    assert calls.count("unpause") == 1


def test_a_pause_failure_is_logged_once(caplog):
    calls = []
    box, run_cli = _container(calls, fail=("pause",))
    with patch("potato.sandbox.container.run_cli", side_effect=run_cli):
        for _ in range(3):
            with box.quiesced():
                pass
    assert sum("Could not pause" in r.getMessage() for r in caplog.records) == 1


def test_a_sandbox_that_cannot_be_stilled_gets_no_checkpoint(setup):
    _root, ws, git_dir, _secret = setup
    calls = []
    box, run_cli = _container(calls, fail=("pause", "exec"))
    mgr = CheckpointManager(ws, "racesession3", git_dir=git_dir, hold=box.quiesced)
    with patch("potato.sandbox.container.run_cli", side_effect=run_cli):
        with pytest.raises(SandboxError):
            with box.quiesced():
                pass
        assert mgr.init() is False or mgr.create_checkpoint(1, "bash") is None


def test_a_running_command_holds_off_the_host():
    calls = []
    box, _run_cli = _container(calls)
    started, release, order = threading.Event(), threading.Event(), []

    def slow_cli(cli, args, check=True, timeout=120):
        if args[0] == "exec":
            started.set()
            release.wait(5)
            order.append("exec done")

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()

    with patch("potato.sandbox.container.run_cli", side_effect=slow_cli):
        t = threading.Thread(target=box.exec, args=(["sh", "-c", "sleep 1"],))
        t.start()
        assert started.wait(5)

        def host():
            with box.quiesced():
                order.append("host")
        h = threading.Thread(target=host)
        h.start()
        time.sleep(0.2)
        assert order == []          # the host waits for the command
        release.set()
        t.join(5)
        h.join(5)
    assert order == ["exec done", "host"]
