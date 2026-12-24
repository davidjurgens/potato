"""
Container sandbox backend.

Drives the ``docker`` or ``podman`` CLI directly. One implementation covers
both, plus every drop-in container runtime: gVisor (``runtime: runsc``) and Kata
(``runtime: kata``) install as alternative runtimes, so upgrading from namespace
isolation to a userspace kernel or a hardware VM is a config key here rather
than new code.
"""

import logging
import os
import shutil
from contextlib import contextmanager
from typing import Iterator, List, Optional

from potato.server_utils.container_utils import (
    ContainerError,
    remove_container,
    list_containers_with_prefix,
    run as run_cli,
    unavailable_reason,
)
from .base import ExecResult, SandboxBackend, SandboxError

#: Stops every process in the container but its init. Exits 0 when there was
#: nothing to stop, which a bare ``kill`` does not.
STOP_SCRIPT = "kill -9 -1 2>/dev/null; exit 0"

logger = logging.getLogger(__name__)

CONTAINER_PREFIX = "potato-agent-"
MOUNT_POINT = "/workspace"

# Directories never worth copying into a sandbox: `.git` because the checkpoint
# manager runs `git init` itself and a fresh history keeps the agent's commits
# off the real repo, the rest because they are large and reconstructible.
COPY_IGNORE = (".git", "node_modules", "__pycache__", ".venv", "venv",
               ".mypy_cache", ".pytest_cache",
               # Potato's own runtime state, if a working directory ever holds
               # any: the admin key, databases, MCP tokens, other sessions'
               # sandboxes and recordings (GHSA-5hhj-jc99-47w9). The real
               # guard is settings.working_dir_problem, which refuses such a
               # working directory; this keeps a copy clean regardless.
               "annotation_output", ".potato", "*.sqlite", "*.sqlite-shm",
               "*.sqlite-wal", "admin_api_key.txt", ".mcp_state_key",
               "mcp_tokens.json", "mcp_audit.jsonl", "session_revocations.json",
               ".potato-sandboxes", "live_sessions", "live_coding_sessions", "recordings")


def copy_ignore(base_dir: str):
    """The ``ignore`` callable for copying ``base_dir`` into a workspace:
    COPY_IGNORE, plus every symbolic link that resolves outside ``base_dir``.

    The copy follows links (``symlinks=False``: a link to a file inside the
    project becomes a plain copy), so a link such as ``README ->
    ../admin_api_key.txt`` would carry the file it points at into the sandbox,
    past working_dir_problem, which checks only the directory itself.
    """
    import os
    patterns = shutil.ignore_patterns(*COPY_IGNORE)
    root = os.path.realpath(base_dir)

    def ignore(directory, names):
        skipped = set(patterns(directory, names))
        for name in names:
            path = os.path.join(directory, name)
            if name in skipped or not os.path.islink(path):
                continue
            target = os.path.realpath(path)
            if target != root and not target.startswith(root.rstrip(os.sep) + os.sep):
                logger.warning("Not copying %s into the sandbox: it links outside the "
                               "working directory", os.path.relpath(path, base_dir))
                skipped.add(name)
        return skipped
    return ignore


