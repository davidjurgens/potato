"""
Sandbox backend interface.

The live coding agent executes tool calls that annotators can edit freely, so
the boundary those tools run inside *is* the security control. This module
defines that boundary as an interface with one method that matters --
:meth:`SandboxBackend.exec` -- so the isolation strength becomes a
configuration choice rather than a branch in the tool executor.

See ``potato/sandbox/__init__.py`` for the ladder of available backends.
"""

import logging
import os
import threading
from abc import ABC, abstractmethod
from contextlib import contextmanager, nullcontext
from typing import Iterator, List, Optional

logger = logging.getLogger(__name__)


class SandboxError(Exception):
    """A sandbox could not be created, or a tool could not be run inside it.

    Deliberately fatal. A sandbox that cannot be established must never quietly
    degrade to a weaker one: the previous implementation logged a warning and
    fell back to no isolation at all, which meant an operator who asked for
    Docker got nothing and was never told.
    """


class ExecResult(object):
    """The outcome of running one command inside a sandbox."""

    __slots__ = ("returncode", "stdout", "stderr", "timed_out")

    def __init__(self, returncode, stdout="", stderr="", timed_out=False):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out

    def as_tool_output(self) -> str:
        """Render for the agent transcript, the way the tools reported before."""
        if self.timed_out:
            return "Error: Command timed out"
        output = self.stdout or ""
        if self.stderr:
            output += "\n" + self.stderr
        if self.returncode != 0:
            output += "\n[exit code: %s]" % self.returncode
        return output.strip() or "(no output)"


def resolve_within(workspace: str, path: str) -> str:
    """Resolve ``path`` against ``workspace`` and refuse anything that escapes.

    Every backend routes file access through here, including the ones that
    provide real isolation. That is not redundant: the same tool executor also
    runs under the ``trusted`` backend, where this check is the *only* thing
    standing between an edited tool call and the host filesystem.

    Absolute paths are rejected rather than honoured. The previous behaviour --
    ``os.path.join(workspace, p) if not os.path.isabs(p) else p`` -- made an
    absolute path escape the workspace by construction.

    ``realpath`` is applied to the result, so a symlink planted inside the
    workspace that points outside it is caught too.
    """
    if os.path.isabs(path):
        raise SandboxError(
            "Absolute paths are not permitted inside the sandbox: %r" % path
        )
    # The host runs git in the workspace for checkpoints (trusted mode) and
    # used to for every mode: a tool that could write .git/config or a hook
    # had the server run a command of its choosing. No tool reads or writes
    # git's own files.
    if any(part.lower() == ".git" for part in path.replace("\\", "/").split("/")):
        raise SandboxError("Paths inside .git are not permitted: %r" % path)

    workspace_real = os.path.realpath(workspace)
    candidate = os.path.realpath(os.path.join(workspace_real, path))

    if candidate != workspace_real and not candidate.startswith(
        workspace_real + os.sep
    ):
        raise SandboxError(
            "Path %r resolves outside the sandbox workspace" % path
        )
    if any(part.lower() == ".git"
           for part in os.path.relpath(candidate, workspace_real).split(os.sep)):
        raise SandboxError("Paths inside .git are not permitted: %r" % path)
    return candidate


#: The most a tool reads from one file. The read happens on the host, outside
#: any memory limit a container has, so a sparse 100 GB file in the workspace
#: is refused rather than read into the server's memory.
MAX_FILE_BYTES = 10 * 1024 * 1024


