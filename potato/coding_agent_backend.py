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
