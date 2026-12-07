"""
OTel GenAI semantic conventions, as current agent frameworks emit them.

The converter read only ``gen_ai.prompt`` / ``gen_ai.completion`` and the
OpenInference ``input.value`` / ``output.value``. The conventions now put the
messages in ``gen_ai.input.messages`` and ``gen_ai.output.messages`` (a JSON
string or a structured value), describe agents with ``invoke_agent`` spans and
tools with ``execute_tool`` spans, and some instrumentations carry the messages
on span events or as indexed attributes instead. A trace in any of those shapes
arrived with no conversation at all.

Each chat span repeats the whole history in its input, and the agent span
repeats the user's request and the final answer, so the tests also pin that
each message appears once, in order.
"""

import json

from potato.trace_converter.converters.otel_converter import OTELConverter

NS = 1_700_000_000_000_000_000


def _value(v):
    """Encode a Python value as an OTLP AnyValue."""
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, list):
        return {"arrayValue": {"values": [_value(x) for x in v]}}
    if isinstance(v, dict):
        return {"kvlistValue": {"values": [{"key": k, "value": _value(x)}
                                           for k, x in v.items()]}}
    return {"stringValue": str(v)}


def _attrs(d):
    return [{"key": k, "value": _value(v)} for k, v in d.items()]


def _span(span_id, name, attrs, parent="", start=0, end=1, events=None):
    span = {
        "traceId": "4bf92f3577b34da6a3ce929d0e0e4736", "spanId": span_id,
        "parentSpanId": parent, "name": name,
        "startTimeUnixNano": str(NS + start * 1_000_000_000),
        "endTimeUnixNano": str(NS + end * 1_000_000_000),
        "attributes": _attrs(attrs),
    }
    if events:
        span["events"] = [{"name": n, "timeUnixNano": str(NS + start * 1_000_000_000),
                           "attributes": _attrs(a)} for n, a in events]
    return span


