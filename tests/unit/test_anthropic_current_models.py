"""Anthropic call sites work against current Claude models.

Two properties of models released after Claude 4.6 broke every hand-built
Messages request in potato:

* ``temperature`` returns HTTP 400 (Sonnet 5.5, Opus 4.7+, Fable, ...),
  and every call site sent one.
* Thinking is on by default, so ``content[0]`` can be a ``thinking`` block
  with no ``.text``.

The call-site tests run the real SDK over a mock transport and read the
request body it put on the wire.
"""

import importlib
import json
import logging

import pytest

anthropic = pytest.importorskip("anthropic")

from potato.ai import anthropic_models
from potato.ai.anthropic_models import (accepts_sampling_params, response_text,
                                        sampling_kwargs)


# ---------------------------------------------------------------------------
# The model table
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("model", [
    "claude-sonnet-4-20250514",
    "claude-sonnet-4-5",
    "claude-sonnet-4-6",
    "claude-opus-4-1-20250805",
    "claude-opus-4-6",
    "claude-haiku-4-5-20251001",
    "claude-3-5-sonnet-20241022",
    "claude-3-opus-20240229",
    "claude-haiku-3-5",
    "anthropic.claude-3-5-sonnet-20240620-v1:0",   # Bedrock
    "claude-sonnet-4@20250514",                      # Vertex
    "anthropic/claude-3-5-sonnet",                   # OpenRouter
    "gemma3:4b",                                     # not Claude at all
    "",
])
def test_models_up_to_4_6_take_temperature(model):
    assert accepts_sampling_params(model)


@pytest.mark.parametrize("model", [
    "claude-sonnet-5-5",
    "claude-sonnet-5",
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-opus-5",
    "claude-opus-5-5",
    "claude-haiku-5-5",
    "claude-fable-5-2",
    "claude-mythos-5-2",
    "us.anthropic.claude-opus-5-5",
    "claude-sonnet-6",          # unreleased: newer than 4.6, so omit
])
def test_later_models_do_not(model):
    assert not accepts_sampling_params(model)


def test_a_dropped_temperature_the_config_set_is_logged_once(caplog):
    anthropic_models._warned_models.discard("claude-opus-5-5")
    with caplog.at_level(logging.WARNING, logger="potato.ai.anthropic_models"):
        assert sampling_kwargs("claude-opus-5-5", 0.2, explicit=True) == {}
        assert sampling_kwargs("claude-opus-5-5", 0.2, explicit=True) == {}
    hits = [r for r in caplog.records if "temperature" in r.getMessage()]
    assert len(hits) == 1
    assert "claude-opus-5-5" in hits[0].getMessage()


def test_a_dropped_default_temperature_is_not_logged(caplog):
    anthropic_models._warned_models.discard("claude-sonnet-5-5")
    with caplog.at_level(logging.WARNING, logger="potato.ai.anthropic_models"):
        assert sampling_kwargs("claude-sonnet-5-5", 0.3, explicit=False) == {}
    assert not caplog.records


@pytest.mark.parametrize("sdk_takes_it, expected", [
    (True, {"temperature": 0.3}),                    # anthropic 0.x
    (False, {"extra_body": {"temperature": 0.3}}),   # 1.x and later
])
def test_an_older_model_keeps_the_value(monkeypatch, sdk_takes_it, expected):
    monkeypatch.setattr(anthropic_models, "_sdk_takes_temperature",
                        lambda: sdk_takes_it)
    assert sampling_kwargs("claude-sonnet-4-6", 0.3) == expected


def test_the_installed_sdk_accepts_the_sampling_kwargs():
    """Bind against the real signature: anthropic 1.x raised TypeError on a
    bare ``temperature``, which no stubbed client would notice."""
    import inspect
    from anthropic.resources.messages import Messages
    inspect.signature(Messages.create).bind(
        object(), max_tokens=1, messages=[], model="claude-sonnet-4-6",
        **sampling_kwargs("claude-sonnet-4-6", 0.3))


