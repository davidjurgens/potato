"""The live coding agent's file tools run on the host against the workspace a
sandboxed process can change at the same time.

- read_file/write_file checked a path, then opened it again: a symlink swapped
  in between reached any host file. open_beneath opens each component
  relative to its parent with O_NOFOLLOW.
- A FIFO blocked the server forever; a sparse huge file was read whole.
- Glob followed symlinked directories (two links to "." made "**"
  exponential) and "/**" walked the host.
"""

import os
import time

import pytest

from potato.coding_agent_backend import MAX_GLOB_ENTRIES, glob_workspace
from potato.sandbox import base as sandbox_base
from potato.sandbox.base import MAX_FILE_BYTES, SandboxError, open_beneath
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


@pytest.fixture
def ws():
    root = create_test_directory("sandbox_host_file_ops")
    workspace = os.path.join(root, "ws")
    outside = os.path.join(root, "outside")
    os.makedirs(os.path.join(workspace, "src"))
    os.makedirs(outside)
    with open(os.path.join(outside, "secret.txt"), "w") as f:
        f.write("SECRET")
    with open(os.path.join(workspace, "src", "a.py"), "w") as f:
        f.write("print(1)\n")
    yield workspace, outside
    cleanup_test_directory(root)


class _Box(sandbox_base.SandboxBackend):
    name = "test"
    is_isolated = True

    def __init__(self, workspace):
        self._workspace = workspace

    def create(self, session_id):
        return self._workspace

    def exec(self, *a, **k):
        raise NotImplementedError

    def cleanup(self):
        pass


@pytest.mark.skipif(os.open not in os.supports_dir_fd, reason="no dir_fd opens")
def test_a_link_swapped_in_after_the_check_is_not_followed(ws, monkeypatch):
    workspace, outside = ws
    os.rename(os.path.join(workspace, "src"), os.path.join(workspace, "src_real"))
    os.symlink(outside, os.path.join(workspace, "src"))
    # The check has already passed when the swap happens.
    monkeypatch.setattr(sandbox_base, "resolve_within", lambda w, p: os.path.join(w, p))
    with pytest.raises(SandboxError):
        open_beneath(workspace, "src/secret.txt", os.O_RDONLY)
    with pytest.raises(SandboxError):
        open_beneath(workspace, "src/new.txt", os.O_WRONLY | os.O_CREAT, create_dirs=True)
    assert not os.path.exists(os.path.join(outside, "new.txt"))


def test_a_final_symlink_is_not_followed(ws, monkeypatch):
    workspace, outside = ws
    os.symlink(os.path.join(outside, "secret.txt"), os.path.join(workspace, "link.txt"))
    monkeypatch.setattr(sandbox_base, "resolve_within", lambda w, p: os.path.join(w, p))
    with pytest.raises((SandboxError, OSError)):
        open_beneath(workspace, "link.txt", os.O_RDONLY)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs")
def test_a_fifo_neither_hangs_a_read_nor_a_write(ws):
    workspace, _ = ws
    os.mkfifo(os.path.join(workspace, "pipe"))
    box = _Box(workspace)
    started = time.monotonic()
    with pytest.raises(SandboxError):
        box.read_file("pipe")
    with pytest.raises(SandboxError):
        box.write_file("pipe", "x")
    assert time.monotonic() - started < 5


def test_a_huge_file_is_refused_not_read(ws):
    workspace, _ = ws
    with open(os.path.join(workspace, "big.bin"), "wb") as f:
        f.truncate(MAX_FILE_BYTES + 1)            # sparse: no disk used
    with pytest.raises(SandboxError):
        _Box(workspace).read_file("big.bin")


def test_reads_and_writes_still_work(ws):
    workspace, _ = ws
    box = _Box(workspace)
    box.write_file("new/dir/b.py", "x = 2\n")
    assert box.read_file("new/dir/b.py") == "x = 2\n"
    assert box.read_file("src/a.py") == "print(1)\n"


def test_glob_follows_no_links_and_stays_in_the_workspace(ws):
    workspace, outside = ws
    os.symlink(".", os.path.join(workspace, "loop_a"))
    os.symlink(".", os.path.join(workspace, "loop_b"))
    os.symlink(outside, os.path.join(workspace, "out"))
    os.makedirs(os.path.join(workspace, ".git"))
    with open(os.path.join(workspace, ".git", "config.py"), "w") as f:
        f.write("")
    started = time.monotonic()
    hits = glob_workspace(workspace, "**/*.py")
    assert time.monotonic() - started < 5
    assert hits == ["src/a.py"]
    assert glob_workspace(workspace, "**/secret.txt") == []
    for bad in ("/**", "../**", "src/../../**"):
        with pytest.raises(SandboxError):
            glob_workspace(workspace, bad)


def test_glob_stops_after_its_entry_cap(ws, monkeypatch):
    workspace, _ = ws
    import potato.coding_agent_backend as backend
    monkeypatch.setattr(backend, "MAX_GLOB_ENTRIES", 5)
    for i in range(20):
        with open(os.path.join(workspace, f"f{i}.txt"), "w") as f:
            f.write("")
    assert len(glob_workspace(workspace, "*.txt")) <= 5


