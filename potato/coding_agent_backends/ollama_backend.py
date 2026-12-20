"""
Ollama Tool Use Backend

Custom agent loop using Ollama's API with local models.
No API key required — fully local execution.
Uses Ollama's tool/function calling support.
"""

import json
import logging
import threading
from typing import Any, Dict, List, Optional

import requests as http_requests

from ..coding_agent_backend import (
    CodingAgentBackend,
    CodingAgentEventType,
    CODING_TOOLS_OLLAMA,
    CODING_TOOLS,
    ToolUseLoopMixin,
    execute_tool,
)

logger = logging.getLogger(__name__)


class OllamaToolUseBackend(ToolUseLoopMixin, CodingAgentBackend):
    """Agent loop using Ollama API with tool/function calling."""

    def __init__(self, config: dict):
        self._config = config
        ai = config.get("ai_config", {})
        self._model = ai.get("model", "qwen2.5-coder:14b")
        self._base_url = ai.get("base_url", "http://localhost:11434")
        self._max_tokens = ai.get("max_tokens", 8192)
        self._temperature = ai.get("temperature", 0.3)
        self._max_turns = config.get("max_turns", 50)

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
        """Main agent loop using Ollama's chat API with tools.

        Every append and emit for a turn goes through ``gen``: a rollback
        that cuts the turn while it runs makes them no-ops, and the loop
        starts the next turn from the cut history (see ToolUseLoopMixin).
        """
        self._loop_began()
        try:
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

                # Query Ollama
                try:
                    resp = http_requests.post(
                        f"{self._base_url}/api/chat",
                        json={
                            "model": self._model,
                            "messages": self._messages,
                            "tools": CODING_TOOLS_OLLAMA,
                            "stream": False,
                            "options": {
                                "num_predict": self._max_tokens,
                                "temperature": self._temperature,
                            },
                        },
                        timeout=120,
                    )
                    resp.raise_for_status()
                    result = resp.json()
                except Exception as e:
                    self._fail(f"Ollama error: {e}")
                    return

                if not self._turn_is_current(gen):
                    continue  # rolled back while the model was answering

                message = result.get("message", {})
                content = message.get("content", "")
                tool_calls_raw = message.get("tool_calls", [])

                # Emit thinking
                if content:
                    self._emit_for(gen, CodingAgentEventType.THINKING, {
                        "turn_index": turn_index,
                        "text": content,
                    })

                # Add assistant message to history
                if not self._append_message(gen, message):
                    continue

                # Execute tool calls
                tool_calls = []
                for tc_raw in tool_calls_raw:
                    if self._stop_flag:
                        break
                    self._pause_event.wait()
                    if self._stop_flag or not self._turn_is_current(gen):
                        break

                    func = tc_raw.get("function", {})
                    tool_name = func.get("name", "unknown")
                    tool_input = func.get("arguments", {})
                    if isinstance(tool_input, str):
                        try:
                            tool_input = json.loads(tool_input)
                        except json.JSONDecodeError:
                            tool_input = {"command": tool_input}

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

                    # Add tool result to messages (Ollama format)
                    if not self._append_message(gen, {
                        "role": "tool",
                        "content": output,
                    }):
                        break

                # Emit turn_end
                if not self._emit_for(gen, CodingAgentEventType.TURN_END, {
                    "turn_index": turn_index,
                    "content": content,
                    "tool_calls": tool_calls,
                }):
                    continue

                # If no tool calls, agent is done (unless told more meanwhile)
                if not tool_calls_raw:
                    if self._end_loop():
                        return

            self._end_loop()  # stopped, or out of turns

        except Exception as e:
            logger.exception("Ollama agent loop error")
            self._fail(str(e))

    def _classify_output_type(self, tool_name: str) -> str:
        name = tool_name.lower()
        if name in ("bash", "terminal", "shell"):
            return "terminal"
        if name in ("edit", "replace"):
            return "diff"
        return "code"