def test_response_text_skips_thinking_and_tool_use():
    class B:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class R:
        content = [B(type="thinking", thinking="", signature="s"),
                   B(type="text", text="hello "),
                   B(type="tool_use", id="t", name="n", input={}),
                   B(type="text", text="world")]

    assert response_text(R()) == "hello world"


# ---------------------------------------------------------------------------
# The three defaults
# ---------------------------------------------------------------------------

def test_the_defaults_name_the_current_sonnet():
    from potato.agent_runner import AgentConfig
    from potato.ai import anthropic_vision_endpoint
    from potato.coding_agent_backends.anthropic_backend import AnthropicToolUseBackend

    assert AgentConfig().model == "claude-sonnet-5-5"
    assert AgentConfig.from_config({}).model == "claude-sonnet-5-5"
    assert anthropic_vision_endpoint.DEFAULT_MODEL == "claude-sonnet-5-5"
    assert AnthropicToolUseBackend({"ai_config": {}})._model == "claude-sonnet-5-5"


# ---------------------------------------------------------------------------
# Call sites, through the real SDK
# ---------------------------------------------------------------------------

THINKING_FIRST = [
    {"type": "thinking", "thinking": "", "signature": "sig"},
    {"type": "text", "text": "the answer"},
]


class Wire:
    """An Anthropic client whose transport records request bodies."""

    def __init__(self, content=THINKING_FIRST, stop_reason="end_turn"):
        self.bodies = []
        sdk_httpx = importlib.import_module(
            anthropic.DefaultHttpxClient.__mro__[1].__module__.split(".")[0])

        def handler(req):
            self.bodies.append(json.loads(req.content))
            return sdk_httpx.Response(200, json={
                "id": "msg_1", "type": "message", "role": "assistant",
                "model": "m", "content": content, "stop_reason": stop_reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1}})

        self.client = anthropic.Anthropic(
            api_key="k", max_retries=0,
            http_client=sdk_httpx.Client(
                transport=sdk_httpx.MockTransport(handler)))


@pytest.fixture
def wire():
    return Wire()


def _text_endpoint(model, wire, **extra):
    from potato.ai.anthropic_endpoint import AnthropicEndpoint
    ep = AnthropicEndpoint({"ai_config": {"model": model, "api_key": "k", **extra}})
    ep.client = wire.client
    return ep


def _vision_endpoint(model, wire):
    from potato.ai.anthropic_vision_endpoint import AnthropicVisionEndpoint
    ep = AnthropicVisionEndpoint({"ai_config": {"model": model, "api_key": "k"}})
    ep.client = wire.client
    return ep


CHAT = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]


class TestTextEndpoint:
    def test_query_on_a_current_model(self, wire):
        ep = _text_endpoint("claude-sonnet-5-5", wire, temperature=0.4)
        assert ep.query("q") == "the answer"
        assert "temperature" not in wire.bodies[0]

    def test_chat_on_a_current_model(self, wire):
        ep = _text_endpoint("claude-opus-5-5", wire)
        assert ep.chat_query(CHAT) == "the answer"
        assert "temperature" not in wire.bodies[0]

    def test_an_older_model_still_gets_temperature(self, wire):
        ep = _text_endpoint("claude-haiku-4-5-20251001", wire, temperature=0.4)
        ep.query("q")
        ep.chat_query(CHAT)
        assert [b["temperature"] for b in wire.bodies] == [0.4, 0.4]


class TestVisionEndpoint:
    def test_chat_paths_on_the_default_model(self, wire):
        from potato.ai.anthropic_vision_endpoint import DEFAULT_MODEL
        ep = _vision_endpoint(DEFAULT_MODEL, wire)
        assert ep.chat_query(CHAT) == "the answer"
        assert ep.chat_query_with_image(CHAT) == "the answer"
        assert all("temperature" not in b for b in wire.bodies)
        assert {b["model"] for b in wire.bodies} == {"claude-sonnet-5-5"}

    def test_plain_query_reads_past_the_thinking_block(self, wire):
        ep = _vision_endpoint("claude-sonnet-5-5", wire)
        assert ep.query("q") == "the answer"

    def test_an_older_model_still_gets_temperature(self, wire):
        ep = _vision_endpoint("claude-sonnet-4-6", wire)
        ep.chat_query(CHAT)
        assert wire.bodies[0]["temperature"] == ep.temperature


