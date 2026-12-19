"""Host git for the live coding agent never runs what the workspace configures.

The checkpoint and branch managers run git on the host in the agent's
workspace. A workspace holding .git/config with `core.fsmonitor = <command>`,
or an executable hook, had the server run it at the next checkpoint; any
annotator could write those files through replay's edited actions. See
potato/coding_agent_git.py.
"""

import os
import shutil
import stat
import subprocess

import pytest

from potato.coding_agent_branch import BranchManager
from potato.coding_agent_checkpoint import CheckpointManager
from potato.sandbox.base import SandboxError, resolve_within
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def _plant(ws, canary_dir):
    """What an agent could write: an fsmonitor command and a pre-commit hook."""
    fsmon = os.path.join(canary_dir, "fsmonitor_ran")
    hook = os.path.join(canary_dir, "hook_ran")
    _git(ws, "config", "core.fsmonitor", f"touch {fsmon}; false")
    hook_path = os.path.join(ws, ".git", "hooks", "pre-commit")
    os.makedirs(os.path.dirname(hook_path), exist_ok=True)
    with open(hook_path, "w") as f:
        f.write(f"#!/bin/sh\ntouch {hook}\n")
    os.chmod(hook_path, os.stat(hook_path).st_mode | stat.S_IXUSR)
    return fsmon, hook


@pytest.fixture
def dirs():
    root = create_test_directory("coding_agent_git_hardening")
    ws = os.path.join(root, "ws")
    canaries = os.path.join(root, "canaries")
    os.makedirs(ws)
    os.makedirs(canaries)
    with open(os.path.join(ws, "main.py"), "w") as f:
        f.write("print('v1')\n")
    yield root, ws, canaries
    cleanup_test_directory(root)


def test_the_planted_config_is_live_for_plain_git(dirs):
    """The attack is real on this git: without the hardening it runs."""
    _, ws, canaries = dirs
    _git(ws, "init", "-q")
    fsmon, hook = _plant(ws, canaries)
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "x")
    assert os.path.exists(fsmon) or os.path.exists(hook)


def test_trusted_mode_runs_no_workspace_hooks_or_fsmonitor(dirs):
    _, ws, canaries = dirs
    _git(ws, "init", "-q")
    # Trusted mode commits as the repository's own identity, as it would in
    # an operator's checkout; CI runners have no global one.
    _git(ws, "config", "user.name", "operator")
    _git(ws, "config", "user.email", "operator@example.org")
    fsmon, hook = _plant(ws, canaries)
    mgr = CheckpointManager(ws, "sess-trusted-0001")
    assert mgr.init()
    with open(os.path.join(ws, "main.py"), "w") as f:
        f.write("print('v2')\n")
    assert mgr.create_checkpoint(0, "Write")
    mgr.get_diff_since(-1)
    assert not os.path.exists(fsmon)
    assert not os.path.exists(hook)
    mgr.cleanup()


def test_isolated_mode_keeps_the_repository_outside_the_workspace(dirs):
    root, ws, canaries = dirs
    # The agent made its own .git in the workspace before or during the session.
    _git(ws, "init", "-q")
    fsmon, hook = _plant(ws, canaries)
    private = os.path.join(root, "private_git")
    os.makedirs(private)
    mgr = CheckpointManager(ws, "sess-isolated-01", git_dir=private)
    assert mgr.init()
    with open(os.path.join(ws, "main.py"), "w") as f:
        f.write("print('v2')\n")
    assert mgr.create_checkpoint(0, "Write")
    assert not os.path.exists(fsmon) and not os.path.exists(hook)
    assert os.path.exists(os.path.join(private, "HEAD"))

    # Rollback works through the private repository.
    assert mgr.rollback_to(-1)
    with open(os.path.join(ws, "main.py")) as f:
        assert f.read() == "print('v1')\n"
    assert not os.path.exists(fsmon) and not os.path.exists(hook)

    mgr.cleanup()
    assert not os.path.exists(private)
    assert os.path.isdir(os.path.join(ws, ".git"))     # the agent's files stay


def test_branch_points_come_from_recorded_commits_not_messages(dirs):
    root, ws, _ = dirs
    private = os.path.join(root, "private_git")
    os.makedirs(private)
    mgr = CheckpointManager(ws, "sess-branch-0001", git_dir=private)
    assert mgr.init()
    with open(os.path.join(ws, "main.py"), "w") as f:
        f.write("print('step 0')\n")
    real = mgr.create_checkpoint(0, "Write")
    with open(os.path.join(ws, "decoy.py"), "w") as f:
        f.write("x\n")
    mgr.git.run("add", "-A")
    mgr.git.run("commit", "-q", "-m", "[potato] step=0 tool=Write decoy")
    branches = BranchManager("sess-branch-0001", ws, git=mgr.git,
                             commit_for_step=mgr.commit_at)
    branch = branches.create_branch("main", 0)
    assert mgr.git.run("rev-parse", branch.git_branch).strip() == real


@pytest.mark.parametrize("path", [".git/config", "src/.git/hooks/pre-commit",
                                  ".GIT/config", "a/../.git/HEAD"])
def test_tools_cannot_touch_git_files(dirs, path):
    _, ws, _ = dirs
    with pytest.raises(SandboxError):
        resolve_within(ws, path)


def test_a_link_to_git_is_refused(dirs):
    _, ws, _ = dirs
    os.makedirs(os.path.join(ws, ".git"))
    os.symlink(os.path.join(ws, ".git"), os.path.join(ws, "x"))
    with pytest.raises(SandboxError):
        resolve_within(ws, "x/config")