def open_beneath(workspace: str, path: str, flags: int, create_dirs: bool = False,
                 mode: int = 0o644) -> int:
    """Open ``path`` inside ``workspace`` without following any symlink, and
    return the descriptor of a regular file.

    :func:`resolve_within` checks a path, but a separate ``open()`` resolves it
    again: a sandbox whose processes run while the server reads or writes
    could swap a directory for a symlink in between and reach any host file.
    Here every component is opened relative to its parent's descriptor with
    ``O_NOFOLLOW``, so what is opened is what was checked. A FIFO, socket or
    device is refused (opening a FIFO blocked the server forever).
    """
    resolve_within(workspace, path)        # absolute, "..", .git: refused here
    parts = [p for p in os.path.normpath(path).replace("\\", "/").split("/")
             if p not in ("", ".")]
    if not parts or ".." in parts:
        raise SandboxError("Not a file inside the sandbox workspace: %r" % path)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if os.open not in os.supports_dir_fd or not nofollow:
        # No descriptor-relative opens on this platform: the checked path,
        # looked at before it is opened.
        import stat as _stat
        target = resolve_within(workspace, path)
        try:
            existing = os.lstat(target)
        except FileNotFoundError:
            existing = None
        if existing is not None and not _stat.S_ISREG(existing.st_mode):
            raise SandboxError("%r is not a regular file" % path)
        fd = os.open(target, flags | getattr(os, "O_NONBLOCK", 0), mode)
    else:
        directory = getattr(os, "O_DIRECTORY", 0)
        dfd = os.open(os.path.realpath(workspace), os.O_RDONLY | directory)
        try:
            for part in parts[:-1]:
                if create_dirs:
                    try:
                        os.mkdir(part, 0o755, dir_fd=dfd)
                    except FileExistsError:
                        pass
                try:
                    nfd = os.open(part, os.O_RDONLY | directory | nofollow, dir_fd=dfd)
                except OSError as exc:
                    raise SandboxError("Cannot open %r inside the sandbox: %s" % (path, exc))
                os.close(dfd)
                dfd = nfd
            # Look before opening: opening a device node can have effects of
            # its own, so anything existing that is not a regular file is
            # refused unopened.
            import stat as _stat
            try:
                existing = os.stat(parts[-1], dir_fd=dfd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None and not _stat.S_ISREG(existing.st_mode):
                raise SandboxError("%r is not a regular file" % path)
            try:
                fd = os.open(parts[-1], flags | nofollow | getattr(os, "O_NONBLOCK", 0),
                             mode, dir_fd=dfd)
            except OSError as exc:
                if isinstance(exc, FileNotFoundError):
                    raise
                raise SandboxError("Cannot open %r inside the sandbox: %s" % (path, exc))
        finally:
            os.close(dfd)
    import stat
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise SandboxError("%r is not a regular file" % path)
    # Back to blocking I/O for the file itself.
    try:
        os.set_blocking(fd, True)
    except (AttributeError, OSError):
        pass
    return fd


_LOCK_INIT = threading.Lock()


class SandboxBackend(ABC):
    """One rung of the isolation ladder.

    Subclasses own process execution. File reads and writes are concrete here
    because they are identical across backends: every backend's workspace is a
    real host directory (containers bind-mount it), so once
    :func:`resolve_within` has contained the path there is nothing per-backend
    left to do. Keeping them here also means the checkpoint and branch managers,
    which run git against the workspace on the host, work unchanged under every
    backend.
    """

    #: Human-readable name used in logs, errors and the admin dashboard.
    name = "base"

    #: False only for the trusted backend. Consulted when deciding whether to
    #: demand an explicit acknowledgement and when warning at startup.
    is_isolated = True

    def __init__(self, workspace: str):
        self._workspace = os.path.abspath(workspace)
        self._session_id = None  # type: Optional[str]

    @property
    def workspace(self) -> str:
        """Host path the agent works in. Valid after :meth:`create`."""
        return self._workspace

    @classmethod
    def preflight(cls, settings) -> Optional[str]:
        """Why this backend is unusable on this host, or None when it is fine.

        Called at server startup rather than at first tool call, so a
        misconfigured host fails before an annotator is halfway through a task.
        """
        return None

    @abstractmethod
    def create(self, session_id: str) -> str:
        """Establish the sandbox. Returns the workspace path."""

    @abstractmethod
    def exec(self, argv: List[str], cwd: Optional[str] = None,
             timeout: int = 60) -> ExecResult:
        """Run ``argv`` inside the boundary.

        ``argv`` is a list, never a shell string. The ``Bash`` tool passes
        ``["/bin/sh", "-c", command]`` -- a shell *inside* the sandbox is the
        tool's whole purpose, and in a network-less, read-only, unprivileged
        container it is the contained case. What must not survive is a shell on
        the host.
        """

    @abstractmethod
    def cleanup(self) -> None:
        """Tear the sandbox down. Must tolerate being called twice."""

    @property
    def _quiet_lock(self) -> "threading.RLock":
        """Held by :meth:`exec` and by :meth:`quiesced`, so the host never
        works on the workspace while a tool command is running. Made on first
        use, so a backend built without ``__init__`` has one too."""
        lock = self.__dict__.get("_quiet_lock_obj")
        if lock is None:
            with _LOCK_INIT:
                lock = self.__dict__.setdefault("_quiet_lock_obj", threading.RLock())
        return lock

    @contextmanager
    def quiesced(self) -> Iterator[None]:
        """Nothing in the sandbox runs while the host works on the workspace.

        The checkpoint and branch managers run host git over the workspace:
        ``git add`` reads every file the agent wrote, and ``reset --hard`` and
        ``checkout`` write files back. git checks a path with ``lstat`` and
        then opens it, so a sandboxed process that swaps a file for a symlink
        between the two has the host read the link's target (any file the
        server can read, such as the admin key) into a checkpoint whose diff
        the annotator is shown, or write through it. Holding this stops that:
        no tool command starts until the host is done (``exec`` takes the same
        lock), and :meth:`_frozen` stops any process a command left running.
        """
        with self._quiet_lock:
            with self._frozen():
                yield

    def _frozen(self):
        """Stop the sandbox's leftover processes for the duration.

        The default does nothing, which is right for a backend whose
        processes all end with the command that started them.
        """
        return nullcontext()

    # --- File access, uniform across backends ---

    def read_file(self, path: str) -> str:
        fd = open_beneath(self._workspace, path, os.O_RDONLY)
        with os.fdopen(fd, "rb") as f:
            data = f.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise SandboxError("%r is larger than %d bytes" % (path, MAX_FILE_BYTES))
        return data.decode("utf-8", errors="replace")

    def write_file(self, path: str, content: str) -> None:
        fd = open_beneath(self._workspace, path,
                          os.O_WRONLY | os.O_CREAT | os.O_TRUNC, create_dirs=True)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)

    def describe(self) -> str:
        """One line for the startup banner and the admin dashboard."""
        return self.name
