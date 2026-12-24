"""
Coding Agent Checkpoint Manager

Git-based checkpointing for coding agent sessions. Creates lightweight
commits after each file-modifying tool call, enabling rollback to any
previous step.

Uses a dedicated git branch (potato-agent-<session_id>) to avoid
interfering with the user's branches. :meth:`CheckpointManager.cleanup` undoes
only what :meth:`CheckpointManager.init` made: the session branch it created
(HEAD goes back to the branch or commit it started from, and the working tree
keeps the agent's edits), or the repository it initialised.
"""

import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .coding_agent_git import NO_PROGRAMS

logger = logging.getLogger(__name__)


@dataclass
class Checkpoint:
    """A snapshot of the working directory state."""
    checkpoint_id: str  # git commit hash
    step_index: int
    tool_name: str
    description: str
    timestamp: float
    files_changed: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "checkpoint_id": self.checkpoint_id,
            "step_index": self.step_index,
            "tool_name": self.tool_name,
            "description": self.description,
            "timestamp": self.timestamp,
            "files_changed": self.files_changed,
        }


class CheckpointManager:
    """Manages git-based checkpoints for a coding agent session."""

    def __init__(self, working_dir: str, session_id: str,
                 git_dir: Optional[str] = None, hold=None):
        """``git_dir``: a private repository directory outside the workspace,
        for an isolated sandbox (see :mod:`potato.coding_agent_git`). Without
        it git runs in the workspace itself, as the ``trusted`` backend needs.
        ``hold``: the sandbox's ``quiesced``, so nothing in the sandbox runs
        while git reads or writes the workspace."""
        from .coding_agent_git import GitRunner
        self._working_dir = os.path.abspath(working_dir)
        self._git = GitRunner(self._working_dir, git_dir, hold=hold)
        self._session_id = session_id
        self._branch_name = f"potato-agent-{session_id[:12]}"
        self._checkpoints: List[Checkpoint] = []
        self._initialized = False
        #: What init() made, so cleanup() removes that and nothing else.
        self._created_repo = False
        self._created_branch = False
        #: The branch name, or the commit when HEAD was detached, that the
        #: session branch was made from.
        self._original_ref: Optional[str] = None
        self._original_is_branch = False
        #: The original branch had no commits yet (a fresh ``git init``).
        self._original_unborn = False
        self._closed = False

    @property
    def checkpoints(self) -> List[Checkpoint]:
        return list(self._checkpoints)

    def init(self) -> bool:
        """Initialize git repo and create session branch.

        Returns True if initialization succeeded.
        """
        if self._initialized:
            return True
        if self._closed:
            return False

        # Ensure git repo exists. Only a repository whose top level is the
        # workspace itself counts: a workspace inside a larger repository (a
        # sandbox copy in .potato-sandboxes beside the working directory, in an
        # operator's project) got that repository's branch switched and its
        # whole tree committed by `git add -A`, and rollback ran
        # `git reset --hard` on it. Such a workspace gets its own repository.
        if self._git.private or not self._is_repo_root():
            try:
                self._run_git("init")
                self._created_repo = True
                # This repository is ours. On a host with no git identity (a
                # server container, a CI runner) every commit below fails and
                # checkpointing turns off, so give it one of its own.
                for key, value in (("user.name", "potato"),
                                   ("user.email", "potato@localhost")):
                    try:
                        self._run_git("config", "--get", key)
                    except subprocess.CalledProcessError:
                        self._run_git("config", key, value)
                self._git.stage_all()
                self._run_git("commit", "--allow-empty", "-m", "[potato] init")
            except Exception as e:
                logger.warning(f"Failed to init git repo: {e}")
                self._undo()
                return False

        # Create session branch from current HEAD
        try:
            if self._is_unborn():
                # A repository with no commits yet: rev-parse cannot name
                # HEAD, but symbolic-ref can, and checkout -b works from it.
                current_branch = self._run_git("symbolic-ref", "--short", "HEAD").strip()
                self._original_unborn = True
            else:
                current_branch = self._run_git("rev-parse", "--abbrev-ref", "HEAD").strip()
            if current_branch == "HEAD":
                self._original_ref = self._get_head_hash()
                self._original_is_branch = False
            else:
                self._original_ref = current_branch
                self._original_is_branch = True
            self._run_git("checkout", "-b", self._branch_name)
            self._created_branch = True
        except subprocess.CalledProcessError:
            # Branch might already exist (session restart)
            try:
                self._run_git("checkout", self._branch_name)
            except subprocess.CalledProcessError as e:
                logger.warning(f"Failed to create/checkout session branch: {e}")
                self._undo()
                return False

        # Create initial checkpoint
        try:
            self._git.stage_all()
            self._run_git("commit", "--allow-empty", "-m",
                          f"[potato] session start {self._session_id[:8]}")
            commit_hash = self._get_head_hash()
            self._checkpoints.append(Checkpoint(
                checkpoint_id=commit_hash,
                step_index=-1,
                tool_name="init",
                description="Session start",
                timestamp=time.time(),
            ))
        except Exception as e:
            logger.warning(f"Failed to create initial checkpoint: {e}")

        self._initialized = True
        logger.info(f"CheckpointManager initialized on branch {self._branch_name}")
        return True

    def create_checkpoint(self, step_index: int, tool_name: str,
                          description: str = "") -> Optional[str]:
        """Create a checkpoint after a tool execution.

        Returns the commit hash, or None if no changes to commit.
        """
        if not self._initialized:
            if not self.init():
                return None

        try:
            with self._git.held():
                return self._commit_step(step_index, tool_name, description)
        except Exception as e:
            logger.warning(f"Failed to create checkpoint: {e}")
            return None

    def _commit_step(self, step_index: int, tool_name: str,
                     description: str) -> Optional[str]:
        # Stage all changes. Nested repositories are left out
        # (GHSA-rx4j-cj5m-8hrr; see coding_agent_git): git would run their
        # own config on the host.
        self._git.stage_all()

        # What is staged, index against HEAD. Not `status`: that compares
        # the work tree too, and counted an untracked nested repository
        # ("?? sub/") as a change with nothing staged, so the commit below
        # failed and the step had no checkpoint.
        staged = self._run_git("diff", "--cached", "--name-only", "-z",
                               *NO_PROGRAMS, "HEAD")
        changed = [p for p in staged.split("\0") if p]
        if not changed:
            # No changes, but still record the checkpoint for rollback
            commit_hash = self._get_head_hash()
            self._checkpoints.append(Checkpoint(
                checkpoint_id=commit_hash,
                step_index=step_index,
                tool_name=tool_name,
                description=description or f"Step {step_index}: {tool_name}",
                timestamp=time.time(),
            ))
            return commit_hash

        # Commit
        msg = f"[potato] step={step_index} tool={tool_name}"
        if description:
            msg += f" {description}"
        self._run_git("commit", "-m", msg)

        commit_hash = self._get_head_hash()
        checkpoint = Checkpoint(
            checkpoint_id=commit_hash,
            step_index=step_index,
            tool_name=tool_name,
            description=description or f"Step {step_index}: {tool_name}",
            timestamp=time.time(),
            files_changed=changed,
        )
        self._checkpoints.append(checkpoint)

        logger.debug(f"Created checkpoint {commit_hash[:8]} at step {step_index}")
        return commit_hash

    def rollback_to(self, step_index: int) -> bool:
        """Rollback to the checkpoint at the given step index.

        Returns True if rollback succeeded.
        """
        # Find the checkpoint
        target = None
        for cp in self._checkpoints:
            if cp.step_index == step_index:
                target = cp
                break
            if cp.step_index <= step_index:
                target = cp  # Use the latest checkpoint at or before step_index

        if not target:
            logger.warning(f"No checkpoint found at or before step {step_index}")
            return False

        try:
            self._run_git("reset", "--hard", target.checkpoint_id)

            # Truncate checkpoint list
            self._checkpoints = [
                cp for cp in self._checkpoints
                if cp.step_index <= step_index
            ]

            logger.info(f"Rolled back to step {step_index} (commit {target.checkpoint_id[:8]})")
            return True

        except Exception as e:
            logger.error(f"Rollback failed: {e}")
            return False

    def get_diff_between(self, from_step: int, to_step: int) -> str:
        """Get the git diff between two checkpoints."""
        from_cp = self._find_checkpoint(from_step)
        to_cp = self._find_checkpoint(to_step)
        if not from_cp or not to_cp:
            return ""

        try:
            return self._run_git("diff", *NO_PROGRAMS, from_cp.checkpoint_id,
                                 to_cp.checkpoint_id)
        except Exception:
            return ""

    def get_diff_since(self, step_index: int) -> str:
        """Get the diff from a checkpoint to current HEAD."""
        cp = self._find_checkpoint(step_index)
        if not cp:
            return ""
        try:
            return self._run_git("diff", *NO_PROGRAMS, cp.checkpoint_id, "HEAD")
        except Exception:
            return ""

    def get_file_at(self, step_index: int, file_path: str) -> Optional[str]:
        """Get file contents at a specific checkpoint."""
        cp = self._find_checkpoint(step_index)
        if not cp:
            return None
        try:
            return self._run_git("show", *NO_PROGRAMS, f"{cp.checkpoint_id}:{file_path}")
        except Exception:
            return None

    def list_checkpoints(self) -> List[dict]:
        """Return checkpoint metadata as list of dicts."""
        return [cp.to_dict() for cp in self._checkpoints]

    def cleanup(self) -> None:
        """Remove what init() made, once; later calls do nothing.

        - A repository init() created is removed (its ``.git`` directory);
          the files, with the agent's edits, stay.
        - A session branch init() created is deleted after HEAD goes back to
          the branch (or detached commit) it was made from. HEAD is moved
          without a checkout and the index reset to it, so the working tree
          keeps the agent's edits as uncommitted changes, and anything that
          was uncommitted when the session began is still there.
        - A branch that already existed (a restarted session) is left alone.
        """
        if self._closed:
            return
        self._closed = True
        self._initialized = False
        self._undo()

    def _undo(self) -> None:
        """Remove what init() made so far. Keyed on what was created, not on
        whether init() finished: an init() that failed after ``git init`` or
        after ``checkout -b`` has something to remove too."""
        created_repo, created_branch = self._created_repo, self._created_branch
        self._created_repo = self._created_branch = False
        if self._git.private:
            # The directory is ours (made for this session) even when
            # `git init` failed in it.
            shutil.rmtree(self._git.git_dir, ignore_errors=True)
            logger.info("Removed the private checkpoint repository %s", self._git.git_dir)
            return
        if created_repo:
            git_dir = os.path.join(self._working_dir, ".git")
            if os.path.isdir(git_dir) and not os.path.islink(git_dir):
                shutil.rmtree(git_dir, ignore_errors=True)
                logger.info("Removed the checkpoint repository in %s", self._working_dir)
            return
        if not created_branch or not self._original_ref:
            return
        try:
            if self._original_is_branch:
                self._run_git("symbolic-ref", "HEAD", "refs/heads/" + self._original_ref)
            else:
                self._run_git("update-ref", "--no-deref", "HEAD", self._original_ref)
            if self._original_unborn:
                # Back on a branch with no commits: empty the index, so the
                # files are untracked again as they were.
                self._run_git("rm", "-r", "-q", "--cached", "--ignore-unmatch", ".")
            else:
                self._run_git("reset", "-q")
            self._run_git("branch", "-D", self._branch_name)
            logger.info(f"Cleaned up session branch {self._branch_name}")
        except Exception as e:
            logger.warning(f"Failed to clean up session branch: {e}")

    @property
    def git(self):
        """The :class:`~potato.coding_agent_git.GitRunner`, shared with the
        branch manager so both work on the same repository."""
        return self._git

    def commit_at(self, step_index: int) -> Optional[str]:
        """The commit of the checkpoint at ``step_index``, or of the latest one
        before it. Read from the recorded checkpoints, not from commit
        messages, which the workspace's history could imitate."""
        target = None
        for cp in self._checkpoints:
            if cp.step_index <= step_index:
                target = cp
        return target.checkpoint_id if target else None

    def _find_checkpoint(self, step_index: int) -> Optional[Checkpoint]:
        for cp in self._checkpoints:
            if cp.step_index == step_index:
                return cp
        return None

    def _is_git_repo(self) -> bool:
        try:
            self._run_git("rev-parse", "--git-dir")
            return True
        except (subprocess.CalledProcessError, FileNotFoundError):
            return False

    def _is_repo_root(self) -> bool:
        """Whether the workspace is the top level of a git repository (or of
        a worktree), not a directory somewhere inside one."""
        try:
            top = self._run_git("rev-parse", "--show-toplevel").strip()
        except (subprocess.CalledProcessError, FileNotFoundError):
            return False
        return bool(top) and os.path.realpath(top) == os.path.realpath(self._working_dir)

    def _is_unborn(self) -> bool:
        try:
            self._run_git("rev-parse", "--verify", "-q", "HEAD")
            return False
        except subprocess.CalledProcessError:
            return True

    def _get_head_hash(self) -> str:
        return self._run_git("rev-parse", "HEAD").strip()

    def _run_git(self, *args) -> str:
        return self._git.run(*args)
