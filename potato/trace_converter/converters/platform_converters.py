"""
Traces exported from other observability and evaluation tools.

Each converter maps a tool's records onto the flat spans the OTel converter
reads (GenAI semantic-convention attributes, or the OpenInference keys it
already understands), so a conversation is rebuilt the same way whichever
tool recorded it:

- **mlflow**: ``Trace.to_dict()`` / ``mlflow traces search --output json``
  (MLflow 3; the MLflow 2 span shape too). Every attribute value is a
  JSON-encoded string; ids are base64.
- **weave**: W&B Weave calls (``/calls/stream_query`` JSONL, or
  ``Call.to_dict()``). An LLM op's ``inputs.messages`` and ``output.choices``
  are the conversation; the root call is the agent; other ops are tool calls.
- **inspect**: Inspect AI eval logs (the JSON log, or the ``.eval`` zip read
  by :func:`load_inspect_eval`). Each sample's messages become a trace, with
  its target and scores.
- **phoenix**: Arize Phoenix ``/v1/projects/<p>/spans`` (flattened
  OpenInference attributes) or its ``/spans/otlpv1`` variant.
- **logfire**: Pydantic Logfire query rows (``records`` table, from
  ``/v2/query``), with the GenAI attributes Logfire's instrumentation writes
  (and the ``request_data`` / ``response_data`` of its version 1).

The record formats were read from MLflow 3.18, Weave 0.54, Inspect AI
0.3.295, Phoenix 22.2 and the Logfire SDK at the time of writing.
"""

from __future__ import annotations

import base64
import json
import re
import zipfile
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from ..base import BaseTraceConverter, CanonicalTrace
from .otel_converter import OTELConverter


