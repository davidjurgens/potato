"""
OpenAI Tool Use Backend

Custom coding-agent loop using any OpenAI-compatible chat-completions
server (OpenAI, vLLM, llama.cpp, etc.) with function/tool calling.

vLLM ignores the API key but the OpenAI SDK rejects an empty string, so
a non-empty placeholder is substituted for local servers. A configured
base_url is honored and normalized to the ".../v1" form the SDK expects
(accepts either the server root or an explicit "/v1" base_url).
"""

import json
import logging
import threading
from typing import Dict, List

from ..coding_agent_backend import (
    CodingAgentBackend,
    CodingAgentEventType,
    CODING_TOOLS,
    ToolUseLoopMixin,
    execute_tool,
)

logger = logging.getLogger(__name__)


def _to_openai_tools(tools: list) -> list:
    """CODING_TOOLS is in Anthropic shape ({name, description,
    input_schema}); the OpenAI/vLLM API needs
    {type:"function", function:{name, description, parameters}}."""
    converted = []
    for t in tools:
        if t.get("type") == "function" and "function" in t:
            converted.append(t)  # already OpenAI shape
            continue
        converted.append({
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object", "properties": {}}),
            },
        })
    return converted


def _normalize_base_url(raw: str) -> str:
    """The OpenAI SDK appends '/chat/completions' to base_url, so bare host
    URLs (vLLM/local servers) need the conventional '/v1' suffix. URLs that
    already carry a path (e.g. Gemini's /v1beta/openai/) are left intact."""
    if not raw:
        return raw
    from urllib.parse import urlparse
    u = raw.rstrip("/")
    if not urlparse(u).path:
        u = u + "/v1"
    return u


