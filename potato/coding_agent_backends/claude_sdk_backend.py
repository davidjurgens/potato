"""
Claude Agent SDK Backend

Runs Claude Code through the official Agent SDK (``claude-agent-sdk``), which
starts the bundled Claude Code CLI as a subprocess in the session's workspace.
Claude Code then uses its own tools (Read, Edit, Bash, ...) and picks up any
CLAUDE.md, hooks and MCP servers in that directory.

Because those tools run in the Claude Code process, not through Potato's tool
executor, they do not run inside a container or bubblewrap sandbox. The backend
therefore refuses to start unless ``sandbox_mode`` is ``trusted``.

Settings it reads, as the other backends do:

- ``ai_config.model``: the Claude model (Claude Code's default when unset).
- ``ai_config.api_key``: passed to Claude Code as ``ANTHROPIC_API_KEY``.
- ``max_turns``: Claude Code's ``max_turns``.
- the session's system prompt: appended to Claude Code's own system prompt,
  which carries its tool instructions.

An injected instruction is sent as the next user message once the agent's
current reply ends, in the same conversation.

Requires: pip install claude-agent-sdk
"""

import asyncio
import logging
import threading
import time
from typing import Any, Dict, Iterator, List, Optional

from ..coding_agent_backend import (
    CodingAgentBackend,
    CodingAgentEvent,
    CodingAgentEventType,
)

logger = logging.getLogger(__name__)

INSTALL_HINT = "The claude_sdk backend needs claude-agent-sdk: pip install claude-agent-sdk"


class ClaudeSDKUnavailable(RuntimeError):
    """The backend cannot run: the SDK is missing or the sandbox is isolated."""


def _sdk():
    try:
        import claude_agent_sdk
    except ImportError:
        raise ClaudeSDKUnavailable(INSTALL_HINT) from None
    return claude_agent_sdk


