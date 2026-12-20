"""
Coding Agent Backend Abstraction

Defines the interface for coding agent backends and common event types.
Backends implement the agent loop (LLM + tool execution) and yield
events that the CodingAgentRunner consumes.

Available backends:
- anthropic_tool_use: Custom agent loop using Anthropic API
- ollama_tool_use: Custom agent loop using Ollama (fully local, no API key)
- openai_tool_use: Custom agent loop using any OpenAI-compatible server
  (OpenAI, vLLM, llama.cpp, ...) with tool calling
- claude_sdk: Claude Agent SDK (ClaudeSDKClient; trusted sandbox only, since
  Claude Code's own tools run on the host)
- subprocess: Generic CLI agent (Phase 4)
- opencode: OpenCode SDK (Phase 4)
"""

import logging
import os
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)


class CodingAgentEventType(str, Enum):
    """Event types emitted by coding agent backends."""
    THINKING = "thinking"
    TOOL_CALL_START = "tool_call_start"
    TOOL_CALL_END = "tool_call_end"
    TURN_END = "turn_end"
    ERROR = "error"
    COMPLETE = "complete"


@dataclass
class CodingAgentEvent:
    """Single event from a coding agent backend."""
    event_type: CodingAgentEventType
    timestamp: float = 0.0
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": self.event_type.value,
            "timestamp": self.timestamp,
            "data": self.data,
        }


# Tool definitions for custom tool-use backends
CODING_TOOLS = [
    {
        "name": "Read",
        "description": "Read a file from the filesystem. Returns the file contents.",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file, relative to the workspace root"},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "Edit",
        "description": "Replace a specific string in a file with a new string.",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file to edit"},
                "old_string": {"type": "string", "description": "The exact text to find and replace"},
                "new_string": {"type": "string", "description": "The replacement text"},
            },
            "required": ["file_path", "old_string", "new_string"],
        },
    },
    {
        "name": "Write",
        "description": "Create or overwrite a file with the given content.",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file to write"},
                "content": {"type": "string", "description": "The full file content"},
            },
            "required": ["file_path", "content"],
        },
    },
    {
        "name": "Bash",
        "description": "Execute a bash command and return its output.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The command to execute"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "Grep",
        "description": "Search for a pattern in files. Returns matching lines with file paths.",
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex pattern to search for"},
                "path": {"type": "string", "description": "Directory or file to search in"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "Glob",
        "description": "Find files matching a glob pattern.",
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Glob pattern (e.g. '**/*.py')"},
            },
            "required": ["pattern"],
        },
    },
]

# Ollama-compatible tool format (OpenAI function calling style)
CODING_TOOLS_OLLAMA = [
    {
        "type": "function",
        "function": {
            "name": t["name"],
            "description": t["description"],
            "parameters": t["input_schema"],
        },
    }
    for t in CODING_TOOLS
]


