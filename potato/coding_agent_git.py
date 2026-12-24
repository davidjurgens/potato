"""
How the live coding agent's checkpoint and branch managers run git on the host.

They run git in the agent's workspace, and the workspace is exactly what the
agent changes: its Write and Edit tools write files there, and in the
container and bubblewrap sandboxes its shell commands do too. git reads its
configuration, hooks and attributes from the repository it works in, so a
workspace that held ``.git/config`` with ``core.fsmonitor = <command>`` (or a
hook, or a filter driver) had the server run that command on the host at the
next checkpoint. Any annotator could arrange that through replay's edited
actions.

Two defences, both applied by :class:`GitRunner`:

- **A private repository.** For an isolated sandbox the checkpoint repository
  lives in a directory of its own outside the workspace (``--git-dir`` with
  ``--work-tree``), so nothing the agent writes is ever read as git
  configuration. A ``.git`` the agent makes in the workspace is just files.
- **Overrides on every call.** ``-c`` settings outrank every config file and
  are passed on to any git process git starts, so hooks, fsmonitor,
  submodule recursion and external diff tools are off even where a config
  file asks for them. For the private repository, system and global config
  are not read either, and commits carry a fixed identity.

What each defence covers: the private repository covers the workspace's own
configuration, filter drivers and attributes included. It does not cover a
repository *inside* the workspace (``<workspace>/sub/.git``): once one was
staged, it sat in the index as a submodule entry (a gitlink), and the next
``git add -A`` or ``git status`` started a git process inside it to see
whether it had changed. That process read ``sub/.git/config`` and ran any
clean filter it named, on the host, whatever ``-c`` values were passed
(filter names are free). So :meth:`GitRunner.stage_all` keeps every nested
repository out of the checkpoints: none of its paths, and no gitlink, is ever
in the index when git compares the index with the work tree. The overrides cover hooks, fsmonitor, submodules and external
diff programs in every mode; a filter driver defined in the workspace's own
config still runs in ``trusted`` mode, where the agent's shell runs on the
host anyway.

Neither defence covers a workspace that changes *while* git works on it. git
checks a path with ``lstat`` and then opens it, so a process left running in
the sandbox that swapped a file for a symlink in between had ``git add`` store
the link's target, any host file the server could read, as that file's
content, and the step's diff showed it to the annotator. So every host git
call runs inside the sandbox's ``quiesced()`` (passed in as ``hold``): no tool
command runs and no leftover process moves until git is done.
"""

from __future__ import annotations

import os
import subprocess
import threading
from contextlib import contextmanager
from typing import Callable, ContextManager, Dict, Iterator, List, Optional

#: Applied to every host git call, in every sandbox mode.
HARDENING = (
    f"core.hooksPath={os.devnull}",
    "core.fsmonitor=false",
    "core.pager=cat",
    "core.sshCommand=false",
    "submodule.recurse=false",
    "diff.ignoreSubmodules=all",
    "status.submoduleSummary=false",
    "protocol.allow=never",
)

#: Added for a private repository: nothing outside it shapes what git does.
PRIVATE = (
    f"core.attributesFile={os.devnull}",
    f"core.excludesFile={os.devnull}",
    "user.name=potato",
    "user.email=potato@localhost",
    "commit.gpgSign=false",
    "init.defaultBranch=master",
)

#: Flags for commands that print file content, so no textconv or external
#: diff program named by the repository runs.
NO_PROGRAMS = ("--no-ext-diff", "--no-textconv")