def _decoded(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in ('"', "{", "[") or value in ("null", "true", "false"):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def _json_attr(value: Any) -> Any:
    """An MLflow attribute: every value is JSON-encoded, numbers included."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _as_arg(value: Any) -> str:
    """A tool argument or result as the OTel attributes carry it: text as is,
    anything else as JSON."""
    return value if isinstance(value, str) else json.dumps(value, default=str)


def _hex_id(value: Any) -> str:
    """A span or trace id as hex: MLflow 3 writes base64, others hex."""
    if not isinstance(value, str) or not value:
        return str(value or "")
    if re.fullmatch(r"[0-9a-fA-F]+", value):
        return value.lower()
    try:
        return base64.b64decode(value, validate=True).hex()
    except (ValueError, TypeError):
        return value


def _nanos(value: Any) -> int:
    """Nanoseconds since the epoch from an int (ns), or an ISO timestamp."""
    if value in (None, ""):
        return 0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value)
    if text.isdigit():
        return int(text)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return 0
    return int(moment.timestamp() * 1_000_000_000)


def _span(trace_id: str, span_id: str, parent: str, name: str, start: int, end: int,
          attributes: Dict[str, Any], error: Optional[str] = None) -> Dict[str, Any]:
    status = {"code": "STATUS_CODE_ERROR", "message": error} if error else {}
    return {"trace_id": trace_id, "span_id": span_id, "parent_span_id": parent or "",
            "name": name, "start_time_nano": str(start), "end_time_nano": str(end),
            "attributes": {k: v for k, v in attributes.items() if v is not None},
            "status": status, "events": []}


def _assistant_from(output: Any) -> Optional[List[Dict[str, Any]]]:
    """The reply in a model's output: an OpenAI ChatCompletion (choices), an
    Anthropic Message (content blocks), or plain text."""
    output = _decoded(output)
    if output is None or output == "":
        return None
    if isinstance(output, str):
        return [{"role": "assistant", "content": output}]
    if isinstance(output, dict):
        if isinstance(output.get("choices"), list):
            return [c.get("message") for c in output["choices"]
                    if isinstance(c, dict) and isinstance(c.get("message"), dict)] or None
        if isinstance(output.get("content"), list):  # Anthropic
            return [_anthropic_message({"role": output.get("role", "assistant"),
                                        "content": output["content"]})]
        if "role" in output and "content" in output:
            return [output]
    return None


def _anthropic_message(message: Dict[str, Any]) -> Dict[str, Any]:
    """An Anthropic message as parts: text, tool_use as a call, tool_result as its result."""
    content = message.get("content")
    if not isinstance(content, list):
        return message
    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append({"type": "text", "content": block.get("text", "")})
        elif kind == "tool_use":
            parts.append({"type": "tool_call", "id": block.get("id"), "name": block.get("name"),
                          "arguments": block.get("input")})
        elif kind == "tool_result":
            parts.append({"type": "tool_call_response", "id": block.get("tool_use_id"),
                          "response": block.get("content")})
    return {"role": message.get("role", "user"), "parts": parts}


def _input_messages(inputs: Any) -> Optional[List[Dict[str, Any]]]:
    inputs = _decoded(inputs)
    if isinstance(inputs, dict) and isinstance(inputs.get("messages"), list):
        messages = [_anthropic_message(m) if isinstance(m, dict) and isinstance(m.get("content"), list)
                    and any(isinstance(b, dict) and b.get("type") in ("tool_use", "tool_result")
                            for b in m["content"]) else m for m in inputs["messages"]]
        if isinstance(inputs.get("system"), str):  # Anthropic's system prompt
            messages = [{"role": "system", "content": inputs["system"]}] + messages
        return messages
    if isinstance(inputs, list) and inputs and all(isinstance(m, dict) and "role" in m for m in inputs):
        return inputs
    return None


def _as_user(inputs: Any) -> List[Dict[str, Any]]:
    inputs = _decoded(inputs)
    if inputs in (None, "", {}, []):
        return []
    if isinstance(inputs, dict) and len(inputs) == 1:
        inputs = next(iter(inputs.values()))
    text = inputs if isinstance(inputs, str) else json.dumps(inputs, ensure_ascii=False, default=str)
    return [{"role": "user", "content": text}]


def _chat_attributes(model: Any, inputs: Any, output: Any, usage: Any = None) -> Dict[str, Any]:
    attrs: Dict[str, Any] = {"gen_ai.operation.name": "chat", "gen_ai.request.model": model}
    messages = _input_messages(inputs)
    if messages:
        attrs["gen_ai.input.messages"] = json.dumps(messages, default=str)
    reply = _assistant_from(output)
    if reply:
        attrs["gen_ai.output.messages"] = json.dumps(reply, default=str)
    usage = _decoded(usage)
    if isinstance(usage, dict):
        attrs["gen_ai.usage.input_tokens"] = usage.get("input_tokens", usage.get("prompt_tokens"))
        attrs["gen_ai.usage.output_tokens"] = usage.get("output_tokens", usage.get("completion_tokens"))
    return attrs


def _convert_spans(spans: List[Dict[str, Any]], trace_names: Optional[Dict[str, str]] = None
                   ) -> List[CanonicalTrace]:
    converter = OTELConverter()
    traces = []
    for trace_id, group in converter.spans_by_trace(spans).items():
        trace = converter.convert_trace(trace_id, group)
        if trace_names and trace_names.get(trace_id):
            trace.id = trace_names[trace_id]
        traces.append(trace)
    return traces


# ----- MLflow ------------------------------------------------------------------------

def _mlflow_traces(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, dict) and isinstance(data.get("traces"), list):
        data = data["traces"]
    items = data if isinstance(data, list) else [data]
    out = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("trace"), str):  # a search_traces row
            item = json.loads(item["trace"])
        if isinstance(item, dict) and "info" in item and isinstance(item.get("data"), dict):
            out.append(item)
    return out


class MLflowConverter(BaseTraceConverter):
    format_name = "mlflow"
    description = "MLflow Tracing traces (Trace.to_dict / mlflow traces search)"
    file_extensions = [".json", ".jsonl"]

    def detect(self, data: Any) -> bool:
        traces = _mlflow_traces(data) if isinstance(data, (dict, list)) else []
        return bool(traces) and isinstance(traces[0]["data"].get("spans"), list)

    def convert(self, data: Any, options: Optional[Dict] = None) -> List[CanonicalTrace]:
        spans: List[Dict[str, Any]] = []
        names: Dict[str, str] = {}
        for trace in _mlflow_traces(data):
            info = trace.get("info") or {}
            name = str(info.get("trace_id") or info.get("request_id") or "")
            for raw in trace["data"].get("spans") or []:
                context = raw.get("context") or {}  # MLflow 2
                trace_id = _hex_id(raw.get("trace_id") or context.get("trace_id"))
                span_id = _hex_id(raw.get("span_id") or context.get("span_id"))
                parent = _hex_id(raw.get("parent_span_id") or raw.get("parent_id") or "")
                attrs = {k: _json_attr(v) for k, v in (raw.get("attributes") or {}).items()}
                kind = str(attrs.get("mlflow.spanType") or raw.get("span_type") or "").upper()
                inputs, outputs = attrs.get("mlflow.spanInputs"), attrs.get("mlflow.spanOutputs")
                status = raw.get("status") or {}
                error = (status.get("message") or "error") if "ERROR" in str(
                    status.get("code") or raw.get("status_code") or "") else None
                if kind in ("LLM", "CHAT_MODEL"):
                    model = attrs.get("mlflow.llm.model") or (inputs or {}).get("model") \
                        if isinstance(inputs, dict) else attrs.get("mlflow.llm.model")
                    mapped = _chat_attributes(model or attrs.get("model"), inputs, outputs,
                                              attrs.get("mlflow.chat.tokenUsage"))
                elif kind == "TOOL":
                    mapped = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": raw.get("name"),
                              "gen_ai.tool.call.arguments": _as_arg(inputs),
                              "gen_ai.tool.call.result": _as_arg(outputs)}
                elif kind == "AGENT" or not parent:
                    mapped = {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": raw.get("name"),
                              "gen_ai.input.messages": json.dumps(_input_messages(inputs) or _as_user(inputs),
                                                                  default=str),
                              "gen_ai.output.messages": json.dumps(_assistant_from(outputs) or [], default=str)}
                else:
                    mapped = {}
                spans.append(_span(trace_id, span_id, parent, str(raw.get("name") or ""),
                                   _nanos(raw.get("start_time_unix_nano") or raw.get("start_time")),
                                   _nanos(raw.get("end_time_unix_nano") or raw.get("end_time")),
                                   mapped, error))
                if name:
                    names[trace_id] = name
        return _convert_spans(spans, names)


# ----- W&B Weave ----------------------------------------------------------------------

_OP = re.compile(r"/op/([^:/]+)(?::[^/]*)?$")


def _op_name(op: Any) -> str:
    text = str(op or "")
    found = _OP.search(text)
    return found.group(1) if found else text


def _is_llm_op(name: str, output: Any) -> bool:
    return (name.endswith(("chat.completions.create", "Messages.create", "messages.create",
                           "responses.create", "generate_content"))
            or (isinstance(output, dict) and ("choices" in output
                                              or (output.get("type") == "message" and "content" in output))))


class WeaveConverter(BaseTraceConverter):
    format_name = "weave"
    description = "W&B Weave calls (calls/stream_query JSONL or Call.to_dict)"
    file_extensions = [".json", ".jsonl"]

    @staticmethod
    def _calls(data: Any) -> List[Dict[str, Any]]:
        items = data.get("calls") if isinstance(data, dict) and isinstance(data.get("calls"), list) else data
        items = items if isinstance(items, list) else [items]
        return [c for c in items if isinstance(c, dict) and "op_name" in c and "trace_id" in c]

    def detect(self, data: Any) -> bool:
        return bool(self._calls(data))

    def convert(self, data: Any, options: Optional[Dict] = None) -> List[CanonicalTrace]:
        spans = []
        for call in self._calls(data):
            name = _op_name(call.get("op_name"))
            inputs = {k: v for k, v in (call.get("inputs") or {}).items() if k != "self"} \
                if isinstance(call.get("inputs"), dict) else call.get("inputs")
            output = call.get("output")
            parent = call.get("parent_id") or ""
            if _is_llm_op(name, output):
                model = (inputs or {}).get("model") if isinstance(inputs, dict) else None
                usage = output.get("usage") if isinstance(output, dict) else None
                attrs = _chat_attributes(model or (output or {}).get("model") if isinstance(output, dict)
                                         else model, inputs, output, usage)
            elif not parent:
                attrs = {"gen_ai.operation.name": "invoke_agent",
                         "gen_ai.agent.name": call.get("display_name") or name,
                         "gen_ai.input.messages": json.dumps(_input_messages(inputs) or _as_user(inputs),
                                                             default=str),
                         "gen_ai.output.messages": json.dumps(_assistant_from(output) or [], default=str)}
            else:
                result = call.get("exception") if call.get("exception") else output
                attrs = {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name,
                         "gen_ai.tool.call.arguments": _as_arg(inputs),
                         "gen_ai.tool.call.result": _as_arg(result)}
            spans.append(_span(str(call["trace_id"]), str(call.get("id")), str(parent), name,
                               _nanos(call.get("started_at")), _nanos(call.get("ended_at")), attrs,
                               call.get("exception") or None))
        return _convert_spans(spans)


# ----- Inspect AI ---------------------------------------------------------------------

def load_inspect_eval(path: str) -> Dict[str, Any]:
    """An Inspect ``.eval`` log (a zip) as the JSON log's shape: its
    ``header.json`` with the per-sample files under ``samples/``."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        header = json.loads(archive.read("header.json")) if "header.json" in names else {}
        samples = [json.loads(archive.read(n)) for n in sorted(names)
                   if n.startswith("samples/") and n.endswith(".json")]
    return {**header, "samples": samples}


def _resolve_attachments(value: Any, attachments: Dict[str, str]) -> Any:
    if isinstance(value, str) and value.startswith("attachment://"):
        return attachments.get(value[len("attachment://"):], value)
    if isinstance(value, list):
        return [_resolve_attachments(v, attachments) for v in value]
    if isinstance(value, dict):
        return {k: _resolve_attachments(v, attachments) for k, v in value.items()}
    return value


def _inspect_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(c.get("text") or "") for c in content
                         if isinstance(c, dict) and c.get("type") == "text" and c.get("text"))
    return ""