class TestAgentRunner:
    def _runner(self, model, wire, tmp_path_factory):
        from potato.agent_runner import AgentConfig, AgentRunner
        cfg = AgentConfig.from_config({"ai_config": {"model": model, "api_key": "k"}})
        runner = AgentRunner("s1", cfg, str(tmp_path_factory.mktemp("shots")))
        runner._llm_client = wire.client
        return runner

    def test_default_model_request(self, wire, tmp_path_factory):
        runner = self._runner("claude-sonnet-5-5", wire, tmp_path_factory)
        assert runner._query_anthropic(CHAT) == "the answer"
        body = wire.bodies[0]
        assert body["model"] == "claude-sonnet-5-5"
        assert "temperature" not in body
        assert body["system"] == "SYS"

    def test_an_older_model_still_gets_temperature(self, wire, tmp_path_factory):
        runner = self._runner("claude-sonnet-4-20250514", wire, tmp_path_factory)
        runner._query_anthropic(CHAT)
        assert wire.bodies[0]["temperature"] == 0.3


class TestCodingBackend:
    def _run_one_turn(self, model, wire):
        from potato.coding_agent_backends.anthropic_backend import AnthropicToolUseBackend
        backend = AnthropicToolUseBackend(
            {"ai_config": {"model": model, "temperature": 0.2}, "max_turns": 1})
        backend._client = wire.client
        backend._messages = [{"role": "user", "content": "do it"}]
        backend._system_prompt = "SYS"
        backend._state = "running"
        backend._pause_event.set()
        backend._run_loop()
        return backend

    def test_a_current_model_gets_no_temperature(self, wire):
        backend = self._run_one_turn("claude-sonnet-5-5", wire)
        assert wire.bodies, "the loop sent no request"
        assert "temperature" not in wire.bodies[0]
        assert backend._state != "error"

    def test_an_older_model_still_gets_temperature(self, wire):
        self._run_one_turn("claude-sonnet-4-6", wire)
        assert wire.bodies[0]["temperature"] == 0.2


# ---------------------------------------------------------------------------
# Replies with no text say why (review of 2026-11-28)
# ---------------------------------------------------------------------------

class TestEmptyReplies:
    def test_a_refusal_names_its_category(self):
        from potato.ai.anthropic_endpoint import AnthropicEndpoint
        from potato.ai.ai_endpoint import AIEndpointRequestError
        wire = Wire(content=[])
        # the refusal is an HTTP 200; stop_details is not in 0.77.1's model
        ep = _text_endpoint("claude-sonnet-5-5", wire)
        orig = wire.client.messages.create

        def refused(**kw):
            r = orig(**kw)
            object.__setattr__(r, "stop_reason", "refusal")
            r.__pydantic_extra__ = {"stop_details": {"type": "refusal", "category": "cyber"}}
            return r
        ep.client = type("C", (), {"messages": type("M", (), {"create": staticmethod(refused)})})()
        with pytest.raises(AIEndpointRequestError, match="declined.*cyber"):
            ep.query("q")

    def test_max_tokens_spent_thinking_says_so(self):
        from potato.ai.anthropic_models import AnthropicReplyError

        class R:
            stop_reason = "max_tokens"
            content = [type("B", (), {"type": "thinking", "thinking": ""})()]
        with pytest.raises(AnthropicReplyError, match="max_tokens"):
            response_text(R())

    def test_an_empty_end_turn_reply_is_just_empty(self):
        class R:
            stop_reason = "end_turn"
            content = []
        assert response_text(R()) == ""


