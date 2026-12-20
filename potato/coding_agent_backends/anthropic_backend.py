"""
Anthropic Tool Use Backend

Custom agent loop using the Anthropic Messages API with tool_use.
Defines Read/Edit/Write/Bash/Grep/Glob tools and executes them
in the working directory.
"""

import json
import logging
import threading
from typing import Any, Dict, List, Optional

from ..ai.anthropic_models import (DEFAULT_SONNET_MODEL, refusal_category,
                                   sampling_kwargs, thinking_kwargs)

from ..coding_agent_backend import (
    CodingAgentBackend,
    CodingAgentEventType,
    CODING_TOOLS,
    ToolUseLoopMixin,
    execute_tool,
)

logger = logging.getLogger(__name__)


class AnthropicToolUseBackend(ToolUseLoopMixin, CodingAgentBackend):
    """Agent loop using Anthropic Messages API with tool_use."""

    def __init__(self, config: dict):
        self._config = config
        from potato.ai.ai_endpoint import without_unresolved_api_key
        ai = without_unresolved_api_key(config.get("ai_config", {}))
        self._model = ai.get("model", DEFAULT_SONNET_MODEL)
        self._api_key = ai.get("api_key", "")
        self._max_tokens = ai.get("max_tokens", 8192)
        self._temperature = ai.get("temperature", 0.3)
        self._temperature_set = "temperature" in ai
        self._max_turns = config.get("max_turns", 50)

        self._state = "idle"
        self._working_dir = ""
        self._messages: List[Dict] = []
        self._reset_loop_state()
        self._system_prompt = ""
        self._events: list = []
        self._event_idx = 0
        self._pause_event = threading.Event()
        self._pause_event.set()  # Not paused initially
        self._stop_flag = False
        self._instruction_queue: list = []
        self._lock = threading.Lock()
        self._client = None

    def start(self, task: str, working_dir: str, system_prompt: str = "") -> None:
        self._working_dir = working_dir
        self._system_prompt = system_prompt or (
            "You are a coding agent. You have access to tools for reading, "
            "editing, and creating files, running bash commands, and searching code. "
            "Use these tools to complete the task. When you are done, stop calling tools "
            "and summarize what you did."
        )
        self._messages = [{"role": "user", "content": task}]
        self._reset_loop_state()
        self._state = "running"
        self._stop_flag = False
        self._events = []
        self._event_idx = 0

        # Initialize Anthropic client
        try:
            import anthropic
            self._client = anthropic.Anthropic(api_key=self._api_key or None)
        except ImportError:
            self._fail("anthropic package not installed")
            return

        self._start_loop()

    def _run_loop(self):
        """Main agent loop: query LLM → execute tools → repeat.

        Every append and emit for a turn goes through ``gen``: a rollback
        that cuts the turn while it runs makes them no-ops, and the loop
        starts the next turn from the cut history (see ToolUseLoopMixin).
        """
        self._loop_began()
        try:
            while not self._stop_flag:
                # Check for pause
                self._pause_event.wait()
                if self._stop_flag:
                    break
                if len(self._turn_starts) >= self._max_turns:
                    break

                # Opens the turn; an injected instruction is its first message
                turn_index, gen = self._begin_turn()

                # Convert tools to Anthropic format
                tools = [
                    {"name": t["name"], "description": t["description"],
                     "input_schema": t["input_schema"]}
                    for t in CODING_TOOLS
                ]

                # Query LLM
                self._emit_for(gen, CodingAgentEventType.THINKING, {
                    "turn_index": turn_index,
                    "text": "Thinking...",
                })

                try:
                    response = self._client.messages.create(
                        model=self._model,
                        max_tokens=self._max_tokens,
                        system=self._system_prompt,
                        **sampling_kwargs(self._model, self._temperature,
                                          explicit=self._temperature_set),
                        **thinking_kwargs(self._model),
                        messages=self._messages,
                        tools=tools,
                    )
                except Exception as e:
                    self._fail(str(e))
                    return

                if not self._turn_is_current(gen):
                    continue  # rolled back while the model was answering

                if response.stop_reason == "refusal":
                    self._fail("The model declined the request "
                               f"(category={refusal_category(response)}).")
                    return

                # Process response
                reasoning_parts = []
                tool_calls = []
                tool_use_blocks = []

                for block in response.content:
                    if block.type == "text":
                        reasoning_parts.append(block.text)
                        self._emit_for(gen, CodingAgentEventType.THINKING, {
                            "turn_index": turn_index,
                            "text": block.text,
                        })
                    elif block.type == "thinking" and getattr(block, "thinking", ""):
                        # Summarized thinking, including the notes current
                        # models write between tool calls.
                        reasoning_parts.append(block.thinking)
                        self._emit_for(gen, CodingAgentEventType.THINKING, {
                            "turn_index": turn_index,
                            "text": block.thinking,
                        })
                    elif block.type == "tool_use":
                        tool_use_blocks.append(block)

                # Add assistant message to history
                if not self._append_message(gen, {
                    "role": "assistant",
                    "content": [b.model_dump() for b in response.content],
                }):
                    continue

                # Execute tool calls
                tool_results = []
                for block in tool_use_blocks:
                    if self._stop_flag:
                        break

                    # Check for pause between tool executions
                    self._pause_event.wait()
                    if self._stop_flag or not self._turn_is_current(gen):
                        break

                    tool_name = block.name
                    tool_input = block.input if isinstance(block.input, dict) else {}

                    self._emit_for(gen, CodingAgentEventType.TOOL_CALL_START, {
                        "turn_index": turn_index,
                        "tool": tool_name,
                        "input": tool_input,
                    })

                    # Execute the tool
                    output = execute_tool(tool_name, tool_input, self.sandbox)
                    if not self._turn_is_current(gen):
                        break

                    # Classify output type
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

                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": output,
                    })

                # Add tool results to history
                if tool_results and not self._append_message(gen, {
                    "role": "user",
                    "content": tool_results,
                }):
                    continue

                # Emit turn_end
                if not self._emit_for(gen, CodingAgentEventType.TURN_END, {
                    "turn_index": turn_index,
                    "content": "\n".join(reasoning_parts),
                    "tool_calls": tool_calls,
                }):
                    continue

                # If no tool calls, the agent is done
                if not tool_use_blocks or response.stop_reason == "end_turn":
                    if self._end_loop():
                        return

            self._end_loop()  # stopped, or out of turns

        except Exception as e:
            logger.exception("Agent loop error")
            self._fail(str(e))

    def _classify_output_type(self, tool_name: str) -> str:
        name = tool_name.lower()
        if name in ("bash", "terminal", "shell"):
            return "terminal"
        if name in ("edit", "replace"):
            return "diff"
        if name in ("read", "grep", "glob", "search", "write"):
            return "code"
        return "generic"
