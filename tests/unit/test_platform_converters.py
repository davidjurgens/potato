"""Traces from MLflow, W&B Weave, Inspect AI, Arize Phoenix and Pydantic Logfire.

The records follow what each tool's code writes (MLflow 3.18 Trace.to_dict,
Weave 0.54 call_read_response, Inspect AI 0.3.295 EvalSample, Phoenix 22.2
/v1/projects/<p>/spans, Logfire's records table with its GenAI attributes)."""

import base64
import json
import zipfile

import pytest

from potato.trace_converter.registry import converter_registry


def turns(trace):
    return [(t["speaker"], t["text"]) for t in trace.conversation]


def b64(hex_id):
    return base64.b64encode(bytes.fromhex(hex_id)).decode()


def js(value):
    return json.dumps(value)


TRACE_HEX = "4bf92f3577b34da6a3ce929d0e0e4736"

MLFLOW = {"info": {"trace_id": "tr-6f1c", "state": "OK", "request_time": "2026-11-01T10:00:00Z"},
          "data": {"spans": [
              {"trace_id": b64(TRACE_HEX), "span_id": b64("00000000000000a1"), "parent_span_id": None,
               "name": "agent", "start_time_unix_nano": 1761991200000000000,
               "end_time_unix_nano": 1761991203000000000, "status": {"code": "STATUS_CODE_OK"},
               "attributes": {"mlflow.spanType": js("AGENT"),
                              "mlflow.spanInputs": js({"question": "What's 2+2?"}),
                              "mlflow.spanOutputs": js("It's 4.")}},
              {"trace_id": b64(TRACE_HEX), "span_id": b64("00000000000000b1"),
               "parent_span_id": b64("00000000000000a1"), "name": "Completions",
               "start_time_unix_nano": 1761991200100000000, "end_time_unix_nano": 1761991200900000000,
               "status": {"code": "STATUS_CODE_OK"},
               "attributes": {"mlflow.spanType": js("CHAT_MODEL"), "mlflow.message.format": js("openai"),
                              "mlflow.spanInputs": js({"model": "gpt-4o", "messages": [
                                  {"role": "user", "content": "What's 2+2?"}]}),
                              "mlflow.spanOutputs": js({"choices": [{"message": {
                                  "role": "assistant", "content": None, "tool_calls": [
                                      {"id": "c1", "type": "function", "function": {
                                          "name": "calc", "arguments": "{\"expr\": \"2+2\"}"}}]}}]}),
                              "mlflow.chat.tokenUsage": js({"input_tokens": 42, "output_tokens": 9})}},
              {"trace_id": b64(TRACE_HEX), "span_id": b64("00000000000000c1"),
               "parent_span_id": b64("00000000000000a1"), "name": "calc",
               "start_time_unix_nano": 1761991201000000000, "end_time_unix_nano": 1761991201100000000,
               "status": {"code": "STATUS_CODE_OK"},
               "attributes": {"mlflow.spanType": js("TOOL"), "mlflow.spanInputs": js({"expr": "2+2"}),
                              "mlflow.spanOutputs": js(4)}},
          ]}}


class TestMLflow:
    def test_detected_and_converted(self):
        assert converter_registry.detect_format(MLFLOW) == "mlflow"
        [trace] = converter_registry.convert("mlflow", MLFLOW)
        assert trace.id == "tr-6f1c"
        texts = [t for _, t in turns(trace)]
        assert "What's 2+2?" in texts[0] and "It's 4." in texts[-1]
        assert any("calc" in t and "2+2" in t for t in texts)
        assert ("Environment", "4") in turns(trace)
        # MLflow's base64 ids come out as hex, as every other trace's do.
        assert {n["id"] for n in trace.extra_fields["run_tree"]} == {
            "00000000000000a1", "00000000000000b1", "00000000000000c1"}

    def test_the_search_export_and_mlflow_2_spans(self):
        assert converter_registry.detect_format({"traces": [MLFLOW], "next_page_token": None}) == "mlflow"
        v2 = {"info": {"request_id": "tr-old"}, "data": {"spans": [
            {"context": {"trace_id": TRACE_HEX, "span_id": "00000000000000a1"}, "parent_id": None,
             "name": "agent", "start_time": 1, "end_time": 2, "status_code": "OK",
             "attributes": {"mlflow.spanType": js("AGENT"), "mlflow.spanInputs": js("hi"),
                            "mlflow.spanOutputs": js("hello")}}]}}
        [trace] = converter_registry.convert("mlflow", v2)
        assert trace.id == "tr-old" and [t for _, t in turns(trace)] == ["hi", "hello"]


