"""OpenAIToolUseBackend.truncate_history, used by coding-agent step rollback."""
from types import SimpleNamespace

from potato.coding_agent_backends import openai_backend as mod
from potato.coding_agent_backends.openai_backend import OpenAIToolUseBackend


class _Reply:
    """A chat completion whose assistant message calls one tool."""

    def __init__(self, n):
        call = SimpleNamespace(
            id=f"call_{n}",
            function=SimpleNamespace(name="bash", arguments='{"command": "ls"}'))
        self.choices = [SimpleNamespace(message=SimpleNamespace(
            content="", tool_calls=[call],
            model_dump=lambda exclude_none=True, n=n: {
                "role": "assistant",
                "tool_calls": [{"id": f"call_{n}", "type": "function",
                                "function": {"name": "bash",
                                             "arguments": '{"command": "ls"}'}}]}))]


def test_truncate_drops_rolled_back_turns_from_the_conversation(monkeypatch):
    """Rolling back to step 1 must also remove the later turns' assistant
    tool_calls and tool results, otherwise the model keeps seeing (and
    building on) work that was undone. An injected instruction makes turn 0
    three messages long, so a fixed 1 + 2*turns cut would split a pair."""
    monkeypatch.setattr(mod, "execute_tool", lambda name, inp, sandbox: "out")
    replies = iter(_Reply(n) for n in range(3))
    backend = OpenAIToolUseBackend({"ai_config": {}, "max_turns": 3})
    backend.set_sandbox(object())
    backend._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kw: next(replies))))
    backend._messages = [{"role": "user", "content": "task"}]
    backend._instruction_queue = ["also check the tests"]
    backend._run_loop()
    # task + (instruction, assistant, tool) + 2 * (assistant, tool)
    assert len(backend._messages) == 1 + 3 + 2 + 2

    backend.truncate_history(2)

    msgs = backend._messages
    assert len(msgs) == 1 + 3 + 2
    assert msgs[-2]["role"] == "assistant" and msgs[-1]["role"] == "tool"
    assert msgs[-1]["tool_call_id"] == msgs[-2]["tool_calls"][0]["id"]