class InspectConverter(BaseTraceConverter):
    format_name = "inspect"
    description = "Inspect AI eval logs (.json, or .eval via load_inspect_eval)"
    file_extensions = [".json", ".eval"]

    def detect(self, data: Any) -> bool:
        if isinstance(data, dict) and isinstance(data.get("samples"), list) and "eval" in data:
            return True
        return isinstance(data, dict) and "epoch" in data and isinstance(data.get("messages"), list)

    def convert(self, data: Any, options: Optional[Dict] = None) -> List[CanonicalTrace]:
        from .openai_converter import OpenAIConverter
        task = str(((data.get("eval") or {}).get("task")) or "inspect") if isinstance(data, dict) else "inspect"
        samples = data.get("samples") if isinstance(data, dict) and "samples" in data else [data]
        openai = OpenAIConverter()
        traces = []
        for sample in samples or []:
            if not isinstance(sample, dict):
                continue
            sample = _resolve_attachments(sample, sample.get("attachments") or {})
            messages = []
            for m in sample.get("messages") or []:
                if not isinstance(m, dict):
                    continue
                msg = {"role": m.get("role"), "content": _inspect_text(m.get("content"))}
                if m.get("role") == "assistant" and m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": tc.get("id"), "type": "function", "function": {
                        "name": tc.get("function"),
                        "arguments": json.dumps(tc.get("arguments"), default=str)}}
                        for tc in m["tool_calls"] if isinstance(tc, dict)]
                if m.get("role") == "tool":
                    msg["tool_call_id"] = m.get("tool_call_id")
                messages.append(msg)
            output = sample.get("output") or {}
            trace = openai._convert_chat({"id": f"{task}:{sample.get('id')}:{sample.get('epoch', 1)}",
                                          "messages": messages, "model": output.get("model", ""),
                                          "usage": output.get("usage") or {}}, len(traces))
            scores = {name: {k: s.get(k) for k in ("value", "answer", "explanation") if k in s}
                      for name, s in (sample.get("scores") or {}).items() if isinstance(s, dict)}
            trace.extra_fields.update({"target": sample.get("target"), "scores": scores,
                                       "epoch": sample.get("epoch"), "task": task,
                                       "metadata": {"source": "inspect", "original_id": str(sample.get("id"))}})
            traces.append(trace)
        return traces