WEAVE = [
    {"id": "root", "trace_id": "t-1", "parent_id": None, "op_name": "weave:///me/proj/op/support_agent:abc",
     "started_at": "2026-11-01T10:00:00.000Z", "ended_at": "2026-11-01T10:00:02.000Z",
     "inputs": {"question": "Where is order 7?"}, "output": "It ships Tuesday.", "exception": None},
    {"id": "llm", "trace_id": "t-1", "parent_id": "root",
     "op_name": "weave:///me/proj/op/openai.chat.completions.create:def",
     "started_at": "2026-11-01T10:00:00.100Z", "ended_at": "2026-11-01T10:00:00.900Z",
     "inputs": {"self": {}, "model": "gpt-4o", "messages": [{"role": "user", "content": "Where is order 7?"}]},
     "output": {"model": "gpt-4o-2024-08-06", "choices": [{"message": {"role": "assistant", "content": None,
                "tool_calls": [{"id": "c1", "function": {"name": "lookup", "arguments": "{\"order\": 7}"}}]}}],
                "usage": {"prompt_tokens": 42, "completion_tokens": 9}}, "exception": None},
    {"id": "tool", "trace_id": "t-1", "parent_id": "root", "op_name": "weave:///me/proj/op/lookup:ghi",
     "started_at": "2026-11-01T10:00:01.000Z", "ended_at": "2026-11-01T10:00:01.200Z",
     "inputs": {"order": 7}, "output": {"ships": "Tuesday"}, "exception": None},
]


class TestWeave:
    def test_calls_become_a_conversation(self):
        assert converter_registry.detect_format(WEAVE) == "weave"
        [trace] = converter_registry.convert("weave", WEAVE)
        texts = [t for _, t in turns(trace)]
        assert texts[0] == "Where is order 7?" and texts[-1] == "It ships Tuesday."
        assert any("lookup" in t and "7" in t for t in texts)
        assert any("Tuesday" in t and s == "Environment" for s, t in turns(trace))

    def test_a_failed_tool_call_shows_its_exception(self):
        calls = [dict(c) for c in WEAVE]
        calls[2] = {**calls[2], "output": None, "exception": "KeyError: 7"}
        [trace] = converter_registry.convert("weave", calls)
        assert any("KeyError" in t for _, t in turns(trace))


SAMPLE = {"id": "q1", "epoch": 1, "input": "What is 2+2?", "target": "4",
          "messages": [{"role": "user", "content": "What is 2+2?", "source": "input"},
                       {"role": "assistant", "content": "", "model": "gpt-4o", "tool_calls": [
                           {"id": "call_1", "function": "calc", "arguments": {"expr": "2+2"}, "type": "function"}]},
                       {"role": "tool", "tool_call_id": "call_1", "function": "calc", "content": "4"},
                       {"role": "assistant", "content": [{"type": "reasoning", "reasoning": "easy"},
                                                         {"type": "text", "text": "attachment://abc"}]}],
          "output": {"model": "gpt-4o", "usage": {"input_tokens": 50, "output_tokens": 3}},
          "scores": {"match": {"value": "C", "answer": "4", "explanation": "matched"}},
          "attachments": {"abc": "The answer is 4."}}
EVAL_LOG = {"version": 2, "status": "success", "eval": {"task": "arith"}, "samples": [SAMPLE]}


class TestInspect:
    def test_each_sample_is_a_trace_with_its_scores(self):
        assert converter_registry.detect_format(EVAL_LOG) == "inspect"
        [trace] = converter_registry.convert("inspect", EVAL_LOG)
        assert trace.id == "arith:q1:1"
        assert turns(trace) == [("User", "What is 2+2?"), ("Agent (Action)", 'calc({"expr": "2+2"})'),
                                ("Environment", "4"), ("Agent", "The answer is 4.")]
        assert trace.extra_fields["target"] == "4"
        assert trace.extra_fields["scores"]["match"] == {"value": "C", "answer": "4", "explanation": "matched"}

    def test_the_eval_zip(self, tmp_path):
        from potato.trace_converter.cli import load_input
        path = tmp_path / "run.eval"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("header.json", json.dumps({"version": 2, "eval": {"task": "arith"}}))
            z.writestr("samples/q1_epoch_1.json", json.dumps(SAMPLE))
            z.writestr("_journal/start.json", "{}")
        data = load_input(str(path))
        assert converter_registry.detect_format(data) == "inspect"
        assert converter_registry.convert("inspect", data)[0].id == "arith:q1:1"


