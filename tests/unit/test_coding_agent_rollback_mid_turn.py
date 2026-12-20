"""Rollback while a tool-use backend is part way through a turn.

The runner's rollback pauses the backend and cuts its history at once, but
pause() only takes effect at the loop's next pause check: the request to
the model, or the tool call, in flight still finishes. Before the fix the
loop then appended its reply or tool result to the cut history (a tool
result whose tool call was gone, which the provider rejects), ran the rest
of the rolled-back turn's tool calls, and numbered later turns past the
history so their events no longer matched it.

Each backend is driven synchronously through ``_run_loop`` with a stub
model; the stub plays the runner's part (pause, truncate, inject, resume)
from inside the call that is in flight.
"""
from types import SimpleNamespace

import pytest

from potato.coding_agent_backend import CodingAgentEventType

# Turn 0 calls one tool, turn 1 two. The rollback lands inside turn 1, back
# to step 0 (the runner passes step_index + 1 to truncate_history), and the
# turn after it ends the session with no tool calls.
SCRIPT = [["t0"], ["t1a", "t1b"], []]


def _rollback(backend):
    """What CodingAgentRunner.replay_from_step(0, instructions=...) does."""
    backend.pause()
    backend.truncate_history(1)
    backend.inject_instruction("try another way")
    backend.resume()


# --- one stub model per backend --------------------------------------------

def _anthropic(monkeypatch, on_request):
    from potato.coding_agent_backends import anthropic_backend as mod

    def reply(tools):
        blocks = [SimpleNamespace(type="tool_use", id=t, name="bash",
                                  input={"command": t}) for t in tools]
        if not tools:
            blocks = [SimpleNamespace(type="text", text="done")]
        for b in blocks:
            b.model_dump = (lambda b=b: {k: v for k, v in vars(b).items()
                                         if k != "model_dump"})
        return SimpleNamespace(content=blocks,
                               stop_reason="tool_use" if tools else "end_turn")

    backend = mod.AnthropicToolUseBackend({"ai_config": {}, "max_turns": 10})
    backend._client = SimpleNamespace(messages=SimpleNamespace(
        create=lambda **kw: reply(on_request())))
    backend._messages = [{"role": "user", "content": "task"}]
    return mod, backend


def _openai(monkeypatch, on_request):
    from potato.coding_agent_backends import openai_backend as mod

    def reply(tools):
        calls = [SimpleNamespace(id=t, function=SimpleNamespace(
            name="bash", arguments='{"command": "%s"}' % t)) for t in tools]
        dumped = {"role": "assistant", "content": "" if tools else "done"}
        if tools:
            dumped["tool_calls"] = [
                {"id": t, "type": "function",
                 "function": {"name": "bash", "arguments": "{}"}} for t in tools]
        msg = SimpleNamespace(content=dumped["content"], tool_calls=calls,
                              model_dump=lambda exclude_none=True: dict(dumped))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    backend = mod.OpenAIToolUseBackend({"ai_config": {}, "max_turns": 10})
    backend._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kw: reply(on_request()))))
    backend._messages = [{"role": "system", "content": "s"},
                         {"role": "user", "content": "task"}]
    return mod, backend


def _ollama(monkeypatch, on_request):
    from potato.coding_agent_backends import ollama_backend as mod

    def post(url, json=None, timeout=None):
        tools = on_request()
        message = {"role": "assistant", "content": "" if tools else "done",
                   "tool_calls": [{"function": {"name": "bash",
                                                "arguments": {"command": t}}}
                                  for t in tools]}
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"message": message})

    monkeypatch.setattr(mod.http_requests, "post", post)
    backend = mod.OllamaToolUseBackend({"ai_config": {}, "max_turns": 10})
    backend._messages = [{"role": "system", "content": "s"},
                         {"role": "user", "content": "task"}]
    return mod, backend


BACKENDS = {"anthropic": _anthropic, "openai": _openai, "ollama": _ollama}
# Messages before turn 0: Anthropic takes the system prompt separately.
INITIAL = {"anthropic": 1, "openai": 2, "ollama": 2}


# --- what a well-formed history looks like -----------------------------------

def _tool_call_ids(msg):
    """Ids of the tool calls an assistant message makes."""
    if isinstance(msg.get("content"), list):  # Anthropic content blocks
        return [b["id"] for b in msg["content"] if b.get("type") == "tool_use"]
    return [c.get("id") or c["function"]["arguments"].get("command")
            for c in msg.get("tool_calls") or []]