def execute_tool(tool_name: str, tool_input: dict, sandbox) -> str:
    """Execute a coding tool inside a sandbox.

    Args:
        tool_name: Tool name (Read, Edit, Write, Bash, Grep, Glob)
        tool_input: Tool input parameters
        sandbox: A :class:`potato.sandbox.SandboxBackend`. Annotators can edit
            tool calls freely, so this boundary is the security control -- see
            ``potato/sandbox/__init__.py`` for the ladder of backends.

    Returns:
        Tool output as a string. Errors are returned rather than raised: the
        output is fed back to the agent as a tool result, and an exception here
        would kill the session instead of letting the model recover.
    """
    import glob as glob_module

    from potato.sandbox import SandboxError, resolve_within

    if isinstance(sandbox, str):
        # Used to be a working-directory path, and tools ran on the host with
        # `shell=True`. Failing loudly beats quietly reconstructing a sandbox,
        # which is how "docker" used to end up meaning "no isolation".
        raise TypeError(
            "execute_tool() now takes a SandboxBackend, not a working "
            "directory path. Build one with potato.sandbox.create_backend()."
        )

    workspace = sandbox.workspace

    try:
        if tool_name == "Read":
            return sandbox.read_file(tool_input["file_path"])

        elif tool_name == "Edit":
            file_path = tool_input["file_path"]
            old_string = tool_input["old_string"]
            new_string = tool_input["new_string"]
            content = sandbox.read_file(file_path)
            if old_string not in content:
                return f"Error: old_string not found in {file_path}"
            content = content.replace(old_string, new_string, 1)
            sandbox.write_file(file_path, content)
            return "Edit applied successfully."

        elif tool_name == "Write":
            file_path = tool_input["file_path"]
            sandbox.write_file(file_path, tool_input["content"])
            return f"File written: {file_path}"

        elif tool_name == "Bash":
            command = tool_input["command"]
            # A shell *inside* the sandbox is the point of this tool. In a
            # network-less, read-only, unprivileged container it is the
            # contained case; what must not exist is a shell on the host.
            result = sandbox.exec(["/bin/sh", "-c", command], timeout=60)
            return result.as_tool_output()

        elif tool_name == "Grep":
            pattern = tool_input["pattern"]
            path = tool_input.get("path", ".")
            # Validate before running, then pass the path through relative so
            # it resolves against the sandbox's own working directory.
            resolve_within(workspace, path)
            # -e and --: a pattern or path starting with "-" is not an option.
            result = sandbox.exec(["grep", "-rn", "-e", pattern, "--", path], timeout=30)
            return (result.stdout or "").strip() or "(no matches)"

        elif tool_name == "Glob":
            # Matched on the host against the sandbox workspace. glob() followed
            # symlinked directories, so two links to "." made "**" exponential,
            # and "/**" or "../../**" walked the host's whole file system.
            # The walk stays in the workspace, follows no links, skips .git and
            # stops after MAX_GLOB_ENTRIES.
            notes: List[str] = []
            hits = glob_workspace(workspace, tool_input["pattern"], notes=notes)
            return "\n".join(hits + notes) or "(no matches)"

        else:
            return f"Unknown tool: {tool_name}"

    except SandboxError as e:
        return f"Error: {e}"
    except FileNotFoundError as e:
        return f"Error: File not found: {e}"
    except PermissionError as e:
        return f"Error: Permission denied: {e}"
    except KeyError as e:
        return f"Error: missing required tool input {e}"
    except Exception as e:
        return f"Error: {type(e).__name__}: {e}"