class ContainerBackend(SandboxBackend):
    """Runs agent tools inside a per-session container.

    The workspace is a *copy* of the configured working directory, bind-mounted
    into the container. Copying rather than mounting the live directory is
    deliberate: a previous provider mounted the real task directory and its
    cleanup deleted annotations.
    """

    name = "container"
    is_isolated = True

    def __init__(self, base_dir: str, settings):
        super().__init__(base_dir)
        self._base_dir = os.path.abspath(base_dir)
        self._settings = settings
        self._container = None  # type: Optional[str]
        self._created = False
        self._owns_workspace = False

    @classmethod
    def preflight(cls, settings) -> Optional[str]:
        reason = unavailable_reason(settings.container_cli)
        if reason:
            return (
                "%s. The live coding agent runs annotator-editable tool calls, "
                "so it needs a sandbox. Install it, switch to "
                "`container_cli: podman`, use `sandbox_mode: bubblewrap` on "
                "Linux, or -- only on a host you trust -- set "
                "`sandbox_mode: trusted` with "
                "`acknowledge_untrusted_code_execution: true`." % reason
            )
        return None

    # --- Lifecycle ---

    def create(self, session_id: str) -> str:
        self._session_id = session_id
        cli = self._settings.container_cli

        reason = unavailable_reason(cli)
        if reason:
            # Never degrade to a weaker backend. An operator who configured a
            # container sandbox and silently got none is the exact defect this
            # module replaces.
            raise SandboxError(
                "Cannot start a container sandbox: %s" % reason
            )

        self._workspace = self._prepare_workspace(session_id)
        self._container = CONTAINER_PREFIX + session_id[:12]

        # A leftover container from a previous crash would block the name.
        remove_container(cli, self._container)

        try:
            run_cli(cli, self._run_args(), timeout=180)
        except ContainerError as e:
            shutil.rmtree(self._workspace, ignore_errors=True)
            raise SandboxError("Failed to start container sandbox: %s" % e)

        self._created = True
        logger.info(
            "Container sandbox %s started (%s, runtime=%s, image=%s)",
            self._container, cli, self._settings.container_runtime or "default",
            self._settings.sandbox_image,
        )
        return self._workspace

    def _prepare_workspace(self, session_id: str) -> str:
        """Copy the working directory to a per-session sandbox directory."""
        root = self._settings.resolve_sandbox_root(self._base_dir)
        workspace = os.path.join(root, session_id[:12])

        if os.path.exists(workspace):
            shutil.rmtree(workspace, ignore_errors=True)
        os.makedirs(root, exist_ok=True)

        try:
            shutil.copytree(
                self._base_dir, workspace,
                ignore=copy_ignore(self._base_dir),
                symlinks=False,
            )
        except OSError as e:
            raise SandboxError(
                "Failed to prepare sandbox workspace at %s: %s" % (workspace, e)
            )
        self._owns_workspace = True
        return workspace

    def _run_args(self) -> List[str]:
        s = self._settings
        args = ["run", "-d", "--name", self._container]

        if s.container_runtime:
            args += ["--runtime=%s" % s.container_runtime]

        args += [
            "--network", s.sandbox_network,
            "--read-only",
            "--user", s.sandbox_user,
            "--pids-limit", str(s.sandbox_pids_limit),
            "--memory", s.sandbox_memory,
            "--cpus", str(s.sandbox_cpus),
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            # The rootfs is read-only, so the agent needs somewhere to write
            # scratch files. noexec stops it being used to stage a binary.
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "-v", "%s:%s:rw" % (self._workspace, MOUNT_POINT),
            "-w", MOUNT_POINT,
            s.sandbox_image,
            # Idle process: tools arrive later via `exec`, so the container has
            # to outlive its entrypoint.
            "sleep", "infinity",
        ]
        return args

    def cleanup(self) -> None:
        if self._container and self._created:
            try:
                remove_container(self._settings.container_cli, self._container)
                logger.info("Removed container sandbox %s", self._container)
            except ContainerError as e:
                logger.warning("Failed to remove container %s: %s",
                               self._container, e)
        self._created = False

        # Only ever delete a workspace this backend created. `_owns_workspace`
        # is set once the copy succeeds, and the realpath comparison is a second
        # guard: a provider elsewhere in this codebase once rmtree'd what turned
        # out to be the live task directory.
        if self._owns_workspace and os.path.realpath(
                self._workspace) != os.path.realpath(self._base_dir):
            shutil.rmtree(self._workspace, ignore_errors=True)
            self._owns_workspace = False

    # --- Execution ---

    def exec(self, argv: List[str], cwd: Optional[str] = None,
             timeout: int = 60) -> ExecResult:
        if not self._created or not self._container:
            raise SandboxError("Container sandbox is not running")

        workdir = self._container_path(cwd) if cwd else MOUNT_POINT
        args = ["exec", "-w", workdir, self._container] + list(argv)

        with self._quiet_lock:
            try:
                result = run_cli(self._settings.container_cli, args,
                                 check=False, timeout=timeout)
            except ContainerError as e:
                if "timed out" in str(e):
                    # The timeout ended the CLI, not the command: it kept
                    # running in the container, into later steps.
                    try:
                        self._stop_processes()
                    except ContainerError:
                        logger.warning("Could not stop the timed-out command in %s",
                                       self._container)
                    return ExecResult(124, timed_out=True)
                raise SandboxError("Sandbox exec failed: %s" % e)

        return ExecResult(result.returncode, result.stdout or "",
                          result.stderr or "")

    def _stop_processes(self, check: bool = False) -> None:
        """Kill every process in the container but its init (``sleep
        infinity``). Runs as the sandbox user, which owns all of them.
        ``kill`` fails when there is nothing to kill, so the script itself
        always exits 0: with ``check`` a non-zero exit means the exec failed."""
        run_cli(self._settings.container_cli,
                ["exec", self._container, "sh", "-c", STOP_SCRIPT],
                check=check, timeout=15)

    @contextmanager
    def _frozen(self) -> Iterator[None]:
        """Pause the container while the host works on its workspace.

        A command can leave a process running (``cmd &``), and it keeps
        running between tool calls, so it could swap files while host git
        reads them (see :meth:`SandboxBackend.quiesced`). ``pause`` freezes
        every process in the container. Where the runtime cannot pause (some
        rootless setups), the leftover processes are killed instead, as a
        timed-out command's are; if neither works, the host operation is
        refused rather than run against a live sandbox.
        """
        if not (self._created and self._container):
            yield
            return
        cli = self._settings.container_cli
        paused = False
        try:
            run_cli(cli, ["pause", self._container], timeout=30)
            paused = True
        except ContainerError as e:
            if not getattr(self, "_pause_warned", False):
                self._pause_warned = True
                logger.warning(
                    "Could not pause %s (%s). Its background processes are stopped "
                    "before each checkpoint instead, so a server the agent started "
                    "with `&` does not survive a step.", self._container, e)
            try:
                # A pause that timed out may still have taken effect, and a
                # paused container runs no exec.
                run_cli(cli, ["unpause", self._container], check=False, timeout=30)
                self._stop_processes(check=True)
            except ContainerError as e2:
                raise SandboxError("Cannot stop the sandbox's processes before "
                                   "touching its workspace: %s" % e2)
        try:
            yield
        finally:
            if paused:
                try:
                    run_cli(cli, ["unpause", self._container], timeout=30)
                except ContainerError as e:
                    logger.error("Could not unpause %s: %s", self._container, e)

    def _container_path(self, host_path: str) -> str:
        """Translate a host workspace path to its path inside the container."""
        real = os.path.realpath(host_path)
        root = os.path.realpath(self._workspace)
        if real == root:
            return MOUNT_POINT
        if not real.startswith(root + os.sep):
            raise SandboxError(
                "Path %r is outside the sandbox workspace" % host_path
            )
        return MOUNT_POINT + "/" + os.path.relpath(real, root).replace(os.sep, "/")

    def describe(self) -> str:
        s = self._settings
        return "container (%s, runtime=%s, image=%s, network=%s)" % (
            s.container_cli, s.container_runtime or "default",
            s.sandbox_image, s.sandbox_network,
        )


def sweep_orphaned_containers(cli: str = "docker") -> int:
    """Remove sandbox containers left behind by a previous crash.

    Called once at startup. Without it a Potato process that dies mid-session
    leaks one container per session, with nothing left running to clean up.
    """
    try:
        names = list_containers_with_prefix(cli, CONTAINER_PREFIX)
    except ContainerError:
        return 0
    for name in names:
        try:
            remove_container(cli, name)
            logger.info("Swept orphaned sandbox container %s", name)
        except ContainerError:
            pass
    return len(names)
