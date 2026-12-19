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

What each defence covers: the private repository covers everything,
filter drivers and attributes included, since no configuration the agent
writes is read. The overrides cover hooks, fsmonitor, submodules and external
diff programs in every mode; a filter driver defined in the workspace's own
config still runs in ``trusted`` mode, where the agent's shell runs on the
host anyway.
"""

from __future__ import annotations

import os
import subprocess
from typing import Dict, List, Optional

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

    def __init__(self, work_tree: str, git_dir: Optional[str] = None):
        self.work_tree = os.path.abspath(work_tree)
        self.git_dir = os.path.abspath(git_dir) if git_dir else None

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

    def run(self, *args: str, timeout: int = 30) -> str:
        cmd = self.command(*args)
        result = subprocess.run(cmd, cwd=self.work_tree, env=self.env(),
                                capture_output=True, text=True, timeout=timeout)
        if result.returncode != 0:
            raise subprocess.CalledProcessError(
                result.returncode, ["git"] + list(args),
                output=result.stdout, stderr=result.stderr)
        return result.stdout