class ToolUseLoopMixin:
    """What the tool-use loops (Anthropic, OpenAI, Ollama) share: the turn
    bookkeeping that lets a rollback cut the conversation at a turn
    boundary, the controls (pause, resume, instruct, stop), and the loop's
    lifecycle, which lets a session that finished go on.

    The host class provides ``_messages``, ``_events``, ``_event_idx``,
    ``_instruction_queue``, ``_lock``, ``_pause_event``, ``_stop_flag``,
    ``_state`` and ``_max_turns``, implements ``_run_loop``, calls
    :meth:`_reset_loop_state` from ``__init__`` and ``start``, and runs the
    loop with :meth:`_start_loop`. The loop ends through :meth:`_end_loop`
    or :meth:`_fail`, never by setting ``_state`` itself.

    Three things these loops used to get wrong:

    * ``pause()`` only stops the loop at its next pause check; the request
      to the model or the tool call in flight still finishes. When the
      rollback cut the turn the loop was in, the loop then appended the
      reply or tool result to the cut history: a tool result whose tool call
      was gone, which the provider rejects, and on resume it ran the rest of
      that turn's tool calls against files the rollback had just restored.
      Each cut bumps ``_history_gen``; a turn remembers the generation it
      began in and is dropped, unfinished, once that changes.
    * The loop counted turns in a local variable that a rollback did not
      reset, so the turns after one were numbered past the history: their
      events did not match ``_turn_starts``, and a second rollback to one of
      them cut nothing. The turn number is now ``len(_turn_starts)``.
    * Once the agent finished, its loop thread had exited, and nothing
      started it again. An instruction sent from the Send box, or a replay,
      was queued for a loop that no longer existed while the runner reported
      "running"; an instruction sent during the agent's final reply was lost
      the same way. :meth:`inject_instruction` and :meth:`resume` now start
      the loop again when it has ended and there is something to answer,
      and the loop decides to end under the same lock that queues
      instructions, so none falls between the two.
    """

    def _reset_loop_state(self) -> None:
        # len(self._messages) when each turn began. A turn is not a fixed
        # number of messages: an injected instruction adds one, and so can
        # each tool result.
        self._turn_starts: List[int] = []
        self._history_gen = 0
        #: True from _start_loop until the loop logs its COMPLETE or ERROR.
        self._loop_running = False
        #: "completed" or "error" once a loop has ended; None before any ran.
        self._ended_as: Optional[str] = None

    # --- turn bookkeeping ----------------------------------------------------

    def _begin_turn(self):
        """Open a turn. Returns ``(turn_index, generation)``.

        A queued instruction becomes the turn's first message.
        """
        with self._lock:
            turn_index = len(self._turn_starts)
            self._turn_starts.append(len(self._messages))
            if self._instruction_queue:
                instruction = self._instruction_queue.pop(0)
                self._messages.append({"role": "user", "content": instruction})
            return turn_index, self._history_gen

    def _turn_is_current(self, gen: int) -> bool:
        """False once a rollback has cut the turn opened in ``gen``."""
        with self._lock:
            return self._history_gen == gen

    def _append_message(self, gen: int, message: dict) -> bool:
        """Append to the history unless the turn was cut. Atomic with
        :meth:`truncate_history`, so nothing lands in a cut history."""
        with self._lock:
            if self._history_gen != gen:
                return False
            self._messages.append(message)
            return True

    def _emit(self, event_type: "CodingAgentEventType", data: dict) -> None:
        event = CodingAgentEvent(event_type=event_type, timestamp=time.time(),
                                 data=data)
        with self._lock:
            self._events.append(event)

    def _emit_for(self, gen: int, event_type: "CodingAgentEventType",
                  data: dict) -> bool:
        """Emit an event for the turn opened in ``gen``; drop it if that
        turn was cut, since truncate_history already removed its others."""
        event = CodingAgentEvent(event_type=event_type, timestamp=time.time(),
                                 data=data)
        with self._lock:
            if self._history_gen != gen:
                return False
            self._events.append(event)
            return True

    def truncate_history(self, to_step: int) -> None:
        """Keep turns ``0 .. to_step - 1`` of the conversation and events."""
        def keep(e):
            turn = e.data.get("turn_index", -1)
            return turn == -1 or turn < to_step

        with self._lock:
            if to_step < len(self._turn_starts):
                self._messages = self._messages[:self._turn_starts[to_step]]
                self._turn_starts = self._turn_starts[:to_step]
                self._history_gen += 1
            # The reader's position counts the kept events it has already
            # read, so it neither rereads nor skips one.
            self._event_idx = sum(1 for e in self._events[:self._event_idx]
                                  if keep(e))
            self._events = [e for e in self._events if keep(e)]

    # --- the loop's lifecycle ------------------------------------------------

    def _start_loop(self) -> None:
        with self._lock:
            self._launch_locked()

    def _launch_locked(self) -> None:
        self._loop_running = True
        self._state = "running"
        threading.Thread(target=self._run_loop, daemon=True).start()

    def _loop_began(self) -> None:
        """First call in ``_run_loop`` (a test may run it on its own thread)."""
        with self._lock:
            self._loop_running = True

    def _end_loop(self) -> bool:
        """End the loop with COMPLETE, unless an instruction arrived while
        the last turn ran: then return False and the loop takes it."""
        with self._lock:
            if (self._instruction_queue and not self._stop_flag
                    and len(self._turn_starts) < self._max_turns):
                return False
            self._finish_locked("completed", CodingAgentEventType.COMPLETE,
                                {"total_turns": len(self._turn_starts)})
            return True

    def _fail(self, message: str) -> None:
        """End the loop with ERROR."""
        with self._lock:
            self._finish_locked("error", CodingAgentEventType.ERROR,
                                {"message": message})

    def _finish_locked(self, state: str, event_type, data: dict) -> None:
        # The terminal event, the state and _loop_running change together:
        # a reader that sees the state has its last event, and a restart
        # that sees the loop gone knows that event is logged.
        self._loop_running = False
        self._ended_as = state
        self._state = state
        # A pause asked for during the last turn has nothing left to pause.
        self._pause_event.set()
        self._events.append(CodingAgentEvent(event_type=event_type,
                                             timestamp=time.time(), data=data))

    def _has_work_locked(self) -> bool:
        """Whether a loop that ended has something to answer: a queued
        instruction, or a history a rollback cut back to before its end."""
        if self._stop_flag or self._ended_as is None:
            return False
        if len(self._turn_starts) >= self._max_turns:
            return False
        if self._instruction_queue:
            return True
        return bool(self._messages) and self._messages[-1].get("role") != "assistant"

    def loop_running(self) -> bool:
        """Whether the agent loop is running (possibly paused)."""
        with self._lock:
            return self._loop_running

    # --- controls ------------------------------------------------------------

    def get_events(self) -> Iterator[CodingAgentEvent]:
        """Yield the loop's events from where the last reader stopped, up to
        and including its COMPLETE or ERROR."""
        while True:
            with self._lock:
                event = None
                if self._event_idx < len(self._events):
                    event = self._events[self._event_idx]
                    self._event_idx += 1
                # Read with the index: _finish_locked logs the terminal event
                # as it marks the loop ended, so "ended" here means it was
                # read already. Not _state: stop() and pause() write it while
                # the loop may still be logging a turn.
                ended = not self._loop_running and self._ended_as is not None
            if event is not None:
                # Not under the lock: the runner makes a checkpoint per tool
                # call, and the loop must not wait on that.
                yield event
                if event.event_type in (CodingAgentEventType.COMPLETE,
                                        CodingAgentEventType.ERROR):
                    return
                continue
            if ended:
                return
            time.sleep(0.1)

    def pause(self) -> None:
        with self._lock:
            self._pause_event.clear()
            self._state = "paused"

    def resume(self) -> bool:
        """Resume. Returns True if it started an ended loop again, which it
        does when a rollback left the history short of the agent's last
        reply or an instruction is waiting."""
        with self._lock:
            self._pause_event.set()
            if self._stop_flag:
                return False
            if self._loop_running or self._ended_as is None:
                self._state = "running"
                return False
            if self._has_work_locked():
                self._launch_locked()
                return True
            self._state = self._ended_as  # nothing to go on with
            return False

    def accepts_instructions(self) -> bool:
        return not self._stop_flag

    def inject_instruction(self, text: str) -> bool:
        """Queue *text* as the next turn's user message. Returns True if it
        started the loop again because the agent had finished.

        Raises RuntimeError when the session was stopped, or when it has
        ended having used all of max_turns, rather than dropping *text*.
        """
        with self._lock:
            if self._stop_flag:
                raise RuntimeError("This session was stopped; start a new one.")
            ended = not self._loop_running and self._ended_as is not None
            if ended and len(self._turn_starts) >= self._max_turns:
                raise RuntimeError(
                    f"The agent has used all {self._max_turns} of its turns "
                    "(max_turns); start a new session.")
            self._instruction_queue.append(text)
            # A paused session goes on when it is resumed.
            if ended and self._pause_event.is_set():
                self._launch_locked()
                return True
            return False

    def stop(self) -> None:
        """Stop the loop. A running loop finishes the step in flight and
        ends through _end_loop, which logs COMPLETE; setting "completed"
        here instead would let a reader stop before the loop's last events
        (the tool call that was running, its file changes, COMPLETE)."""
        with self._lock:
            self._stop_flag = True
            self._pause_event.set()  # unblock a paused loop so it can end
            if not self._loop_running:
                self._state = "completed"
                if self._ended_as is None:
                    self._ended_as = "completed"

    def get_conversation_history(self) -> List[Dict]:
        with self._lock:
            return list(self._messages)

    def get_state(self) -> str:
        return self._state