def _otlp(*spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


def _turns(trace):
    return [(t["speaker"], t["text"]) for t in trace.conversation]


def _convert(*spans):
    traces = OTELConverter().convert(_otlp(*spans))
    assert len(traces) == 1
    return traces[0]


USER = {"role": "user", "parts": [{"type": "text", "content": "What's the weather in Paris?"}]}
CALL = {"role": "assistant", "parts": [{"type": "tool_call", "id": "call_1",
                                        "name": "get_weather",
                                        "arguments": {"city": "Paris"}}]}
RESULT = {"role": "tool", "parts": [{"type": "tool_call_response", "id": "call_1",
                                     "response": "18C and sunny"}]}
ANSWER = {"role": "assistant", "parts": [{"type": "text",
                                          "content": "It's 18C and sunny in Paris."}],
          "finish_reason": "stop"}


def _agent_loop(encode=json.dumps):
    """invoke_agent > chat, execute_tool, chat: one tool round trip."""
    return (
        _span("a1", "invoke_agent weather-bot", {
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": "weather-bot",
            "gen_ai.conversation.id": "conv-42",
            "gen_ai.input.messages": encode([USER]),
            "gen_ai.output.messages": encode([ANSWER]),
        }, start=0, end=10),
        _span("c1", "chat gpt-5", {
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": "gpt-5",
            "gen_ai.provider.name": "openai",
            "gen_ai.input.messages": encode([USER]),
            "gen_ai.output.messages": encode([CALL]),
            "gen_ai.usage.input_tokens": 20, "gen_ai.usage.output_tokens": 5,
        }, parent="a1", start=1, end=2),
        _span("t1", "execute_tool get_weather", {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "get_weather",
            "gen_ai.tool.call.id": "call_1",
            "gen_ai.tool.call.arguments": json.dumps({"city": "Paris"}),
            "gen_ai.tool.call.result": "18C and sunny",
        }, parent="a1", start=3, end=4),
        _span("c2", "chat gpt-5", {
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": "gpt-5",
            "gen_ai.input.messages": encode([USER, CALL, RESULT]),
            "gen_ai.output.messages": encode([ANSWER]),
        }, parent="a1", start=5, end=6),
    )


EXPECTED_LOOP = [
    ("User", "What's the weather in Paris?"),
    ("Agent (Action)", 'get_weather({"city": "Paris"})'),
    ("Environment", "18C and sunny"),
    ("Agent", "It's 18C and sunny in Paris."),
]


class TestMessagesAttributes:
    def test_a_chat_span_with_json_messages_becomes_turns(self):
        trace = _convert(_span("c1", "chat gpt-5", {
            "gen_ai.operation.name": "chat",
            "gen_ai.input.messages": json.dumps([USER]),
            "gen_ai.output.messages": json.dumps([ANSWER]),
        }))
        assert _turns(trace) == [("User", "What's the weather in Paris?"),
                                 ("Agent", "It's 18C and sunny in Paris.")]

    def test_structured_attribute_values_read_the_same_as_json(self):
        trace = _convert(*_agent_loop(encode=lambda m: m))
        assert _turns(trace) == EXPECTED_LOOP

    def test_system_instructions_become_one_system_turn(self):
        trace = _convert(_span("c1", "chat", {
            "gen_ai.operation.name": "chat",
            "gen_ai.system_instructions": json.dumps(
                [{"type": "text", "content": "You are a travel agent."}]),
            "gen_ai.input.messages": json.dumps([USER]),
        }))
        assert _turns(trace) == [("System", "You are a travel agent."),
                                 ("User", "What's the weather in Paris?")]

    def test_reasoning_parts_are_thoughts(self):
        trace = _convert(_span("c1", "chat", {
            "gen_ai.operation.name": "chat",
            "gen_ai.output.messages": json.dumps([{"role": "assistant", "parts": [
                {"type": "reasoning", "content": "Check the forecast first."},
                {"type": "text", "content": "Let me look."}]}]),
        }))
        assert _turns(trace) == [("Agent (Thought)", "Check the forecast first."),
                                 ("Agent", "Let me look.")]


class TestAgentLoop:
    def test_each_message_appears_once_in_order(self):
        assert _turns(_convert(*_agent_loop())) == EXPECTED_LOOP

    def test_span_kinds(self):
        tree = _convert(*_agent_loop()).extra_fields["run_tree"]
        kinds = {n["id"]: n["run_type"] for n in tree}
        assert kinds == {"a1": "chain", "c1": "llm", "t1": "tool", "c2": "llm"}

    def test_turns_are_tagged_with_the_span_that_produced_them(self):
        trace = _convert(*_agent_loop())
        assert [t["run_id"] for t in trace.conversation] == ["a1", "c1", "t1", "c2"]

    def test_the_task_is_the_request_not_the_agent_span_name(self):
        assert _convert(*_agent_loop()).task_description == "What's the weather in Paris?"

    def test_agent_name_and_conversation_id(self):
        trace = _convert(*_agent_loop())
        assert trace.agent_name == "weather-bot"
        assert trace.extra_fields["conversation_id"] == "conv-42"
        meta = {m["Property"]: m["Value"] for m in trace.metadata_table}
        assert meta["Agent"] == "weather-bot"
        assert meta["Conversation"] == "conv-42"
        assert meta["Model"] == "gpt-5"

    def test_a_repeated_user_message_is_kept(self):
        yes = {"role": "user", "parts": [{"type": "text", "content": "yes"}]}
        ask = {"role": "assistant", "parts": [{"type": "text", "content": "Shall I book it?"}]}
        done = {"role": "assistant", "parts": [{"type": "text", "content": "Booked."}]}
        trace = _convert(
            _span("c1", "chat", {"gen_ai.operation.name": "chat",
                                 "gen_ai.input.messages": json.dumps([yes]),
                                 "gen_ai.output.messages": json.dumps([ask])}, start=0),
            _span("c2", "chat", {"gen_ai.operation.name": "chat",
                                 "gen_ai.input.messages": json.dumps([yes, ask, yes]),
                                 "gen_ai.output.messages": json.dumps([done])}, start=2),
        )
        assert _turns(trace) == [("User", "yes"), ("Agent", "Shall I book it?"),
                                 ("User", "yes"), ("Agent", "Booked.")]

    def test_an_execute_tool_span_alone_shows_the_call_and_result(self):
        trace = _convert(_span("t1", "execute_tool search", {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "search",
            "gen_ai.tool.call.arguments": '{"q": "flights"}',
            "gen_ai.tool.call.result": "5 results",
        }))
        assert _turns(trace) == [("Agent (Action)", 'search({"q": "flights"})'),
                                 ("Environment", "5 results")]


class TestMessagesOnEvents:
    def test_operation_details_event(self):
        trace = _convert(_span("c1", "chat gpt-5", {"gen_ai.operation.name": "chat"},
                               events=[("gen_ai.client.inference.operation.details", {
                                   "gen_ai.input.messages": json.dumps([USER]),
                                   "gen_ai.output.messages": json.dumps([ANSWER]),
                               })]))
        assert _turns(trace) == [("User", "What's the weather in Paris?"),
                                 ("Agent", "It's 18C and sunny in Paris.")]

    def test_per_message_events(self):
        trace = _convert(_span("c1", "chat gpt-4", {"gen_ai.system": "openai"}, events=[
            ("gen_ai.system.message", {"content": "Be brief."}),
            ("gen_ai.user.message", {"content": "Hi there"}),
            ("gen_ai.choice", {"index": 0, "finish_reason": "stop",
                               "message": json.dumps({"role": "assistant",
                                                      "content": "Hello!"})}),
        ]))
        assert _turns(trace) == [("System", "Be brief."), ("User", "Hi there"),
                                 ("Agent", "Hello!")]


class TestIndexedAttributes:
    def test_openllmetry_indexed_prompt_and_completion(self):
        trace = _convert(_span("c1", "openai.chat", {
            "gen_ai.prompt.0.role": "system", "gen_ai.prompt.0.content": "Be brief.",
            "gen_ai.prompt.1.role": "user", "gen_ai.prompt.1.content": "Hi there",
            "gen_ai.completion.0.role": "assistant", "gen_ai.completion.0.content": "Hello!",
        }))
        assert _turns(trace) == [("System", "Be brief."), ("User", "Hi there"),
                                 ("Agent", "Hello!")]

    def test_openinference_indexed_messages_win_over_the_raw_json(self):
        trace = _convert(_span("c1", "ChatCompletion", {
            "openinference.span.kind": "LLM",
            "input.value": json.dumps({"messages": [{"role": "user", "content": "Hi there"}],
                                       "model": "gpt-4o"}),
            "llm.input_messages.0.message.role": "user",
            "llm.input_messages.0.message.content": "Hi there",
            "llm.output_messages.0.message.role": "assistant",
            "llm.output_messages.0.message.tool_calls.0.tool_call.function.name": "lookup",
            "llm.output_messages.0.message.tool_calls.0.tool_call.function.arguments":
                '{"id": 7}',
        }))
        assert _turns(trace) == [("User", "Hi there"),
                                 ("Agent (Action)", 'lookup({"id": 7})')]


class TestOrdering:
    def test_iso_start_times_order_flat_spans(self):
        spans = [{"trace_id": "T", "span_id": f"s{i}",
                  "parent_span_id": None if i == 0 else "s0", "name": f"n{i}",
                  "start_time": f"2024-01-01T00:00:0{i}Z",
                  "attributes": {"gen_ai.prompt": f"turn {i}"}} for i in range(5)]
        trace = OTELConverter().convert(list(reversed(spans)))[0]
        assert [t["text"] for t in trace.conversation] == [f"turn {i}" for i in range(5)]


def _poll_twice(with_ids: bool):
    """A tool polled twice with the same arguments, then a second user turn."""
    user = {"role": "user", "parts": [{"type": "text", "content": "check status"}]}
    still = {"role": "assistant", "parts": [{"type": "text", "content": "Still pending."}]}

    def call(n):
        part = {"type": "tool_call", "name": "poll", "arguments": {"job": 7}}
        if with_ids:
            part["id"] = f"p{n}"
        return {"role": "assistant", "parts": [part]}

    def result(n):
        part = {"type": "tool_call_response", "response": "pending"}
        if with_ids:
            part["id"] = f"p{n}"
        return {"role": "tool", "parts": [part]}

    def tool(span_id, n, start):
        attrs = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "poll",
                 "gen_ai.tool.call.arguments": '{"job": 7}', "gen_ai.tool.call.result": "pending"}
        if with_ids:
            attrs["gen_ai.tool.call.id"] = f"p{n}"
        return _span(span_id, "execute_tool poll", attrs, parent="a1", start=start, end=start + 1)

    def chat(span_id, inputs, outputs, start):
        return _span(span_id, "chat", {"gen_ai.operation.name": "chat",
                                       "gen_ai.input.messages": json.dumps(inputs),
                                       "gen_ai.output.messages": json.dumps(outputs)},
                     parent="a1", start=start, end=start + 1)

    history = [user, call(1), result(1), call(2), result(2)]
    return (
        _span("a1", "invoke_agent", {"gen_ai.operation.name": "invoke_agent",
                                     "gen_ai.input.messages": json.dumps([user]),
                                     "gen_ai.output.messages": json.dumps([still])},
              start=0, end=20),
        chat("c1", [user], [call(1)], 1),
        tool("t1", 1, 3),
        chat("c2", history[:3], [call(2)], 5),
        tool("t2", 2, 7),
        chat("c3", history, [still], 9),
        chat("c4", history + [still, user], [still], 11),
    )