PHOENIX = {"data": [
    {"id": "U3Bhbjox", "name": "agent", "context": {"trace_id": TRACE_HEX, "span_id": "00000000000000a1"},
     "span_kind": "AGENT", "parent_id": None, "start_time": "2026-11-01T10:00:00+00:00",
     "end_time": "2026-11-01T10:00:02+00:00", "status_code": "OK",
     "attributes": {"input.value": "hi", "output.value": "hello"}, "events": []},
    {"id": "U3Bhbjoy", "name": "ChatCompletion", "context": {"trace_id": TRACE_HEX, "span_id": "00000000000000b1"},
     "span_kind": "LLM", "parent_id": "00000000000000a1", "start_time": "2026-11-01T10:00:00.1+00:00",
     "end_time": "2026-11-01T10:00:00.9+00:00", "status_code": "OK",
     "attributes": {"llm.model_name": "gpt-4o", "llm.input_messages.0.message.role": "user",
                    "llm.input_messages.0.message.content": "hi",
                    "llm.output_messages.0.message.role": "assistant",
                    "llm.output_messages.0.message.content": "hello",
                    "llm.token_count.prompt": 4, "llm.token_count.completion": 2}, "events": []},
], "next_cursor": None}


class TestPhoenix:
    def test_flattened_openinference_spans(self):
        assert converter_registry.detect_format(PHOENIX) == "phoenix"
        [trace] = converter_registry.convert("phoenix", PHOENIX)
        assert trace.id == TRACE_HEX
        assert [t for _, t in turns(trace)] == ["hi", "hello"]

    def test_the_otlp_variant(self):
        otlp = {"data": [{"trace_id": TRACE_HEX, "span_id": "00000000000000b1", "parent_span_id": None,
                          "name": "ChatCompletion", "start_time_unix_nano": 1, "end_time_unix_nano": 2,
                          "attributes": [{"key": "llm.input_messages.0.message.role", "value": {"string_value": "user"}},
                                         {"key": "llm.input_messages.0.message.content", "value": {"string_value": "hi"}},
                                         {"key": "llm.output_messages.0.message.role", "value": {"string_value": "assistant"}},
                                         {"key": "llm.output_messages.0.message.content", "value": {"string_value": "yo"}},
                                         {"key": "openinference.span.kind", "value": {"string_value": "LLM"}}],
                          "events": [], "status": {"code": 1}}]}
        assert converter_registry.detect_format(otlp) == "phoenix"
        [trace] = converter_registry.convert("phoenix", otlp)
        assert [t for _, t in turns(trace)] == ["hi", "yo"]


LOGFIRE_ROWS = [
    {"span_name": "Chat Completion with {request_data[model]!r}", "message": "Chat Completion with 'gpt-4o'",
     "trace_id": "019b38289f5dfbf64cd7de68d37c6a04", "span_id": "a1b2c3d4e5f60718", "parent_span_id": None,
     "start_timestamp": "2026-11-01T10:00:00.123456Z", "end_timestamp": "2026-11-01T10:00:00.934000Z",
     "kind": "span", "attributes": {
         "gen_ai.operation.name": "chat", "gen_ai.request.model": "gpt-4o",
         "gen_ai.input.messages": [{"role": "user", "parts": [{"type": "text", "content": "Book me a table"}]}],
         "gen_ai.output.messages": [{"role": "assistant", "parts": [
             {"type": "tool_call", "id": "c1", "name": "book", "arguments": {"people": 2}}]}]}},
    # A log record (not a span) that happens to carry message attributes.
    {"span_name": "a log line", "trace_id": "019b38289f5dfbf64cd7de68d37c6a04", "span_id": "ffff",
     "start_timestamp": "2026-11-01T10:00:00.2Z", "kind": "log", "attributes": {
         "gen_ai.operation.name": "chat",
         "gen_ai.input.messages": [{"role": "user", "parts": [{"type": "text", "content": "stray log text"}]}]}},
]