class ClaudeSDKBackend(CodingAgentBackend):
    """Backend using the Claude Agent SDK's ``ClaudeSDKClient``."""

    def __init__(self, config: dict):
        from potato.ai.ai_endpoint import without_unresolved_api_key
        self._config = config
        ai = without_unresolved_api_key(config.get("ai_config") or {})
        self._model: Optional[str] = ai.get("model") or None
        self._api_key: str = ai.get("api_key") or ""
        self._max_turns: int = config.get("max_turns", 50)
        self._system_prompt = ""
        self._state = "idle"
        self._working_dir = ""
        self._events: list = []
        self._event_idx = 0
        self._lock = threading.Lock()
        self._stop_flag = False
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._instruction_queue: List[str] = []
        #: False once the conversation will take no further message. Set
        #: under the lock in the same step that finds the queue empty, so an
        #: instruction is either sent or refused, never accepted and dropped.
        self._accepting = True
        self._messages: List[Dict] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client = None

    # -- setup -------------------------------------------------------------

    def options(self):
        """The ``ClaudeAgentOptions`` the session runs with."""
        sdk = _sdk()
        kwargs: Dict[str, Any] = {"cwd": self._working_dir, "max_turns": self._max_turns}
        if self._model:
            kwargs["model"] = self._model
        if self._system_prompt:
            kwargs["system_prompt"] = {"type": "preset", "preset": "claude_code",
                                       "append": self._system_prompt}
        if self._api_key:
            kwargs["env"] = {"ANTHROPIC_API_KEY": self._api_key}
        return sdk.ClaudeAgentOptions(**kwargs)

    def start(self, task: str, working_dir: str, system_prompt: str = "") -> None:
        _sdk()
        if getattr(self.sandbox, "is_isolated", True):
            raise ClaudeSDKUnavailable(
                "The claude_sdk backend runs Claude Code's own tools on this host, "
                "outside the %r sandbox. Use sandbox_mode: trusted (with "
                "acknowledge_untrusted_code_execution: true), or another backend "
                "with a container or bubblewrap sandbox."
                % getattr(self.sandbox, "name", "isolated"))
        self._working_dir = working_dir
        self._system_prompt = system_prompt or ""
        self._state = "running"
        self._stop_flag = False
        self._events = []
        self._event_idx = 0
        self._messages = [{"role": "user", "content": task}]
        thread = threading.Thread(target=self._run, args=(task,), daemon=True)
        thread.start()

    def _run(self, task: str) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._session(task))
        except Exception as e:  # noqa: BLE001 - reported as an ERROR event
            logger.exception("Claude SDK backend error")
            self._finish("error", CodingAgentEventType.ERROR, {"message": str(e)})
        finally:
            self._loop = None
            loop.close()

    # -- the conversation ----------------------------------------------------

    async def _session(self, task: str) -> None:
        sdk = _sdk()
        turn = _Turn()
        turn_index = 0
        prompt: Optional[str] = task
        async with sdk.ClaudeSDKClient(options=self.options()) as client:
            self._client = client
            while prompt is not None and not self._stop_flag:
                await client.query(prompt)
                prompt = None
                async for message in client.receive_response():
                    await asyncio.get_running_loop().run_in_executor(
                        None, self._pause_event.wait)
                    if self._stop_flag:
                        break
                    if isinstance(message, sdk.AssistantMessage):
                        if turn.starts_new(message.message_id):
                            turn_index = self._end_turn(turn, turn_index)
                        turn.message_id = message.message_id
                        for block in message.content:
                            if isinstance(block, sdk.TextBlock):
                                turn.text.append(block.text)
                                self._emit(CodingAgentEventType.THINKING,
                                           {"turn_index": turn_index, "text": block.text})
                            elif isinstance(block, sdk.ToolUseBlock):
                                turn.pending[block.id] = (block.name, block.input or {})
                                self._emit(CodingAgentEventType.TOOL_CALL_START, {
                                    "turn_index": turn_index, "tool": block.name,
                                    "input": block.input or {}})
                    elif isinstance(message, sdk.UserMessage) and isinstance(message.content, list):
                        for block in message.content:
                            if not isinstance(block, sdk.ToolResultBlock):
                                continue
                            name, tool_input = turn.pending.pop(block.tool_use_id, ("", {}))
                            tc = {"tool": name, "input": tool_input,
                                  "output": _result_text(block.content),
                                  "output_type": self._classify_output_type(name)}
                            turn.tool_calls.append(tc)
                            self._emit(CodingAgentEventType.TOOL_CALL_END, {
                                "turn_index": turn_index,
                                "tool_index": len(turn.tool_calls) - 1, **tc})
                    elif isinstance(message, sdk.ResultMessage):
                        if turn.has_content():
                            turn_index = self._end_turn(turn, turn_index)
                        if message.is_error:
                            self._finish("error", CodingAgentEventType.ERROR, {
                                "message": message.result or message.subtype})
                            return
                        if message.result:
                            self._messages.append({"role": "assistant",
                                                   "content": message.result})
                with self._lock:
                    if self._instruction_queue and not self._stop_flag:
                        prompt = self._instruction_queue.pop(0)
                    else:
                        self._accepting = False
                if prompt is not None:
                    self._messages.append({"role": "user", "content": prompt})
            self._client = None
        if turn.has_content():
            turn_index = self._end_turn(turn, turn_index)
        if self._state != "error":
            self._finish("completed", CodingAgentEventType.COMPLETE,
                         {"total_turns": turn_index})

    def _finish(self, state: str, event_type: CodingAgentEventType, data: dict) -> None:
        # The event first: get_events() stops at a finished state once the
        # queue is empty, so a state set first could end it before the event.
        with self._lock:
            self._accepting = False
        self._emit(event_type, data)
        self._state = state

    def _end_turn(self, turn: "_Turn", turn_index: int) -> int:
        content = "\n".join(turn.text)
        self._emit(CodingAgentEventType.TURN_END, {
            "turn_index": turn_index, "content": content,
            "tool_calls": list(turn.tool_calls)})
        self._messages.append({"role": "assistant", "content": content,
                               "tool_calls": list(turn.tool_calls)})
        turn.reset()
        return turn_index + 1

    def _classify_output_type(self, tool_name: str) -> str:
        name = (tool_name or "").lower()
        if name in ("bash", "terminal", "shell"):
            return "terminal"
        if name in ("edit", "replace", "multiedit"):
            return "diff"
        return "code"

    # -- events and control ----------------------------------------------------

    def _emit(self, event_type: CodingAgentEventType, data: dict):
        event = CodingAgentEvent(event_type=event_type, timestamp=time.time(), data=data)
        with self._lock:
            self._events.append(event)

    def get_events(self) -> Iterator[CodingAgentEvent]:
        while True:
            with self._lock:
                if self._event_idx < len(self._events):
                    event = self._events[self._event_idx]
                    self._event_idx += 1
                    yield event
                    if event.event_type in (CodingAgentEventType.COMPLETE, CodingAgentEventType.ERROR):
                        return
                    continue
            if self._state in ("completed", "error"):
                return
            time.sleep(0.1)

    def pause(self) -> None:
        self._pause_event.clear()
        self._state = "paused"

    def resume(self) -> None:
        self._state = "running"
        self._pause_event.set()

    def accepts_instructions(self) -> bool:
        """Whether an instruction can still reach the agent: not once the
        Claude Code conversation has ended."""
        return self._accepting and self._state not in ("completed", "error")

    def inject_instruction(self, text: str) -> None:
        """Queue *text* as the next user message, sent when the current reply ends."""
        with self._lock:
            if not self.accepts_instructions():
                raise RuntimeError("The Claude Code session has ended; start a new one.")
            self._instruction_queue.append(text)

    def stop(self) -> None:
        with self._lock:
            self._accepting = False
        self._stop_flag = True
        self._pause_event.set()
        client, loop = self._client, self._loop
        if client is not None and loop is not None and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(client.interrupt(), loop)
            except Exception:  # noqa: BLE001 - stopping must not raise
                pass
        self._state = "completed"

    def get_conversation_history(self) -> List[Dict]:
        with self._lock:
            return list(self._messages)

    def get_state(self) -> str:
        return self._state


class _Turn:
    """One assistant message and the results of the tools it called."""

    def __init__(self):
        self.message_id: Optional[str] = None
        #: Tool calls waiting for their result, by tool_use id. Kept across
        #: turns: a result belongs to the call, wherever the turn boundary fell.
        self.pending: Dict[str, tuple] = {}
        self.reset()

    def reset(self):
        self.text: List[str] = []
        self.tool_calls: List[Dict] = []

    def starts_new(self, message_id: Optional[str]) -> bool:
        """Whether an assistant message with *message_id* begins a new turn:
        it has a different id, or, without ids, it follows tool results."""
        if not self.has_content():
            return False
        if message_id is not None and self.message_id is not None:
            return message_id != self.message_id
        return bool(self.tool_calls)

    def has_content(self) -> bool:
        return bool(self.text or self.tool_calls)


def _result_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "text":
            parts.append(str(part.get("text", "")))
        else:
            parts.append(str(part))
    return "\n".join(parts)