POLL_TWICE = [
    ("User", "check status"),
    ("Agent (Action)", 'poll({"job": 7})'), ("Environment", "pending"),
    ("Agent (Action)", 'poll({"job": 7})'), ("Environment", "pending"),
    ("Agent", "Still pending."),
    ("User", "check status"),
    ("Agent", "Still pending."),
]


class TestRepeatedContent:
    """Found in review: identical turns are still separate turns."""

    def test_a_tool_polled_twice_with_call_ids(self):
        assert _turns(_convert(*_poll_twice(with_ids=True))) == POLL_TWICE

    def test_a_tool_polled_twice_without_call_ids(self):
        assert _turns(_convert(*_poll_twice(with_ids=False))) == POLL_TWICE

    def test_a_tool_span_nested_in_its_chat_span(self):
        call = {"role": "assistant", "parts": [{"type": "tool_call", "name": "poll",
                                                "arguments": {"job": 7}}]}
        trace = _convert(
            _span("c1", "chat", {"gen_ai.operation.name": "chat",
                                 "gen_ai.input.messages": json.dumps([USER]),
                                 "gen_ai.output.messages": json.dumps([call])},
                  start=0, end=5),
            _span("t1", "execute_tool poll", {
                "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "poll",
                "gen_ai.tool.call.arguments": '{"job": 7}',
                "gen_ai.tool.call.result": "pending"}, parent="c1", start=1, end=2),
        )
        assert _turns(trace) == [("User", "What's the weather in Paris?"),
                                 ("Agent (Action)", 'poll({"job": 7})'),
                                 ("Environment", "pending")]

    def test_trimmed_history_adds_only_the_new_turns(self):
        """A framework that drops old history still repeats the latest turns."""
        a = {"role": "assistant", "parts": [{"type": "text", "content": "Which city?"}]}
        u2 = {"role": "user", "parts": [{"type": "text", "content": "Paris"}]}
        summary = {"role": "system", "parts": [{"type": "text", "content": "Summary: weather."}]}
        trace = _convert(
            _span("c1", "chat", {"gen_ai.operation.name": "chat",
                                 "gen_ai.input.messages": json.dumps([USER]),
                                 "gen_ai.output.messages": json.dumps([a])}, start=0),
            _span("c2", "chat", {"gen_ai.operation.name": "chat",
                                 "gen_ai.input.messages": json.dumps([summary, a, u2]),
                                 "gen_ai.output.messages": json.dumps([ANSWER])}, start=2),
        )
        assert _turns(trace) == [("User", "What's the weather in Paris?"),
                                 ("Agent", "Which city?"), ("User", "Paris"),
                                 ("Agent", "It's 18C and sunny in Paris.")]


class TestTokenCount:
    def test_an_agent_span_total_is_not_added_to_its_chat_spans(self):
        spans = _agent_loop()
        spans[0]["attributes"] += _attrs({"gen_ai.usage.input_tokens": 100,
                                          "gen_ai.usage.output_tokens": 100})
        spans[3]["attributes"] += _attrs({"gen_ai.usage.input_tokens": 60,
                                          "gen_ai.usage.output_tokens": 15})
        meta = {m["Property"]: m["Value"] for m in _convert(*spans).metadata_table}
        # c1 reports 20 + 5 and c2 60 + 15; the agent span's 200 is their total.
        assert meta["Total Tokens"] == "100"

    def test_a_total_and_its_parts_are_not_both_counted(self):
        trace = _convert(_span("c1", "LLM", {
            "llm.token_count.prompt": 10, "llm.token_count.completion": 5,
            "llm.token_count.total": 15, "input.value": "hi", "output.value": "hello"}))
        meta = {m["Property"]: m["Value"] for m in trace.metadata_table}
        assert meta["Total Tokens"] == "15"