class TestEffortAndThinking:
    def test_labelling_calls_ask_for_low_effort_on_current_models(self, wire):
        ep = _text_endpoint("claude-sonnet-5-5", wire)
        ep.query("q")
        vep = _vision_endpoint("claude-sonnet-5-5", wire)
        vep.query("q")
        assert [b.get("output_config") for b in wire.bodies] == [{"effort": "low"}] * 2

    @pytest.mark.parametrize("model", ["claude-sonnet-4-5", "claude-haiku-4-5-20251001",
                                       "gpt-4o-mini"])
    def test_models_that_reject_effort_do_not_get_it(self, model):
        from potato.ai.anthropic_models import effort_kwargs
        assert effort_kwargs(model) == {}

    def test_chat_keeps_the_default_effort(self, wire):
        _vision_endpoint("claude-sonnet-5-5", wire).chat_query(CHAT)
        assert "output_config" not in wire.bodies[0]

    def test_coding_backend_asks_for_summarized_thinking_and_shows_it(self):
        wire = Wire(content=[
            {"type": "thinking", "thinking": "I should read the file.", "signature": "s"},
            {"type": "text", "text": "Done."}])
        from potato.coding_agent_backends.anthropic_backend import AnthropicToolUseBackend
        from potato.coding_agent_backend import CodingAgentEventType
        backend = AnthropicToolUseBackend({"ai_config": {}, "max_turns": 1})
        backend._client = wire.client
        backend._messages = [{"role": "user", "content": "do it"}]
        backend._pause_event.set()
        backend._run_loop()
        assert wire.bodies[0]["thinking"] == {"type": "adaptive", "display": "summarized"}
        texts = [e.data.get("text") for e in backend._events
                 if e.event_type == CodingAgentEventType.THINKING]
        assert "I should read the file." in texts
        turn_end = [e for e in backend._events if e.event_type == CodingAgentEventType.TURN_END]
        assert "I should read the file." in turn_end[0].data["content"]

    def test_an_older_model_gets_no_thinking_param(self, wire):
        TestCodingBackend()._run_one_turn("claude-sonnet-4-6", wire)
        assert "thinking" not in wire.bodies[0]


@pytest.mark.parametrize("model", ["claude-3-7-sonnet-latest", "claude-3-5-haiku-latest",
                                   "claude-3-opus-latest"])
def test_latest_aliases_of_old_models_keep_temperature(model):
    assert accepts_sampling_params(model)


# ---------------------------------------------------------------------------
# truncate_history cuts at a turn boundary
# ---------------------------------------------------------------------------

def test_truncate_keeps_tool_use_and_tool_result_together():
    """An injected instruction makes a turn three messages long. The old
    1 + 2*turns cut then split a tool_use from its tool_result."""
    from potato.coding_agent_backends.anthropic_backend import AnthropicToolUseBackend
    tool_turn = [
        {"type": "tool_use", "id": "t1", "name": "bash", "input": {"command": "ls"}}]
    wire = Wire(content=tool_turn, stop_reason="tool_use")
    backend = AnthropicToolUseBackend({"ai_config": {}, "max_turns": 3})
    backend.set_sandbox(object())
    import potato.coding_agent_backends.anthropic_backend as mod
    real = mod.execute_tool
    mod.execute_tool = lambda name, inp, sandbox: "out"
    try:
        backend._client = wire.client
        backend._messages = [{"role": "user", "content": "task"}]
        backend._instruction_queue = ["also check the tests"]
        backend._pause_event.set()
        backend._run_loop()
    finally:
        mod.execute_tool = real
    # turn 0: instruction + assistant + tool_result; turns 1, 2: assistant + result
    assert len(backend._messages) == 1 + 3 + 2 + 2
    backend.truncate_history(2)
    msgs = backend._messages
    assert len(msgs) == 1 + 3 + 2
    assert msgs[-1]["role"] == "user" and msgs[-1]["content"][0]["type"] == "tool_result"
    assert msgs[-2]["role"] == "assistant"