class OpenAIToolUseBackend(ToolUseLoopMixin, CodingAgentBackend):
    """Agent loop using an OpenAI-compatible API with tool calling."""

    def __init__(self, config: dict):
        self._config = config
        from potato.ai.ai_endpoint import without_unresolved_api_key
        ai = without_unresolved_api_key(config.get("ai_config", {}))
        self._model = ai.get("model", "gpt-4o-mini")
        self._base_url = _normalize_base_url(ai.get("base_url", "")) or None
        # vLLM/local servers ignore the key; SDK requires non-empty.
        import os
        self._api_key = (
            ai.get("api_key")
            or os.environ.get("OPENAI_API_KEY")
            or "EMPTY"
        )
        self._max_tokens = ai.get("max_tokens", 8192)
        self._temperature = ai.get("temperature", 0.3)
        self._timeout = ai.get("timeout", 120)
        self._max_turns = config.get("max_turns", 50)
        self._tools = _to_openai_tools(CODING_TOOLS)

        self._state = "idle"
        self._working_dir = ""
        self._messages: List[Dict] = []
        self._reset_loop_state()
        self._system_prompt = ""
        self._events: list = []
        self._event_idx = 0
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._stop_flag = False
        self._instruction_queue: list = []
        self._lock = threading.Lock()
        self._client = None

    def _get_client(self):
        if self._client is not None:
            return self._client
        from openai import OpenAI

        kwargs = {"api_key": self._api_key, "timeout": self._timeout}
        if self._base_url:
            kwargs["base_url"] = self._base_url
        self._client = OpenAI(**kwargs)
        return self._client

    def start(self, task: str, working_dir: str, system_prompt: str = "") -> None:
        self._working_dir = working_dir
        self._system_prompt = system_prompt or (
            "You are a coding agent. You have access to tools for reading, "
            "editing, and creating files, running bash commands, and searching code. "
            "Use these tools to complete the task. When you are done, stop calling tools "
            "and summarize what you did."
        )
        self._messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": task},
        ]
        self._reset_loop_state()
        self._state = "running"
        self._stop_flag = False
        self._events = []
        self._event_idx = 0

        self._start_loop()

    def _run_loop(self):
        """Main agent loop using the OpenAI chat API with tools.

        Every append and emit for a turn goes through ``gen``: a rollback
        that cuts the turn while it runs makes them no-ops, and the loop
        starts the next turn from the cut history (see ToolUseLoopMixin).
        """
        self._loop_began()
        try:
            client = self._get_client()
            while not self._stop_flag:
                self._pause_event.wait()
                if self._stop_flag:
                    break
                if len(self._turn_starts) >= self._max_turns:
                    break

                # Opens the turn; an injected instruction is its first message
                turn_index, gen = self._begin_turn()

                self._emit_for(gen, CodingAgentEventType.THINKING, {
                    "turn_index": turn_index,
                    "text": "Thinking...",
                })

                try:
                    resp = client.chat.completions.create(
                        model=self._model,
                        messages=self._messages,
                        tools=self._tools,
                        tool_choice="auto",
                        max_tokens=self._max_tokens,
                        temperature=self._temperature,
                    )
                except Exception as e:
                    # Includes models/servers that don't support tools --
                    # surface a clear error instead of stalling the loop.
                    self._fail(f"OpenAI-compatible request failed: {e}")
                    return

                if not self._turn_is_current(gen):
                    continue  # rolled back while the model was answering

                choice = resp.choices[0].message
                content = choice.content or ""
                tool_calls_raw = choice.tool_calls or []

                if content:
                    self._emit_for(gen, CodingAgentEventType.THINKING, {
                        "turn_index": turn_index,
                        "text": content,
                    })

                # Append the assistant message verbatim (must include
                # tool_calls so the following tool messages pair by id).
                try:
                    assistant_msg = choice.model_dump(exclude_none=True)
                except Exception:
                    assistant_msg = {"role": "assistant", "content": content}
                if not self._append_message(gen, assistant_msg):
                    continue

                tool_calls = []
                for tc_raw in tool_calls_raw:
                    if self._stop_flag:
                        break
                    self._pause_event.wait()
                    if self._stop_flag or not self._turn_is_current(gen):
                        break

                    fn = tc_raw.function
                    tool_name = fn.name or "unknown"
                    raw_args = fn.arguments
                    if isinstance(raw_args, str):
                        try:
                            tool_input = json.loads(raw_args) if raw_args else {}
                        except json.JSONDecodeError:
                            tool_input = {"command": raw_args}
                    elif isinstance(raw_args, dict):
                        tool_input = raw_args
                    else:
                        tool_input = {}

                    self._emit_for(gen, CodingAgentEventType.TOOL_CALL_START, {
                        "turn_index": turn_index,
                        "tool": tool_name,
                        "input": tool_input,
                    })

                    output = execute_tool(tool_name, tool_input, self.sandbox)
                    if not self._turn_is_current(gen):
                        break
                    output_type = self._classify_output_type(tool_name)

                    tc = {
                        "tool": tool_name,
                        "input": tool_input,
                        "output": output,
                        "output_type": output_type,
                    }
                    tool_calls.append(tc)

                    self._emit_for(gen, CodingAgentEventType.TOOL_CALL_END, {
                        "turn_index": turn_index,
                        "tool_index": len(tool_calls) - 1,
                        **tc,
                    })

                    # OpenAI requires the tool result to reference the
                    # originating tool_call_id.
                    if not self._append_message(gen, {
                        "role": "tool",
                        "tool_call_id": tc_raw.id,
                        "content": output,
                    }):
                        break

                if not self._emit_for(gen, CodingAgentEventType.TURN_END, {
                    "turn_index": turn_index,
                    "content": content,
                    "tool_calls": tool_calls,
                }):
                    continue

                if not tool_calls_raw:
                    if self._end_loop():
                        return

            self._end_loop()  # stopped, or out of turns

        except Exception as e:
            logger.exception("OpenAI agent loop error")
            self._fail(str(e))

    def _classify_output_type(self, tool_name: str) -> str:
        name = tool_name.lower()
        if name in ("bash", "terminal", "shell"):
            return "terminal"
        if name in ("edit", "replace"):
            return "diff"
        return "code"