# ----- Arize Phoenix ------------------------------------------------------------------

def _snake_any(value: Any) -> Any:
    """A Phoenix OTLP-variant AnyValue ({string_value: ...}) decoded."""
    if not isinstance(value, dict):
        return value
    for key in ("string_value", "int_value", "double_value", "bool_value"):
        if key in value:
            return value[key]
    if "array_value" in value:
        return [_snake_any(v) for v in (value["array_value"] or {}).get("values", [])]
    return None


class PhoenixConverter(BaseTraceConverter):
    format_name = "phoenix"
    description = "Arize Phoenix spans (/v1/projects/<p>/spans, plain or otlpv1)"
    file_extensions = [".json", ".jsonl"]

    @staticmethod
    def _spans(data: Any) -> List[Dict[str, Any]]:
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            data = data["data"]
        if isinstance(data, list) and data and all(isinstance(d, dict) and isinstance(d.get("data"), list)
                                                   for d in data):
            data = [s for page in data for s in page["data"]]  # pages, one per line
        items = data if isinstance(data, list) else [data]
        return [s for s in items if isinstance(s, dict) and (
            isinstance(s.get("context"), dict) or ("span_id" in s and "start_time_unix_nano" in s))]

    def detect(self, data: Any) -> bool:
        return bool(self._spans(data))

    def convert(self, data: Any, options: Optional[Dict] = None) -> List[CanonicalTrace]:
        spans = []
        for raw in self._spans(data):
            context = raw.get("context") or {}
            if isinstance(raw.get("attributes"), list):  # the otlpv1 variant
                attrs = {a.get("key"): _snake_any(a.get("value")) for a in raw["attributes"]
                         if isinstance(a, dict)}
            else:
                attrs = dict(raw.get("attributes") or {})
            if raw.get("span_kind") and "openinference.span.kind" not in attrs:
                attrs["openinference.span.kind"] = raw["span_kind"]
            status = str(raw.get("status_code") or (raw.get("status") or {}).get("code") or "")
            spans.append(_span(
                str(context.get("trace_id") or raw.get("trace_id")),
                str(context.get("span_id") or raw.get("span_id")),
                str(raw.get("parent_id") or raw.get("parent_span_id") or ""), str(raw.get("name") or ""),
                _nanos(raw.get("start_time") or raw.get("start_time_unix_nano")),
                _nanos(raw.get("end_time") or raw.get("end_time_unix_nano")), attrs,
                (raw.get("status_message") or "error") if status in ("ERROR", "2") else None))
        return _convert_spans(spans)