def test_command_output_is_capped_and_a_timeout_still_kills():
    import subprocess
    import sys
    from potato.server_utils.container_utils import run_capped
    flood = [sys.executable, "-c", "import sys; sys.stdout.write('x' * 5_000_000); "
             "sys.stderr.write('e' * 5_000_000)"]
    result = run_capped(flood, timeout=30, max_bytes=1000)
    assert result.returncode == 0
    assert len(result.stdout) == 1000 and len(result.stderr) == 1000
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_capped([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1)
    assert time.monotonic() - started < 10


def test_a_timed_out_container_command_is_stopped_in_the_container(monkeypatch):
    from potato.sandbox import container as container_mod
    from potato.server_utils.container_utils import ContainerError
    calls = []

    def fake_run(cli, args, check=True, timeout=120):
        calls.append(args)
        if args[:1] == ["exec"] and container_mod.STOP_SCRIPT not in args:
            raise ContainerError("docker command timed out after 1s: exec")
        return None

    monkeypatch.setattr(container_mod, "run_cli", fake_run)
    box = container_mod.ContainerBackend.__new__(container_mod.ContainerBackend)
    box._created, box._container, box._workspace = True, "potato-agent-x", "/w"
    box._settings = type("S", (), {"container_cli": "docker"})()
    result = box.exec(["sh", "-c", "while true; do :; done"], timeout=1)
    assert result.timed_out
    assert calls[-1] == ["exec", "potato-agent-x", "sh", "-c", container_mod.STOP_SCRIPT]


@pytest.mark.parametrize("user", ["0", "0:0", "root", "root:root"])
def test_the_container_sandbox_never_runs_as_root(user):
    from potato.sandbox.settings import SandboxSettings
    settings = SandboxSettings.__new__(SandboxSettings)
    settings.mode, settings.acknowledged = "container", False
    settings.sandbox_network, settings.sandbox_user = "none", user
    with pytest.raises(SandboxError, match="root"):
        settings.validate()


def test_glob_patterns_cannot_backtrack_the_server_to_a_halt(ws):
    """A whole-path regex backtracked exponentially on "*a*a*...*ab" against a
    long name, holding the GIL for every request on the server."""
    workspace, _ = ws
    with open(os.path.join(workspace, "a" * 200), "w") as f:
        f.write("")
    started = time.monotonic()
    assert glob_workspace(workspace, "*a*a*a*a*a*a*a*a*ab") == []
    assert time.monotonic() - started < 2


def test_glob_semantics(ws):
    workspace, _ = ws
    os.makedirs(os.path.join(workspace, "src", "pkg"))
    for rel in ("src/pkg/b.py", "top.py", "src/c.txt"):
        with open(os.path.join(workspace, rel), "w") as f:
            f.write("")
    assert glob_workspace(workspace, "**/*.py") == ["src/a.py", "src/pkg/b.py", "top.py"]
    assert glob_workspace(workspace, "src/*.py") == ["src/a.py"]
    assert glob_workspace(workspace, "src/**/b.py") == ["src/pkg/b.py"]
    assert glob_workspace(workspace, "[st]*") == ["src", "top.py"]


@pytest.mark.skipif(os.open not in os.supports_dir_fd, reason="no dir_fd opens")
def test_a_non_regular_file_is_refused_before_it_is_opened(ws, monkeypatch):
    if not hasattr(os, "mkfifo"):
        pytest.skip("no FIFOs")
    workspace, _ = ws
    os.mkfifo(os.path.join(workspace, "node"))
    opened = []
    real_open = os.open

    def spy(path, *a, **k):
        opened.append(path)
        return real_open(path, *a, **k)
    monkeypatch.setattr(os, "open", spy)
    # Keep the descriptor-relative branch: the spy stands in for os.open.
    monkeypatch.setattr(os, "supports_dir_fd", set(os.supports_dir_fd) | {spy})
    with pytest.raises(SandboxError):
        open_beneath(workspace, "node", os.O_RDONLY)
    assert not any(str(p).endswith("node") for p in opened)


def test_glob_matching_does_not_recurse_per_directory():
    """Recursing once per path component raised RecursionError at ~1000
    directories, which an agent can create on Linux."""
    from potato.coding_agent_backend import _glob_matcher
    deep = "/".join(["d"] * 5000) + "/z.py"
    assert _glob_matcher("**/z.py")(deep)
    assert _glob_matcher("**/**/*.py")(deep)
    assert not _glob_matcher("**/y.py")(deep)


def test_a_glob_cut_short_says_so(ws, monkeypatch):
    """A capped walk returned a partial list that looked complete."""
    workspace, _ = ws
    import potato.coding_agent_backend as backend
    monkeypatch.setattr(backend, "MAX_GLOB_ENTRIES", 5)
    for i in range(20):
        with open(os.path.join(workspace, f"f{i}.txt"), "w") as f:
            f.write("")
    notes = []
    glob_workspace(workspace, "*.txt", notes=notes)
    assert notes and "narrow the pattern" in notes[0]
    full = []
    glob_workspace(workspace, "src/*.py", notes=full)
    assert full == [] or "narrow" in full[0]