class CodingAgentBackend(ABC):
    """Abstract interface for coding agent backends."""

    #: Sandbox the agent's own tool calls run inside. Set by the runner before
    #: :meth:`start`. The agent drives the same executor annotators do, so it
    #: needs the same boundary -- a backend left without one cannot run tools.
    _sandbox = None

    def set_sandbox(self, sandbox) -> None:
        """Attach the sandbox this backend's tool calls execute inside."""
        self._sandbox = sandbox

    @property
    def sandbox(self):
        if self._sandbox is None:
            raise RuntimeError(
                "No sandbox attached to this backend. The runner must call "
                "set_sandbox() before start()."
            )
        return self._sandbox

    @abstractmethod
    def start(self, task: str, working_dir: str, system_prompt: str = "") -> None:
        """Start the agent with a task description."""
        ...

    @abstractmethod
    def get_events(self) -> Iterator[CodingAgentEvent]:
        """Yield events as the agent works. Blocks until next event or completion."""
        ...

    @abstractmethod
    def pause(self) -> None:
        """Pause the agent between tool executions."""
        ...

    @abstractmethod
    def resume(self) -> None:
        """Resume a paused agent."""
        ...

    @abstractmethod
    def inject_instruction(self, text: str) -> None:
        """Send an instruction to the agent (appended as user message)."""
        ...

    @abstractmethod
    def stop(self) -> None:
        """Stop the agent."""
        ...

    @abstractmethod
    def get_conversation_history(self) -> List[Dict]:
        """Get the full conversation history."""
        ...

    @abstractmethod
    def get_state(self) -> str:
        """Get the current state: running, paused, completed, error."""
        ...

    def truncate_history(self, to_step: int) -> None:
        """Truncate conversation history to the given step (for rollback)."""
        pass  # Optional, backends that support rollback override this