def _tool_results(msg):
    """Ids of the tool calls a message answers (None: Ollama sends no id)."""
    if msg["role"] == "tool":
        return [msg.get("tool_call_id")]
    if isinstance(msg.get("content"), list):
        return [b["tool_use_id"] for b in msg["content"]
                if b.get("type") == "tool_result"]
    return []


def _assert_every_result_answers_the_call_before_it(messages):
    open_calls = []
    for msg in messages:
        if msg["role"] == "assistant":
            open_calls = _tool_call_ids(msg)
            continue
        for rid in _tool_results(msg):
            assert open_calls, f"tool result with no tool call before it: {msg}"
            if rid is not None:
                assert rid in open_calls, f"{rid} answers no open call {open_calls}"
            open_calls = open_calls[1:] if rid is None else [
                c for c in open_calls if c != rid]


# --- the tests -----------------------------------------------------------------

def _drive(monkeypatch, name, rollback_during):
    """Run SCRIPT, rolling back from inside turn 1's request or first tool."""
    requests = iter(SCRIPT)
    holder = {}

    def on_request():
        tools = next(requests)
        if rollback_during == "request" and tools == ["t1a", "t1b"]:
            _rollback(holder["backend"])
        return tools

    mod, backend = BACKENDS[name](monkeypatch, on_request)
    holder["backend"] = backend
    ran = []

    def execute_tool(tool, inp, sandbox):
        ran.append(inp["command"])
        if rollback_during == "tool" and inp["command"] == "t1a":
            _rollback(backend)
        return "out-" + inp["command"]

    monkeypatch.setattr(mod, "execute_tool", execute_tool)
    backend.set_sandbox(object())
    backend._state = "running"
    backend._run_loop()
    return backend, ran


@pytest.mark.parametrize("rollback_during", ["tool", "request"])
@pytest.mark.parametrize("name", sorted(BACKENDS))
def test_a_turn_cut_by_a_rollback_leaves_nothing_behind(monkeypatch, name,
                                                        rollback_during):
    backend, ran = _drive(monkeypatch, name, rollback_during)
    assert backend._state == "completed"

    # The rest of the rolled-back turn never runs against restored files.
    assert "t1b" not in ran
    assert ran == (["t0", "t1a"] if rollback_during == "tool" else ["t0"])

    msgs = backend._messages
    _assert_every_result_answers_the_call_before_it(msgs)
    # The opening messages, turn 0 (assistant + result), then the injected
    # instruction opening the turn that replaced turn 1, and its answer.
    n = INITIAL[name]
    assert len(msgs) == n + 4
    assert msgs[n]["role"] == "assistant" and _tool_call_ids(msgs[n]) == ["t0"]
    assert msgs[n + 2] == {"role": "user", "content": "try another way"}
    assert msgs[n + 3]["role"] == "assistant" and not _tool_call_ids(msgs[n + 3])
    assert "out-t1a" not in str(msgs)


@pytest.mark.parametrize("rollback_during", ["tool", "request"])
@pytest.mark.parametrize("name", sorted(BACKENDS))
def test_turns_after_a_rollback_are_numbered_from_the_history(monkeypatch, name,
                                                              rollback_during):
    backend, _ = _drive(monkeypatch, name, rollback_during)
    ends = [e for e in backend._events
            if e.event_type == CodingAgentEventType.TURN_END]
    assert [e.data["turn_index"] for e in ends] == [0, 1]
    assert len(backend._turn_starts) == 2
    complete = [e for e in backend._events
                if e.event_type == CodingAgentEventType.COMPLETE]
    assert complete[-1].data["total_turns"] == 2
    # Nothing from the cut turn survives in the event log either.
    assert not any(e.data.get("tool") and e.data.get("input", {}).get("command")
                   in ("t1a", "t1b") for e in backend._events)

    # A second rollback, to before the replacement turn, cuts it.
    backend.truncate_history(1)
    msgs = backend._messages
    assert len(msgs) == INITIAL[name] + 2
    assert "out-t0" in str(msgs[-1]) and "try another way" not in str(msgs)
    assert not any(e.data.get("turn_index", -1) >= 1 for e in backend._events)