class TestLogfire:
    def test_rows_with_genai_attributes(self):
        assert converter_registry.detect_format(LOGFIRE_ROWS) == "logfire"
        [trace] = converter_registry.convert("logfire", LOGFIRE_ROWS)
        texts = [t for _, t in turns(trace)]
        assert texts[0] == "Book me a table" and any("book" in t and "people" in t for t in texts)
        # Log records and span events are not spans of the conversation.
        assert "stray log text" not in texts

    def test_query_api_json_and_ndjson_shapes(self):
        fields = ["span_name", "trace_id", "span_id", "parent_span_id", "start_timestamp",
                  "end_timestamp", "kind", "attributes"]
        columnar = {"schema": {"fields": [{"name": f} for f in fields]},
                    "data": [[LOGFIRE_ROWS[0].get(f) for f in fields]]}
        assert converter_registry.detect_format(columnar) == "logfire"
        ndjson = [{"type": "data", "rows": [LOGFIRE_ROWS[0]]}]
        for data in (columnar, ndjson):
            assert [t for _, t in turns(converter_registry.convert("logfire", data)[0])][0] == "Book me a table"

    def test_version_1_request_and_response_data(self):
        row = {**LOGFIRE_ROWS[0], "attributes": json.dumps({
            "request_data": {"model": "gpt-4o", "messages": [{"role": "user", "content": "hello?"}]},
            "response_data": {"message": {"content": "hi there"}, "usage": {"prompt_tokens": 3}}})}
        [trace] = converter_registry.convert("logfire", [row])
        assert [t for _, t in turns(trace)] == ["hello?", "hi there"]


@pytest.mark.parametrize("data, expected", [
    ({"resourceSpans": []}, "otel"),
    ([{"role": "user", "content": "x"}], None),
])
def test_other_formats_are_not_taken(data, expected):
    detected = converter_registry.detect_format(data)
    assert detected not in ("mlflow", "weave", "inspect", "phoenix", "logfire")
    if expected:
        assert detected == expected


class TestOpenInferenceToolInput:
    """A TOOL span's input.value is the tool's arguments; it was shown as a
    "User" turn, so the agent's tool calls read as the user speaking."""

    def _trace(self):
        def span(sid, parent, kind, name, attrs, start):
            return {"id": sid, "name": name, "context": {"trace_id": TRACE_HEX, "span_id": sid},
                    "span_kind": kind, "parent_id": parent,
                    "start_time": f"2026-11-01T10:00:0{start}+00:00",
                    "end_time": f"2026-11-01T10:00:0{start}.5+00:00", "status_code": "OK",
                    "attributes": attrs, "events": []}
        data = {"data": [
            span("00000000000000a1", None, "AGENT", "agent",
                 {"input.value": "What is 2+2?", "output.value": "It is 4."}, 0),
            span("00000000000000c1", "00000000000000a1", "TOOL", "calculator",
                 {"input.value": '{"expr": "2+2"}', "output.value": "4"}, 1),
            span("00000000000000d1", "00000000000000a1", "CHAIN", "format",
                 {"input.value": "raw intermediate", "output.value": "formatted"}, 2),
        ], "next_cursor": None}
        [trace] = converter_registry.convert("phoenix", data)
        return turns(trace)

    def test_the_tool_input_is_a_call_not_the_user(self):
        got = self._trace()
        users = [t for speaker, t in got if speaker == "User"]
        assert users == ["What is 2+2?"]
        assert any("2+2" in t and speaker != "User" for speaker, t in got
                   if t != "What is 2+2?")

    def test_a_nested_chain_span_adds_no_conversation(self):
        texts = [t for _, t in self._trace()]
        assert "raw intermediate" not in texts and "formatted" not in texts


def test_a_root_tool_span_is_not_shown_twice():
    data = {"data": [{"id": "r", "name": "calculator",
                      "context": {"trace_id": TRACE_HEX, "span_id": "00000000000000e1"},
                      "span_kind": "TOOL", "parent_id": None,
                      "start_time": "2026-11-01T10:00:00+00:00",
                      "end_time": "2026-11-01T10:00:01+00:00", "status_code": "OK",
                      "attributes": {"input.value": "2+2", "output.value": "4"}, "events": []}],
            "next_cursor": None}
    [trace] = converter_registry.convert("phoenix", data)
    got = turns(trace)
    assert not any(speaker in ("User", "Agent") for speaker, _ in got), got
    assert sum("2+2" in t for _, t in got) == 1