# Backend registry
BACKEND_REGISTRY: Dict[str, type] = {}


def register_backend(name: str, cls: type) -> None:
    """Register a backend implementation."""
    BACKEND_REGISTRY[name] = cls


def create_backend(backend_type: str, config: dict) -> CodingAgentBackend:
    """Create a backend instance from config."""
    if backend_type not in BACKEND_REGISTRY:
        available = ", ".join(sorted(BACKEND_REGISTRY.keys()))
        raise ValueError(
            f"Unknown backend type '{backend_type}'. Available: {available}"
        )
    cls = BACKEND_REGISTRY[backend_type]
    return cls(config)


def _register_builtin_backends():
    """Register built-in backends. Called on import."""
    try:
        from .coding_agent_backends.anthropic_backend import AnthropicToolUseBackend
        register_backend("anthropic_tool_use", AnthropicToolUseBackend)
    except ImportError:
        logger.debug("Anthropic backend not available (missing anthropic package)")

    try:
        from .coding_agent_backends.ollama_backend import OllamaToolUseBackend
        register_backend("ollama_tool_use", OllamaToolUseBackend)
    except ImportError:
        logger.debug("Ollama backend not available")

    try:
        from .coding_agent_backends.openai_backend import OpenAIToolUseBackend
        register_backend("openai_tool_use", OpenAIToolUseBackend)
    except ImportError:
        logger.debug("OpenAI backend not available (missing openai package)")

    try:
        from .coding_agent_backends.claude_sdk_backend import ClaudeSDKBackend
        register_backend("claude_sdk", ClaudeSDKBackend)
    except ImportError:
        logger.debug("Claude SDK backend not available (missing claude-agent-sdk)")