# ----- Pydantic Logfire ---------------------------------------------------------------

class LogfireConverter(BaseTraceConverter):
    format_name = "logfire"
    description = "Pydantic Logfire query rows (records table, /v2/query)"
    file_extensions = [".json", ".jsonl"]

    @staticmethod
    def _rows(data: Any) -> List[Dict[str, Any]]:
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            fields = [f.get("name") for f in ((data.get("schema") or {}).get("fields") or [])
                      if isinstance(f, dict)]
            data = [dict(zip(fields, r)) if isinstance(r, list) and fields else r for r in data["data"]]
        if isinstance(data, list) and data and all(isinstance(d, dict) and d.get("type") == "data"
                                                   for d in data):
            data = [r for message in data for r in message.get("rows") or []]  # NDJSON messages
        items = data if isinstance(data, list) else [data]
        return [r for r in items if isinstance(r, dict) and "span_id" in r and "trace_id" in r
                and ("span_name" in r or "start_timestamp" in r)]

    def detect(self, data: Any) -> bool:
        return bool(self._rows(data))

    def convert(self, data: Any, options: Optional[Dict] = None) -> List[CanonicalTrace]:
        spans = []
        for row in self._rows(data):
            if row.get("kind") not in (None, "span"):
                continue  # logs and span events carry no conversation here
            attrs = _decoded(row.get("attributes")) or {}
            attrs = {k: _decoded(v) for k, v in attrs.items()} if isinstance(attrs, dict) else {}
            if "gen_ai.input.messages" not in attrs and isinstance(attrs.get("request_data"), dict):
                # Logfire's version 1 instrumentation: the request and the reply as they were.
                request, response = attrs["request_data"], attrs.get("response_data") or {}
                attrs.update(_chat_attributes(request.get("model"), request,
                                              response.get("message") and {"role": "assistant",
                                                                           **response["message"]}
                                              if isinstance(response.get("message"), dict) else response,
                                              response.get("usage")))
            for key in ("gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.system_instructions"):
                if isinstance(attrs.get(key), (list, dict)):
                    attrs[key] = json.dumps(attrs[key], default=str)
            spans.append(_span(str(row["trace_id"]), str(row["span_id"]), str(row.get("parent_span_id") or ""),
                               str(row.get("span_name") or row.get("message") or ""),
                               _nanos(row.get("start_timestamp")), _nanos(row.get("end_timestamp")), attrs,
                               row.get("exception_message") if row.get("is_exception") else None))
        return _convert_spans(spans)