class GitRunner:
    """Runs git for one workspace.

    ``git_dir`` set: the private repository for an isolated sandbox.
    ``git_dir`` None: git in the workspace itself (the ``trusted`` backend,
    which may be the operator's own repository and offers no isolation).
    """

    def __init__(self, work_tree: str, git_dir: Optional[str] = None,
                 hold: Optional[Callable[[], ContextManager]] = None):
        """``hold``: the sandbox's ``quiesced``, entered around git's work
        on the workspace so nothing in the sandbox changes it meanwhile."""
        self.work_tree = os.path.abspath(work_tree)
        self.git_dir = os.path.abspath(git_dir) if git_dir else None
        self._hold = hold
        self._hold_lock = threading.RLock()
        self._hold_depth = 0

    @contextmanager
    def held(self) -> Iterator[None]:
        """The sandbox stays still for the whole block. Re-entrant, so a
        checkpoint that runs several git commands pauses the sandbox once."""
        with self._hold_lock:
            if self._hold is None or self._hold_depth:
                self._hold_depth += 1
                try:
                    yield
                finally:
                    self._hold_depth -= 1
                return
            with self._hold():
                self._hold_depth += 1
                try:
                    yield
                finally:
                    self._hold_depth -= 1

    @property
    def private(self) -> bool:
        return self.git_dir is not None

    def command(self, *args: str) -> List[str]:
        cmd = ["git"]
        for setting in HARDENING + (PRIVATE if self.private else ()):
            cmd += ["-c", setting]
        if self.private:
            cmd += [f"--git-dir={self.git_dir}", f"--work-tree={self.work_tree}"]
        return cmd + list(args)

    def env(self) -> Dict[str, str]:
        # Inherited GIT_* variables (GIT_DIR, GIT_WORK_TREE, GIT_CONFIG_*)
        # would point git somewhere else.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        if self.private:
            env["GIT_CONFIG_NOSYSTEM"] = "1"
            env["GIT_CONFIG_GLOBAL"] = os.devnull
            env["GIT_ATTR_NOSYSTEM"] = "1"
        return env

    def run(self, *args: str, timeout: int = 30, input: Optional[str] = None) -> str:
        cmd = self.command(*args)
        with self.held():
            result = subprocess.run(cmd, cwd=self.work_tree, env=self.env(), input=input,
                                    capture_output=True, text=True, timeout=timeout)
        if result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode, ["git"] + list(args),
                output=result.stdout, stderr=result.stderr)
        return result.stdout

    # -- staging ---------------------------------------------------------

    def nested_repositories(self) -> List[str]:
        """Directories under the work tree (not the work tree itself) that
        hold an entry named ``.git`` of any kind: a directory, a ``gitdir:``
        file or a link. Case is ignored, as git ignores it on macOS and
        Windows. Links are not followed. Paths are relative, with ``/``."""
        found: List[str] = []
        for dirpath, dirnames, filenames in os.walk(self.work_tree):
            names = dirnames + filenames
            if dirpath != self.work_tree and any(n.lower() == ".git" for n in names):
                found.append(os.path.relpath(dirpath, self.work_tree).replace(os.sep, "/"))
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if d.lower() != ".git"]
        return sorted(found)

    def _drop_from_index(self, nested: List[str]) -> None:
        """Take gitlinks, and anything under a nested repository, out of the
        index. Reads and writes the index only; nothing is started inside a
        nested repository."""
        listing = self.run("ls-files", "-s", "-z")
        doomed = []
        for entry in listing.split("\0"):
            if not entry:
                continue
            meta, path = entry.split("\t", 1)
            if meta.split(" ", 1)[0] == "160000" or any(
                    path == n or path.startswith(n + "/") for n in nested):
                doomed.append(path)
        if doomed:
            self.run("update-index", "-z", "--force-remove", "--stdin",
                     input="".join(p + "\0" for p in doomed))

    @staticmethod
    def _outside(nested: List[str]) -> List[str]:
        return ["--", "."] + [f":(top,literal,exclude){n}" for n in nested]

    def stage_all(self) -> List[str]:
        """``git add -A`` for the work tree minus any nested repository.

        The second drop covers a repository made between the walk and the
        add (a sandboxed process still running): add records it as a gitlink
        without looking inside, and it is gone again before ``status`` or the
        next add could compare it. Returns the nested repositories left out.
        """
        if not self.private:
            # ``trusted``: the operator's own repository, whose submodules are
            # theirs to keep, and an agent shell that already runs on the host.
            self.run("add", "-A")
            return []
        with self.held():
            nested = self.nested_repositories()
            self._drop_from_index(nested)
            self.run("add", "-A", *self._outside(nested))
            self._drop_from_index(nested)
        return nested