_register_builtin_backends()


#: How many workspace entries a Glob looks at, and how many it returns.
MAX_GLOB_ENTRIES = 50_000
MAX_GLOB_RESULTS = 2_000


def _glob_matcher(pattern: str):
    """A predicate for "/"-separated relative paths. Each component is matched
    with fnmatch (``*``, ``?``, ``[...]`` within one name) and a ``**``
    component matches zero or more directories.

    Component by component, with the ``**`` positions memoised, so the work
    is bounded by (pattern parts x path parts). A hand-built regular
    expression over the whole path backtracked exponentially on patterns
    such as ``*a*a*a*a*ab``, holding the GIL and stalling the whole server.
    """
    import fnmatch
    parts = [p for p in pattern.split("/") if p not in ("", ".")]
    compiled = []
    for part in parts:
        if part == "**":
            compiled.append(None)
            continue
        try:
            import re
            compiled.append(re.compile(fnmatch.translate(part)).match)
        except re.error as exc:
            from potato.sandbox import SandboxError
            raise SandboxError("Invalid glob pattern %r: %s" % (pattern, exc))

    def closure(states):
        # A "**" may match no directory at all: also stand past it.
        out, stack = set(states), list(states)
        while stack:
            i = stack.pop()
            if i < len(compiled) and compiled[i] is None and i + 1 not in out:
                out.add(i + 1)
                stack.append(i + 1)
        return out

    def matches(rel: str) -> bool:
        # The set of pattern positions reachable after each path component:
        # iterative, so a path thousands of directories deep cannot exhaust
        # the recursion limit, and bounded by (pattern parts x path parts).
        states = closure({0})
        for name in rel.split("/"):
            following = set()
            for i in states:
                if i >= len(compiled):
                    continue
                if compiled[i] is None:          # "**" consumes this directory
                    following.add(i)
                elif compiled[i](name):
                    following.add(i + 1)
            states = closure(following)
            if not states:
                return False
        return len(compiled) in states
    return matches


def glob_workspace(workspace: str, pattern: str,
                   notes: Optional[List[str]] = None) -> List[str]:
    """Workspace-relative paths matching ``pattern``, without following links.

    A walk that hits MAX_GLOB_ENTRIES or MAX_GLOB_RESULTS adds a line to
    ``notes`` saying so, so a cut-short list does not look complete."""
    from potato.sandbox import SandboxError
    pattern = str(pattern or "").replace("\\", "/")
    if not pattern or pattern.startswith("/") or ".." in pattern.split("/"):
        raise SandboxError("Glob patterns are relative to the workspace and may not "
                           "contain '..': %r" % pattern)
    matches = _glob_matcher(pattern)
    root = os.path.realpath(workspace)
    found, seen = [], 0
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d.lower() != ".git")
        rel_dir = os.path.relpath(directory, root)
        for name in sorted(dirs + files):
            seen += 1
            if seen > MAX_GLOB_ENTRIES:
                if notes is not None:
                    notes.append("(stopped after %d entries; narrow the pattern)"
                                 % MAX_GLOB_ENTRIES)
                return sorted(found)
            rel = name if rel_dir == "." else os.path.join(rel_dir, name).replace(os.sep, "/")
            if matches(rel):
                found.append(rel)
                if len(found) >= MAX_GLOB_RESULTS:
                    if notes is not None:
                        notes.append("(stopped at %d matches; narrow the pattern)"
                                     % MAX_GLOB_RESULTS)
                    return sorted(found)
    return sorted(found)
