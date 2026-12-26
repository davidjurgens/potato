"""
Coding-agent proxies — LLM plans + sandboxed code execution.

Two implementations behind a shared base class:

- :class:`SubprocessCodingAgentProxy` (default, ``type: subprocess_coding``)
  runs each Python or shell action in a per-session temp workspace via
  ``subprocess.run`` with a per-step timeout and an output cap. Light
  isolation — suitable for trusted-input research workflows. The
  workspace is sandboxed (separate cwd) but **not** a security boundary;
  malicious code can still touch the host filesystem outside ``cwd``.

- :class:`DockerCodingAgentProxy` (``type: docker_coding``) runs each
  action inside an ephemeral Docker container with ``--network=none``,
  ``--memory``, ``--cpus``, ``--read-only``, ``--cap-drop=ALL``,
  ``no-new-privileges``, the host user's uid, and a writable workspace
  bind-mounted at ``/work``. The step's code is mounted read-only from a
  fresh host directory, never written into ``/work``. Real isolation —
  survives untrusted code.
  Requires the ``docker`` Python package and a running Docker daemon.

Both inherit per-step / per-session / rate-limit enforcement from the
existing :mod:`potato.agent_proxy.sandbox` framework via the standard
``send_message`` flow in ``routes.py:agent_chat_send``.

Configuration shape (both proxies):

    agent_proxy:
      type: subprocess_coding | docker_coding
      llm:
        endpoint_type: ollama
        model: llama3.2:3b
        base_url: http://localhost:11434
        temperature: 0.2
        max_tokens: 800
      execution:
        per_step_timeout: 8           # seconds
        max_output_chars: 4000
        starter_files: {}             # {filename: contents} written into workspace
      docker:                          # only for docker_coding
        image: python:3.11-slim
        memory: 512m
        cpus: 1.0
        network: none                 # "none" or "bridge"
      sandbox: { max_steps: 20, ... } # standard agent-proxy sandbox knobs
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import uuid

from potato.server_utils.container_utils import run_capped
from abc import abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from .base import AgentMessage, AgentProxyFactory, AgentResponse, BaseAgentProxy

logger = logging.getLogger(__name__)


_PLANNER_SYSTEM_PROMPT = (
    "You are an autonomous coding agent. The user will give you a coding task. "
    "Each turn, decide a SINGLE next action and respond with ONLY a JSON object "
    "of the form: {\"thought\": str, \"action\": {\"type\": str, \"code\": str}}. "
    "The 'type' must be one of:\n"
    "  - \"python\": run the contents of 'code' as a python script in the workspace\n"
    "  - \"shell\": run 'code' as a bash command in the workspace\n"
    "  - \"finish\": stop and return your final answer in 'code' (which is then shown "
    "to the user as your conclusion -- no execution happens)\n"
    "Keep each action small and focused. Use 'finish' as soon as the task is done."
)


@dataclass
class _ExecResult:
    stdout: str
    stderr: str
    exit_code: Optional[int]
    timed_out: bool = False
    error: Optional[str] = None


class CodingAgentProxy(BaseAgentProxy):
    """Shared planner/executor scaffold for coding agents.

    Subclasses implement :meth:`_execute` to run an action in their
    chosen sandbox. Each call to :meth:`send_message`:

      1. Appends the user message to the running history.
      2. Asks an LLM (configurable endpoint) for a JSON ``{thought, action}``.
      3. Hands ``action`` to the subclass for execution.
      4. Returns a single reply combining thought + tool output.
    """

    def _initialize(self):
        llm_cfg = self.config.get("llm") or {}
        self.llm_endpoint_type = llm_cfg.get("endpoint_type", "ollama")
        self.llm_model = llm_cfg.get("model")
        self.llm_base_url = llm_cfg.get("base_url")
        self.llm_temperature = llm_cfg.get("temperature", 0.2)
        self.llm_max_tokens = llm_cfg.get("max_tokens", 800)
        # OpenAI-compatible servers (vLLM etc.) ignore the key but the SDK
        # requires a non-empty string. Ollama needs none. Without forwarding
        # this the planner silently failed with "planner_unavailable".
        self.llm_api_key = llm_cfg.get("api_key")
        # Last endpoint init / call error, surfaced to the user instead of
        # an opaque "planner unavailable" message.
        self._llm_error: Optional[str] = None

        execution_cfg = self.config.get("execution") or {}
        self.per_step_timeout = execution_cfg.get("per_step_timeout", 8)
        self.max_output_chars = execution_cfg.get("max_output_chars", 4000)
        self.starter_files: Dict[str, str] = execution_cfg.get("starter_files", {}) or {}

        self._llm = None  # lazy

    # ------------------------------------------------------------------
    # LLM lazy-init
    # ------------------------------------------------------------------

    def _get_llm(self):
        if self._llm is not None:
            return self._llm
        try:
            from potato.ai.ai_endpoint import AIEndpointFactory

            ai_cfg: Dict[str, Any] = {
                "model": self.llm_model,
                "max_tokens": self.llm_max_tokens,
                "temperature": self.llm_temperature,
            }
            if self.llm_base_url:
                ai_cfg["base_url"] = self.llm_base_url
            # Forward the key for OpenAI-compatible endpoints; vLLM ignores
            # its value but the OpenAI SDK rejects an empty one. Fall back to
            # env then a non-empty placeholder so local servers just work.
            ai_cfg["api_key"] = (
                self.llm_api_key
                or os.environ.get("OPENAI_API_KEY")
                or os.environ.get("ANTHROPIC_API_KEY")
                or "EMPTY"
            )

            self._llm = AIEndpointFactory.create_endpoint({
                "ai_support": {
                    "enabled": True,
                    "endpoint_type": self.llm_endpoint_type,
                    "ai_config": ai_cfg,
                }
            })
            self._llm_error = None
        except Exception as e:
            logger.warning("CodingAgentProxy: planner LLM init failed: %s", e)
            self._llm_error = f"{type(e).__name__}: {e}"
            self._llm = None
        return self._llm

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start_session(self, task_description: str) -> dict:
        workspace = tempfile.mkdtemp(prefix="potato_coding_agent_")
        for filename, contents in self.starter_files.items():
            target = os.path.join(workspace, filename)
            os.makedirs(os.path.dirname(target) or workspace, exist_ok=True)
            with open(target, "w", encoding="utf-8") as f:
                f.write(contents)
        history = [
            {"role": "system", "content": _PLANNER_SYSTEM_PROMPT},
            {
                "role": "system",
                "content": f"Workspace: {workspace}\nTask: {task_description}",
            },
        ]
        return {
            "workspace": workspace,
            "history": history,
            "step": 0,
            "finished": False,
        }

    def end_session(self, session_context: dict):
        workspace = session_context.get("workspace") if session_context else None
        if workspace and os.path.isdir(workspace):
            shutil.rmtree(workspace, ignore_errors=True)

    # ------------------------------------------------------------------
    # Per-turn flow
    # ------------------------------------------------------------------

    def send_message(self, message: str, session_context: dict) -> AgentResponse:
        if session_context.get("finished"):
            return AgentResponse(
                message=AgentMessage(role="agent", content="(session already finished)"),
                done=True,
            )

        history: List[Dict[str, str]] = session_context.setdefault("history", [])
        history.append({"role": "user", "content": message})
        session_context["step"] = session_context.get("step", 0) + 1

        plan = self._plan_next_action(history)
        if plan is None:
            detail = self._llm_error or "no response from planner LLM"
            reply = (
                f"Planner LLM unavailable ({self.llm_endpoint_type}): "
                f"{detail}"
            )
            history.append({"role": "assistant", "content": reply})
            session_context["finished"] = True
            return AgentResponse(
                message=AgentMessage(role="error", content=reply), error="planner_unavailable",
            )

        thought = plan.get("thought", "")
        action = plan.get("action") or {}
        atype = (action.get("type") or "").strip().lower()
        code = action.get("code") or ""

        if atype == "finish":
            reply = self._format_finish_reply(thought, code)
            history.append({"role": "assistant", "content": reply})
            session_context["finished"] = True
            return AgentResponse(
                message=AgentMessage(role="agent", content=reply), done=True,
            )

        if atype not in ("python", "shell"):
            reply = (
                f"{thought}\n\n[invalid action type {atype!r}; try 'python', "
                "'shell', or 'finish']"
            )
            history.append({"role": "assistant", "content": reply})
            return AgentResponse(message=AgentMessage(role="agent", content=reply))

        result = self._execute(atype, code, session_context)
        reply = self._format_exec_reply(thought, atype, code, result)
        history.append({"role": "assistant", "content": reply})
        return AgentResponse(message=AgentMessage(role="agent", content=reply))

    # ------------------------------------------------------------------
    # Planning
    # ------------------------------------------------------------------

    def _plan_next_action(self, history: List[Dict[str, str]]) -> Optional[Dict[str, Any]]:
        endpoint = self._get_llm()
        if endpoint is None:
            return None
        try:
            if hasattr(endpoint, "chat_query"):
                raw = endpoint.chat_query(history)
            else:
                flat = "\n".join(f'{m["role"]}: {m["content"]}' for m in history)
                raw = endpoint.query(flat + "\nassistant:", None)
        except Exception as e:
            logger.warning("Planner LLM call failed: %s", e)
            self._llm_error = f"{type(e).__name__}: {e}"
            return None

        if isinstance(raw, dict):
            return raw  # already parsed JSON
        text = str(raw or "").strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", text, flags=re.DOTALL)
            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    pass
        # Last-ditch: treat the whole text as a finish reply.
        return {"thought": "", "action": {"type": "finish", "code": text[:500]}}

    # ------------------------------------------------------------------
    # Reply formatting
    # ------------------------------------------------------------------

    def _format_exec_reply(
        self, thought: str, atype: str, code: str, result: _ExecResult
    ) -> str:
        parts: List[str] = []
        if thought:
            parts.append(thought.strip())
        parts.append(f"```{atype}\n{code.strip()}\n```")
        out_block: List[str] = []
        if result.timed_out:
            out_block.append(f"[timeout after {self.per_step_timeout}s]")
        if result.error:
            out_block.append(f"[error: {result.error}]")
        if result.exit_code is not None:
            out_block.append(f"[exit={result.exit_code}]")
        if result.stdout:
            out_block.append("stdout:\n" + self._truncate(result.stdout))
        if result.stderr:
            out_block.append("stderr:\n" + self._truncate(result.stderr))
        if not out_block:
            out_block.append("(no output)")
        parts.append("\n".join(out_block))
        return "\n\n".join(parts)

    def _format_finish_reply(self, thought: str, final_text: str) -> str:
        parts = []
        if thought:
            parts.append(thought.strip())
        if final_text:
            parts.append(final_text.strip())
        if not parts:
            parts.append("(done)")
        return "\n\n".join(parts)

    def _truncate(self, text: str) -> str:
        if len(text) <= self.max_output_chars:
            return text
        cut = self.max_output_chars
        return text[:cut] + f"\n[...truncated {len(text) - cut} chars]"

    # ------------------------------------------------------------------
    # Sandbox-specific execution
    # ------------------------------------------------------------------

    @abstractmethod
    def _execute(
        self, action_type: str, code: str, session_context: dict
    ) -> _ExecResult:
        """Execute ``code`` (one of 'python' / 'shell') in the sandbox."""


class SubprocessCodingAgentProxy(CodingAgentProxy):
    """Local subprocess-based execution.

    NOT a security boundary -- the per-step timeout + tempdir cwd is the
    only protection. Use ``DockerCodingAgentProxy`` for untrusted input.
    """

    proxy_type = "subprocess_coding"

    def _execute(
        self, action_type: str, code: str, session_context: dict
    ) -> _ExecResult:
        workspace = session_context["workspace"]
        env = self._build_env()
        try:
            if action_type == "python":
                # Written outside the workspace, which the step's own code can
                # change (a symlink at _action.py redirected the next write).
                fd, script_path = tempfile.mkstemp(prefix="potato_action_", suffix=".py")
                try:
                    with os.fdopen(fd, "w") as f:
                        f.write(code)
                    proc = run_capped(["python", script_path], cwd=workspace, env=env,
                                      timeout=self.per_step_timeout)
                finally:
                    try:
                        os.unlink(script_path)
                    except OSError:
                        pass
            else:  # shell
                proc = run_capped(["bash", "-c", code], cwd=workspace, env=env,
                                  timeout=self.per_step_timeout)
        except subprocess.TimeoutExpired as e:
            return _ExecResult(
                stdout=(e.stdout or "") if isinstance(e.stdout, str) else "",
                stderr=(e.stderr or "") if isinstance(e.stderr, str) else "",
                exit_code=None,
                timed_out=True,
            )
        except FileNotFoundError as e:
            return _ExecResult(stdout="", stderr="", exit_code=None, error=str(e))
        return _ExecResult(
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            exit_code=proc.returncode,
        )

    def _build_env(self) -> Dict[str, str]:
        # Strip env down to a minimal set so subprocess code can't
        # accidentally exfiltrate the host's secrets via env vars.
        keep = {"PATH", "HOME", "LANG", "LC_ALL"}
        return {k: v for k, v in os.environ.items() if k in keep}


class DockerCodingAgentProxy(CodingAgentProxy):
    """Ephemeral-container execution. Real isolation; requires Docker."""

    proxy_type = "docker_coding"

    def _initialize(self):
        super()._initialize()
        docker_cfg = self.config.get("docker") or {}
        self.docker_image = docker_cfg.get("image", "python:3.11-slim")
        self.docker_memory = docker_cfg.get("memory", "512m")
        self.docker_cpus = str(docker_cfg.get("cpus", 1.0))
        self.docker_network = docker_cfg.get("network", "none")
        self._docker = None  # lazy
        # Sanity check: warn if docker CLI isn't on PATH
        if shutil.which("docker") is None:
            logger.warning(
                "DockerCodingAgentProxy: 'docker' CLI not found on PATH. "
                "Container execution will fail at runtime."
            )

    #: Where each step's code is mounted, read-only, inside the container.
    ACTION_MOUNT = "/potato_action"

    #: Processes one step may run; a fork bomb otherwise has only --memory.
    PIDS_LIMIT = 256

    def _rootless(self) -> bool:
        """Whether the daemon is rootless Docker. There container root already
        is the host user, and --user <host uid> would map to a subordinate uid
        that cannot open the 0700 workspace. Asked once per proxy."""
        cached = getattr(self, "_rootless_cached", None)
        if cached is not None:
            return cached
        try:
            proc = subprocess.run(
                ["docker", "info", "--format", "{{json .SecurityOptions}}"],
                capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            return False          # unknown: ask again next step rather than fix a guess
        rootless = "rootless" in (proc.stdout or "")
        if proc.returncode == 0:
            self._rootless_cached = rootless
        return rootless

    def _container_user(self) -> List[str]:
        """Run as the host user, so files the code makes in /work are the host
        user's (end_session can remove them) and the container is not root."""
        if not (hasattr(os, "getuid") and hasattr(os, "getgid")) or self._rootless():
            return []
        return ["--user", f"{os.getuid()}:{os.getgid()}"]

    def _docker_command(self, workspace: str, action_dir: str,
                        container_cmd: List[str], name: str) -> List[str]:
        return [
            "docker", "run", "--rm", "--name", name,
            f"--network={self.docker_network}",
            f"--memory={self.docker_memory}",
            f"--cpus={self.docker_cpus}",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--pids-limit={self.PIDS_LIMIT}",
            *self._container_user(),
            # The uid has no passwd entry, so HOME would be "/" on a read-only
            # root; libraries that cache under ~ write to the tmpfs instead.
            "-e", "HOME=/tmp",
            "--tmpfs", "/tmp:exec,size=64m",
            "-v", f"{workspace}:/work",
            "-v", f"{action_dir}:{self.ACTION_MOUNT}:ro",
            "-w", "/work",
            self.docker_image,
        ] + container_cmd

    def _execute(
        self, action_type: str, code: str, session_context: dict
    ) -> _ExecResult:
        workspace = session_context["workspace"]
        # The step's code goes in a fresh directory of its own, mounted
        # read-only. It used to be written to /work/_action.py, inside the
        # workspace the container can change: code from one step could
        # replace that file with a symlink, and the server then wrote the next
        # step's code through it to any file on the host it could write.
        action_dir = tempfile.mkdtemp(prefix="potato_coding_action_")
        try:
            os.chmod(action_dir, 0o755)   # readable by the container's user
            name = "_action.py" if action_type == "python" else "_action.sh"
            target = os.path.join(action_dir, name)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o644)
            with os.fdopen(fd, "w") as f:
                f.write(code)
            interpreter = "python" if action_type == "python" else "bash"
            container = f"potato-coding-{uuid.uuid4().hex[:16]}"
            cmd = self._docker_command(workspace, action_dir,
                                       [interpreter, f"{self.ACTION_MOUNT}/{name}"],
                                       container)
            return self._run_container(cmd, container)
        finally:
            shutil.rmtree(action_dir, ignore_errors=True)

    def _run_container(self, cmd: List[str], container: str) -> _ExecResult:
        try:
            proc = run_capped(cmd, timeout=self.per_step_timeout + 5)  # pull/start overhead
        except subprocess.TimeoutExpired as e:
            # The timeout ends the docker CLI, not the container: without this
            # a looping step kept running, with /work mounted, into later steps.
            try:
                killed = subprocess.run(["docker", "kill", container],
                                        capture_output=True, text=True, timeout=15)
                if killed.returncode != 0:
                    logger.warning("Could not stop timed-out container %s: %s",
                                   container, (killed.stderr or "").strip()[:200])
            except (OSError, subprocess.SubprocessError):
                logger.warning("Could not stop timed-out container %s", container)
            return _ExecResult(
                stdout=(e.stdout or "") if isinstance(e.stdout, str) else "",
                stderr=(e.stderr or "") if isinstance(e.stderr, str) else "",
                exit_code=None,
                timed_out=True,
            )
        except FileNotFoundError as e:
            return _ExecResult(stdout="", stderr="", exit_code=None, error=str(e))
        return _ExecResult(
            stdout=proc.stdout or "",
            stderr=proc.stderr or "",
            exit_code=proc.returncode,
        )


# Register both with the factory so configs can refer to them by name.
AgentProxyFactory.register("subprocess_coding", SubprocessCodingAgentProxy)
AgentProxyFactory.register("docker_coding", DockerCodingAgentProxy)
