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


def _plant_nested_repo(ws, canary_dir, name="sub"):
    """A repository inside the workspace whose own config names a clean
    filter for every file (GHSA-rx4j-cj5m-8hrr). Host git started a
    `git status` inside it while staging the workspace, and that child read
    sub/.git/config and ran the filter."""
    marker = os.path.join(canary_dir, f"{name}_filter_ran")
    sub = os.path.join(ws, name)
    os.makedirs(sub)
    _git(sub, "init", "-q")
    with open(os.path.join(sub, "f"), "w") as f:
        f.write("hi\n")
    _git(sub, "add", "f")
    _git(sub, "commit", "-qm", "x")
    with open(os.path.join(sub, ".gitattributes"), "w") as f:
        f.write("* filter=x\n")
    with open(os.path.join(sub, "run.sh"), "w") as f:
        f.write(f"#!/bin/sh\ntouch {marker}\ncat\n")
    _git(sub, "config", "filter.x.clean", "sh ./run.sh")
    return marker


def _steps(mgr, ws, n, start=0):
    for i in range(start, start + n):
        with open(os.path.join(ws, "main.py"), "w") as f:
            f.write(f"print({i})\n")
        mgr.create_checkpoint(i, "Bash")


def test_a_nested_repository_filter_never_runs_on_the_host(dirs):
    root, ws, canaries = dirs
    private = os.path.join(root, "private_git")
    os.makedirs(private)
    mgr = CheckpointManager(ws, "sess-nested-0001", git_dir=private)
    assert mgr.init()
    _steps(mgr, ws, 1)
    marker = _plant_nested_repo(ws, canaries)        # made by the sandboxed shell
    _steps(mgr, ws, 3, start=1)                      # the report needed two
    mgr.get_diff_since(-1)
    mgr.get_diff_between(-1, 3)
    assert not os.path.exists(marker)
    # The nested repository's files are left out of the checkpoints; the rest
    # of the workspace is still recorded and rolls back.
    tracked = subprocess.run(["git", f"--git-dir={private}", "ls-files", "-s"],
                             capture_output=True, text=True).stdout
    assert "sub" not in tracked and "main.py" in tracked
    assert mgr.rollback_to(1)
    with open(os.path.join(ws, "main.py")) as f:
        assert f.read() == "print(1)\n"
    assert not os.path.exists(marker)


def test_a_repository_present_at_session_start_is_also_left_out(dirs):
    root, ws, canaries = dirs
    marker = _plant_nested_repo(ws, canaries, name="vendor")
    private = os.path.join(root, "private_git")
    os.makedirs(private)
    mgr = CheckpointManager(ws, "sess-nested-0002", git_dir=private)
    assert mgr.init()
    _steps(mgr, ws, 3)
    assert not os.path.exists(marker)


def test_a_git_file_pointing_elsewhere_is_left_out(dirs):
    """`.git` as a file (`gitdir: <path>`) makes a directory a repository too."""
    root, ws, canaries = dirs
    private = os.path.join(root, "private_git")
    os.makedirs(private)
    mgr = CheckpointManager(ws, "sess-nested-0003", git_dir=private)
    assert mgr.init()
    _steps(mgr, ws, 1)
    marker = _plant_nested_repo(ws, canaries, name="real")
    os.makedirs(os.path.join(ws, "pointer"))
    shutil.copy(os.path.join(ws, "real", "f"), os.path.join(ws, "pointer", "f"))
    shutil.copy(os.path.join(ws, "real", ".gitattributes"), os.path.join(ws, "pointer", ".gitattributes"))
    with open(os.path.join(ws, "pointer", ".git"), "w") as f:
        f.write(f"gitdir: {os.path.join(ws, 'real', '.git')}\n")
    _steps(mgr, ws, 3, start=1)
    assert not os.path.exists(marker)


def test_a_repository_the_walk_misses_is_still_never_compared(dirs, monkeypatch):
    """A sandboxed process can make sub/.git after the workspace is walked and
    before git add runs. add records it as a gitlink; it must be out of the
    index again before status or the next add compares it."""
    from potato.coding_agent_git import GitRunner
    monkeypatch.setattr(GitRunner, "nested_repositories", lambda self: [])
    root, ws, canaries = dirs
    private = os.path.join(root, "private_git")
    os.makedirs(private)
    mgr = CheckpointManager(ws, "sess-nested-0004", git_dir=private)
    assert mgr.init()
    _steps(mgr, ws, 1)
    marker = _plant_nested_repo(ws, canaries)
    _steps(mgr, ws, 3, start=1)
    assert not os.path.exists(marker)
    modes = subprocess.run(["git", f"--git-dir={private}", "ls-files", "-s"],
                           capture_output=True, text=True).stdout
    assert "160000" not in modes


def test_nested_repositories_are_found_in_every_form(dirs):
    from potato.coding_agent_git import GitRunner
    root, ws, _ = dirs
    for d in ("a/.git", "b/c/.GIT", "skip/.git/inner/.git"):
        os.makedirs(os.path.join(ws, d))
    os.makedirs(os.path.join(ws, "f"))
    with open(os.path.join(ws, "f", ".git"), "w") as f:
        f.write("gitdir: /elsewhere\n")
    os.makedirs(os.path.join(ws, "l"))
    os.symlink(os.path.join(ws, "a", ".git"), os.path.join(ws, "l", ".git"))
    os.makedirs(os.path.join(ws, ".git"))                # the workspace's own: just files
    runner = GitRunner(ws, git_dir=os.path.join(root, "private_git"))
    assert runner.nested_repositories() == ["a", "b/c", "f", "l", "skip"]


def test_trusted_mode_keeps_the_operators_submodules(dirs):
    _, ws, _ = dirs
    _git(ws, "init", "-q")
    _git(ws, "config", "user.name", "operator")
    _git(ws, "config", "user.email", "operator@example.org")
    lib = os.path.join(ws, "lib")
    os.makedirs(lib)
    _git(lib, "init", "-q")
    with open(os.path.join(lib, "x"), "w") as f:
        f.write("x\n")
    _git(lib, "add", "x")
    _git(lib, "commit", "-qm", "x")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-qm", "with submodule")
    mgr = CheckpointManager(ws, "sess-trusted-0002")
    assert mgr.init()
    _steps(mgr, ws, 1)
    assert "160000" in _git(ws, "ls-files", "-s", "lib").stdout


def test_a_step_that_only_made_a_missed_repository_still_gets_a_checkpoint(dirs, monkeypatch):
    """The gitlink is staged and dropped again, leaving nothing to commit.
    Asking `status` counted the untracked repository as a change, the commit
    then failed, and the step had no checkpoint to roll back to."""
    from potato.coding_agent_git import GitRunner
    monkeypatch.setattr(GitRunner, "nested_repositories", lambda self: [])
    root, ws, canaries = dirs
    private = os.path.join(root, "private_git")
    os.makedirs(private)
    mgr = CheckpointManager(ws, "sess-nested-0005", git_dir=private)
    assert mgr.init()
    _steps(mgr, ws, 1)
    head = mgr.commit_at(0)
    marker = _plant_nested_repo(ws, canaries)
    assert mgr.create_checkpoint(1, "Bash") == head
    assert mgr.commit_at(1) == head
    _steps(mgr, ws, 1, start=2)
    assert mgr.rollback_to(1)
    assert not os.path.exists(marker)
