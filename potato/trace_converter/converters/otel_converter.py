"""
OpenTelemetry/OTLP Converter

Converts OpenTelemetry trace exports to Potato's canonical format.

Supported input formats:

1. OTLP JSON export (nested spans):
{
    "resourceSpans": [{
        "scopeSpans": [{
            "spans": [{
                "traceId": "abc123",
                "spanId": "span1",
                "parentSpanId": "",
                "name": "LLM call",
                "startTimeUnixNano": "1700000000000000000",
                "endTimeUnixNano": "1700000001000000000",
                "attributes": [
                    {"key": "gen_ai.prompt", "value": {"stringValue": "..."}},
                    {"key": "gen_ai.completion", "value": {"stringValue": "..."}}
                ]
            }]
        }]
    }]
}

2. Flattened per-span format (from exporters like Braintrust, OpenLLMetry):
[
    {
        "trace_id": "abc123",
        "span_id": "span1",
        "parent_span_id": null,
        "name": "AgentRun",
        "start_time": "2024-01-01T00:00:00Z",
        "end_time": "2024-01-01T00:00:01Z",
        "attributes": {
            "gen_ai.prompt": "...",
            "gen_ai.completion": "...",
            "llm.token_count.prompt": 100
        }
    }
]

Messages are read from, in order of preference:

- the current GenAI conventions: ``gen_ai.system_instructions``,
  ``gen_ai.input.messages`` and ``gen_ai.output.messages`` (a JSON string or a
  structured value), on the span or on its
  ``gen_ai.client.inference.operation.details`` event;
- the older per-message events (``gen_ai.user.message``, ``gen_ai.choice``, ...);
- indexed attributes (OpenLLMetry ``gen_ai.prompt.0.content``, OpenInference
  ``llm.input_messages.0.message.content``);
- the flat ``gen_ai.prompt`` / ``gen_ai.completion`` / ``input.value`` strings.

``execute_tool`` spans (``gen_ai.tool.*``) become a call and its result.

A chat span's input repeats the conversation so far and an ``invoke_agent``
span repeats the request and the final answer, so each message is added once:
the part of a span's input already in the conversation is skipped, and a
span's output is added after the spans nested inside it.
"""

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..base import BaseTraceConverter, CanonicalTrace
from ..retrieval import items_from_openinference, retrieval_set, summary

#: ``gen_ai.operation.name`` values, by the run type they make.
LLM_OPERATIONS = {"chat", "text_completion", "generate_content", "embeddings"}
AGENT_OPERATIONS = {"invoke_agent", "create_agent"}

#: OpenInference ``openinference.span.kind`` values, by run type.
OPENINFERENCE_KINDS = {"LLM": "llm", "TOOL": "tool", "RETRIEVER": "retriever",
                       "AGENT": "chain", "CHAIN": "chain"}

_ROLE_SPEAKER = {"user": "User", "human": "User", "assistant": "Agent", "ai": "Agent",
                 "model": "Agent", "system": "System", "developer": "System",
                 "tool": "Environment", "function": "Environment"}

#: Event names that carry one message each (the conventions before
#: ``gen_ai.input.messages``), with the role each one implies.
_MESSAGE_EVENTS = {"gen_ai.system.message": "system", "gen_ai.user.message": "user",
                   "gen_ai.assistant.message": "assistant", "gen_ai.tool.message": "tool"}

_INDEXED = (
    (re.compile(r"^gen_ai\.prompt\.(\d+)\.(.+)$"), "input"),
    (re.compile(r"^gen_ai\.completion\.(\d+)\.(.+)$"), "output"),
    (re.compile(r"^llm\.input_messages\.(\d+)\.message\.(.+)$"), "input"),
    (re.compile(r"^llm\.output_messages\.(\d+)\.message\.(.+)$"), "output"),
)

Piece = Tuple[tuple, Dict[str, str]]  # (fingerprint, turn without run_id)


def _any_value(value: Any) -> Any:
    """Decode one OTLP AnyValue, structured values included."""
    if not isinstance(value, dict):
        return value
    for vtype in ("stringValue", "boolValue", "intValue", "doubleValue", "bytesValue"):
        if vtype in value:
            return value[vtype]
    if "arrayValue" in value:
        return [_any_value(v) for v in (value["arrayValue"] or {}).get("values", [])]
    if "kvlistValue" in value:
        return {kv.get("key", ""): _any_value(kv.get("value"))
                for kv in (value["kvlistValue"] or {}).get("values", [])
                if isinstance(kv, dict)}
    return None


def _maybe_json(value: Any) -> Any:
    if isinstance(value, str) and value.strip()[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _normalize_messages(raw: Any, default_role: str = "") -> List[dict]:
    """Messages as ``[{"role", "parts": [...]}, ...]`` from any accepted shape.

    Accepts the conventions' ``parts`` messages, OpenAI-style ``content`` /
    ``tool_calls`` messages, and a bare list of parts (system instructions).
    """
    raw = _maybe_json(raw)
    if raw is None or raw == "" or raw == []:
        return []
    if isinstance(raw, str):
        return [{"role": default_role, "parts": [{"type": "text", "content": raw}]}]
    if isinstance(raw, dict):
        raw = raw.get("messages", [raw]) if "role" not in raw and "parts" not in raw else [raw]
    if not isinstance(raw, list):
        return []
    if raw and all(isinstance(p, dict) and "type" in p and "role" not in p for p in raw):
        return [{"role": default_role or "system", "parts": raw}]
    messages = []
    for m in raw:
        if isinstance(m, str):
            messages.append({"role": default_role, "parts": [{"type": "text", "content": m}]})
            continue
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or default_role)
        if isinstance(m.get("parts"), list):
            messages.append({"role": role, "parts": m["parts"]})
            continue
        parts = []
        content = _maybe_json(m.get("content"))
        if isinstance(content, list):
            for c in content:
                if isinstance(c, dict):
                    parts.append({"type": "text", "content": c.get("text") or c.get("content")})
                elif c:
                    parts.append({"type": "text", "content": str(c)})
        elif content not in (None, ""):
            if role in ("tool", "function"):
                parts.append({"type": "tool_call_response", "id": m.get("tool_call_id") or m.get("id"),
                              "response": content})
            else:
                parts.append({"type": "text", "content": content})
        for tc in _maybe_json(m.get("tool_calls")) or []:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
            parts.append({"type": "tool_call", "id": tc.get("id"), "name": fn.get("name"),
                          "arguments": fn.get("arguments")})
        messages.append({"role": role, "parts": parts})
    return messages


def _call_piece(name: Any, arguments: Any, call_id: Any) -> Piece:
    """A tool call. Keyed by its call id when it has one, else by its content.

    Only id keys identify one call: two identical calls without ids (a tool
    polled twice) are two calls, so content keys match by position only.
    """
    args = _maybe_json(arguments)
    args_text = args if isinstance(args, str) else _as_text(args) if args is not None else ""
    key = ("call", "id", str(call_id)) if call_id else ("call", "c", f"{name}|{args_text}")
    return key, {"speaker": "Agent (Action)", "text": f"{name or 'tool'}({args_text})",
                 "_tool": str(name or "")}


def _result_piece(response: Any, call_id: Any) -> Piece:
    text = _as_text(_maybe_json(response))
    key = ("result", "id", str(call_id)) if call_id else ("result", "c", text)
    return key, {"speaker": "Environment", "text": text}


# A span status code: a number in OTLP/JSON, its name once protobuf is decoded.
_STATUS_CODES = {1: "success", 2: "error",
                 "STATUS_CODE_OK": "success", "STATUS_CODE_ERROR": "error"}


def _span_usage(attrs: dict) -> Optional[Tuple[int, Optional[int], Optional[int]]]:
    """Tokens one span reports as (total, input, output): input plus output, or
    its total alone, with no split, when it reports only that."""
    def first(*keys):
        for k in keys:
            try:
                if attrs.get(k) not in (None, ""):
                    return int(attrs[k])
            except (TypeError, ValueError):
                continue
        return None
    tin = first("gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens",
                "llm.token_count.prompt")
    tout = first("gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens",
                 "llm.token_count.completion")
    if tin is not None or tout is not None:
        return (tin or 0) + (tout or 0), tin or 0, tout or 0
    total = first("llm.token_count.total", "llm.usage.total_tokens")
    return None if total is None else (total, None, None)


def _message_pieces(message: dict) -> List[Piece]:
    """One message as the turns it shows as, each with a fingerprint."""
    role = (message.get("role") or "").lower()
    speaker = _ROLE_SPEAKER.get(role, "Agent" if not role else role.title())
    pieces: List[Piece] = []
    texts: List[str] = []

    def flush():
        if texts:
            text = "\n".join(texts)
            pieces.append((("text", speaker, text.strip()), {"speaker": speaker, "text": text}))
            texts.clear()

    for part in message.get("parts") or []:
        if not isinstance(part, dict):
            continue
        ptype = part.get("type") or "text"
        if ptype in ("tool_call", "function_call"):
            flush()
            pieces.append(_call_piece(part.get("name"), part.get("arguments"), part.get("id")))
        elif ptype == "tool_call_response":
            flush()
            pieces.append(_result_piece(part.get("response", part.get("result")), part.get("id")))
        elif ptype in ("reasoning", "thinking"):
            flush()
            text = _as_text(part.get("content"))
            if text:
                pieces.append((("text", "Agent (Thought)", text.strip()),
                               {"speaker": "Agent (Thought)", "text": text}))
        elif ptype == "text" and speaker == "Environment":
            flush()
            pieces.append(_result_piece(part.get("content"), message.get("tool_call_id")))
        else:
            content = part.get("content")
            if content is None and ptype != "text":
                content = f"[{ptype}: {part.get('mime_type') or part.get('uri') or ''}]"
            text = _as_text(content)
            if text:
                texts.append(text)
    flush()
    return pieces


class OTELConverter(BaseTraceConverter):
    """Converter for OpenTelemetry/OTLP trace exports."""

    format_name = "otel"
    description = "OpenTelemetry/OTLP trace exports (GenAI Semantic Conventions)"
    file_extensions = [".json", ".jsonl"]

    def convert(self, data: Any, options: Optional[Dict] = None) -> List[CanonicalTrace]:
        options = options or {}
        return [self.convert_trace(trace_id, spans)
                for trace_id, spans in self.spans_by_trace(data).items()]

    def spans_by_trace(self, data: Any) -> Dict[str, List[dict]]:
        """The export's spans, flattened and grouped by trace id.

        An OTel SDK exports in batches, so one trace's spans can arrive in
        several exports; the ingest route keeps each trace's spans and merges
        a later batch into them before converting again.
        """
        if self._is_otlp_format(data):
            spans = self._extract_otlp_spans(data)
        else:
            spans = data if isinstance(data, list) else [data]
        return self._group_by_trace(spans)

    def convert_trace(self, trace_id: str, spans: List[dict]) -> CanonicalTrace:
        """Convert one trace's spans (as ``spans_by_trace`` returns them)."""
        return self._convert_trace_group(trace_id, list(spans), 0)

    @staticmethod
    def span_key(span: dict) -> str:
        """A span's id, for merging batches of the same trace."""
        return str(span.get("span_id", span.get("spanId", "")) or "")

    def _extract_otlp_spans(self, data: Any) -> List[dict]:
        """Extract flat span list from OTLP nested format."""
        spans = []
        resource_spans = data if isinstance(data, dict) else {}
        for rs in resource_spans.get("resourceSpans", []):
            for ss in rs.get("scopeSpans", []):
                for span in ss.get("spans", []):
                    flat = {
                        "trace_id": span.get("traceId", ""),
                        "span_id": span.get("spanId", ""),
                        "parent_span_id": span.get("parentSpanId", ""),
                        "name": span.get("name", ""),
                        "start_time_nano": span.get("startTimeUnixNano", "0"),
                        "end_time_nano": span.get("endTimeUnixNano", "0"),
                        "attributes": self._flatten_otlp_attributes(
                            span.get("attributes", [])
                        ),
                        "status": span.get("status", {}),
                        "events": [
                            {"name": e.get("name", ""),
                             "attributes": self._flatten_otlp_attributes(
                                 e.get("attributes", []))}
                            for e in span.get("events") or [] if isinstance(e, dict)
                        ],
                    }
                    spans.append(flat)
        return spans

    def _flatten_otlp_attributes(self, attrs: list) -> dict:
        """Convert OTLP attribute list to flat dict."""
        result = {}
        for attr in attrs:
            if not isinstance(attr, dict):
                continue
            result[attr.get("key", "")] = _any_value(attr.get("value", {}))
        return result

    def _group_by_trace(self, spans: List[dict]) -> Dict[str, List[dict]]:
        """Group spans by trace_id, preserving order."""
        groups: Dict[str, List[dict]] = {}
        for span in spans:
            if not isinstance(span, dict):
                continue
            trace_id = span.get("trace_id", span.get("traceId", ""))
            if not trace_id:
                trace_id = f"trace_{len(groups)}"
            if trace_id not in groups:
                groups[trace_id] = []
            groups[trace_id].append(span)
        return groups

    def _convert_trace_group(self, trace_id: str, spans: List[dict],
                             index: int) -> CanonicalTrace:
        """Convert a group of spans belonging to the same trace."""
        # Sort by start time; the sort is stable, so untimed spans keep their order.
        spans.sort(key=lambda s: self._get_start_time(s))

        conversation: List[Dict[str, str]] = []
        emitted: List[tuple] = []  # fingerprint of each turn, in order
        emitted_by: List[str] = []  # the span that added each turn
        task_description = ""
        total_tokens = 0
        model = ""
        agent_name = ""
        conversation_id = ""
        provider = ""

        # Find root span (no parent)
        root_span = None
        for span in spans:
            parent = span.get("parent_span_id", span.get("parentSpanId", ""))
            if not parent:
                root_span = span
                break

        if root_span:
            task_description = root_span.get("name", "")

        # Preserve the span hierarchy as a run tree (sub-agent view); each
        # conversation turn is tagged with the span that produced it.
        run_tree = []
        span_ids = {span.get("span_id", span.get("spanId", "")) for span in spans}
        parent_of: Dict[str, Optional[str]] = {}
        for i, span in enumerate(spans):
            span_id = str(span.get("span_id", span.get("spanId", "")) or f"span-{i}")
            parent = span.get("parent_span_id", span.get("parentSpanId", "")) or None
            attrs = span.get("attributes", {})
            status = span.get("status")
            if isinstance(status, dict):
                status = _STATUS_CODES.get(status.get("code"))
            parent_of[span_id] = str(parent) if parent in span_ids else None
            run_tree.append({
                "id": span_id,
                # Orphan parents (span outside this export) become roots
                "parent_id": parent if parent in span_ids else None,
                "name": span.get("name", "") or self._run_type(attrs),
                "run_type": self._run_type(attrs),
                "status": status,
                "turn_range": None,
            })

        turns_of: Dict[str, List[int]] = {}
        usage_of: Dict[str, Tuple[int, Optional[int], Optional[int]]] = {}
        retrieval: List[Dict[str, Any]] = []

        # Tool calls shown so far, for pairing an execute_tool span that has
        # no call id with the call a chat span already showed.
        calls: List[Dict[str, Any]] = []

        def emit(piece: Piece, run_id: str):
            fp, turn = piece
            turn = dict(turn)
            tool = turn.pop("_tool", None)
            if fp[0] == "call":
                calls.append({"name": tool, "fp": fp, "answered": False})
            elif fp[0] == "result":
                for call in reversed(calls):
                    if not call["answered"] and (fp[1] != "id" or call["fp"][2] == fp[2]):
                        call["answered"] = True
                        break
            turns_of.setdefault(run_id, []).append(len(conversation))
            conversation.append({**turn, "run_id": run_id})
            emitted.append(fp)
            emitted_by.append(run_id)

        def new_part(pieces: List[Piece]) -> List[Piece]:
            """The part of a span's input the conversation does not have yet.

            A chat span's input repeats the conversation so far. Find where the
            conversation's last turns (up to three) end in the input and take
            what follows. A framework that trims or summarizes old history may
            not repeat all three, so next align on the latest turn alone. When
            the input has neither, skip the longest prefix of it found in the
            conversation, in order.
            """
            fps = [p[0] for p in pieces]
            n = len(emitted)
            for k in range(len(fps), 0, -1):
                w = min(k, n, 3)
                if w and fps[k - w:k] == emitted[n - w:]:
                    return pieces[k:]
            # Trimmed history: what precedes the latest turn may be a summary
            # the conversation never had. Align on the latest turn alone.
            if n:
                for k in range(len(fps), 0, -1):
                    if fps[k - 1] == emitted[-1]:
                        return pieces[k:]
            j = 0
            for k, fp in enumerate(fps):
                try:
                    j = emitted.index(fp, j) + 1
                except ValueError:
                    return pieces[k:]
            return []

        def emit_new(pieces: List[Piece], run_id: str, history: bool):
            """Add the pieces the conversation does not have yet.

            For ``history`` pieces (a span's input), see ``new_part``. An output
            is skipped when it repeats the turn just before it (an agent span's
            final answer, already shown by its last chat span). A call or
            result with an id is shown once; system instructions once.
            """
            if history:
                pieces = new_part(pieces)
            for piece in pieces:
                fp = piece[0]
                if fp[0] in ("call", "result") and fp[1] == "id" and fp in emitted:
                    continue
                if fp[0] == "text" and fp[1] == "System" and fp in emitted:
                    continue
                if not history and fp[0] == "text" and emitted and fp == emitted[-1]:
                    continue
                if not history and fp[0] in ("call", "result") and any(
                        e == fp and is_ancestor(run_id, by)
                        for e, by in zip(emitted, emitted_by)):
                    continue  # a tool span nested in this one already showed it
                emit(piece, run_id)

        def emit_tool(name, arguments, result, call_id, run_id: str):
            """An execute_tool span: its call, unless a chat span showed it, and result."""
            call = _call_piece(name, arguments, call_id)
            shown = call[0] in emitted if call_id else any(
                c["name"] == str(name or "") and not c["answered"] for c in calls)
            if not shown:
                emit(call, run_id)
            if result is not None:
                res = _result_piece(result, call_id)
                if not (call_id and res[0] in emitted):
                    emit(res, run_id)

        def is_ancestor(anc: str, sid: str) -> bool:
            seen = set()
            cur = parent_of.get(sid)
            while cur and cur not in seen:
                if cur == anc:
                    return True
                seen.add(cur)
                cur = parent_of.get(cur)
            return False

        # A span's output is added once the spans nested inside it are done.
        deferred: List[Tuple[str, List[Piece]]] = []

        def flush_until(sid: Optional[str]):
            while deferred and (sid is None or not is_ancestor(deferred[-1][0], sid)):
                run_id, pieces = deferred.pop()
                emit_new(pieces, run_id, history=False)

        for i, span in enumerate(spans):
            span_run_id = run_tree[i]["id"]
            flush_until(span_run_id)
            attrs = span.get("attributes", {})
            span_name = span.get("name", "")

            span_model = (attrs.get("gen_ai.request.model") or attrs.get("gen_ai.response.model")
                          or attrs.get("llm.model") or attrs.get("llm.model_name") or "")
            if span_model and not model:
                model = str(span_model)
            agent_name = agent_name or str(attrs.get("gen_ai.agent.name") or "")
            conversation_id = conversation_id or str(attrs.get("gen_ai.conversation.id") or "")
            provider = provider or str(attrs.get("gen_ai.provider.name")
                                       or attrs.get("gen_ai.system") or "")

            usage = _span_usage(attrs)
            if usage is not None:
                usage_of[span_run_id] = usage

            # A retriever span: its documents as a typed set, and one turn that
            # says what was retrieved (not the query and a JSON blob of docs).
            items = items_from_openinference(attrs)
            if items is not None or run_tree[i]["run_type"] == "retriever":
                rset = retrieval_set(
                    items or [], query=str(attrs.get("input.value") or ""),
                    run_id=span_run_id, status="available" if items is not None else "unavailable")
                rset["index"] = len(retrieval)
                retrieval.append(rset)
                emit((("retrieval", span_run_id),
                      {"speaker": "Retrieval", "text": summary(rset),
                       "retrieval_index": rset["index"]}), span_run_id)
                continue

            messages = self._span_messages(span)
            gen_tool = self._execute_tool(attrs)
            if messages is not None or gen_tool is not None:
                if messages is not None:
                    system, inputs, outputs = messages
                    emit_new([p for m in system for p in _message_pieces(m)],
                             span_run_id, history=False)
                    emit_new([p for m in inputs for p in _message_pieces(m)],
                             span_run_id, history=True)
                    deferred.append((span_run_id,
                                     [p for m in outputs for p in _message_pieces(m)]))
                if gen_tool is not None:
                    emit_tool(*gen_tool, span_run_id)
                continue

            # Flat strings: GenAI Semantic Conventions before message lists,
            # with OpenInference aliases (input.value / output.value). Those
            # aliases are every span's input and output, so they are a person
            # and the agent talking only on an LLM span or the root: a TOOL
            # span's input.value is the tool's arguments (shown as a "User"
            # turn before), and a nested CHAIN span's is data passed inward.
            run_type = run_tree[i]["run_type"]
            # A root TOOL span is a tool call: its call and result below.
            conversational = run_type == "llm" or (span is root_span and run_type != "tool")
            prompt = (attrs.get("gen_ai.prompt") or attrs.get("gen_ai.request.prompt")
                      or attrs.get("llm.input_messages")
                      or (attrs.get("input.value") if conversational else None) or "")
            completion = (attrs.get("gen_ai.completion") or attrs.get("gen_ai.response.completion")
                          or attrs.get("llm.output_messages")
                          or (attrs.get("output.value") if conversational else None) or "")

            # Build conversation turns (tagged with the producing span)
            if prompt:
                emit((("text", "User", str(prompt).strip()),
                      {"speaker": "User", "text": str(prompt)}), span_run_id)

            if completion:
                emit((("text", "Agent", str(completion).strip()),
                      {"speaker": "Agent", "text": str(completion)}), span_run_id)

            # Tool spans (OpenInference uses tool.parameters / output.value)
            tool_name = attrs.get("tool.name", "")
            tool_input = (attrs.get("tool.input") or attrs.get("tool.parameters")
                          or (attrs.get("input.value") if run_type == "tool" else None) or "")
            tool_output = (attrs.get("tool.output")
                           or (attrs.get("output.value") if run_type == "tool" else None) or "")

            if tool_name or (not prompt and not completion and tool_input):
                if tool_input:
                    text = (f"{tool_name or span_name}({tool_input})"
                            if tool_name or span_name else str(tool_input))
                    emit((("call", text), {"speaker": "Agent (Action)", "text": text}),
                         span_run_id)
                if tool_output:
                    emit((("result", str(tool_output)),
                          {"speaker": "Environment", "text": str(tool_output)}), span_run_id)

            # If span has no GenAI attributes but has a meaningful name,
            # and is not root, add as a system event
            if not prompt and not completion and not tool_name and not tool_input:
                if span != root_span and span_name:
                    duration = self._compute_duration(span)
                    if duration:
                        speaker = f"System ({span_name})"
                        emit((("text", speaker, duration),
                              {"speaker": speaker, "text": f"Duration: {duration}"}),
                             span_run_id)

        flush_until(None)

        # An agent span often reports the total of the chat spans inside it;
        # count a span's tokens only when no span nested in it reports any.
        leaf_usage = [n for sid, n in usage_of.items()
                      if not any(is_ancestor(sid, other) for other in usage_of if other != sid)]
        total_tokens = sum(total for total, _, _ in leaf_usage)

        # An agent span's name is "invoke_agent <agent>", which names the agent,
        # not the task: the task is what the user asked.
        if root_span and root_span.get("attributes", {}).get(
                "gen_ai.operation.name") in AGENT_OPERATIONS:
            first_request = next((t["text"] for t in conversation if t["speaker"] == "User"), "")
            task_description = first_request or task_description

        for node in run_tree:
            idx = turns_of.get(node["id"])
            if idx:
                node["turn_range"] = [min(idx), max(idx)]

        # Build metadata table
        metadata_table = [
            {"Property": "Spans", "Value": str(len(spans))}
        ]
        if agent_name:
            metadata_table.append({"Property": "Agent", "Value": agent_name})
        if model:
            metadata_table.append({"Property": "Model", "Value": model})
        if provider:
            metadata_table.append({"Property": "Provider", "Value": provider})
        if conversation_id:
            metadata_table.append({"Property": "Conversation", "Value": conversation_id})
        if total_tokens:
            metadata_table.append({"Property": "Total Tokens", "Value": str(total_tokens)})

        # Only carry a run tree when there is real hierarchy to show
        extra_fields: Dict[str, Any] = {}
        if len(run_tree) > 1 and any(n["parent_id"] for n in run_tree):
            extra_fields["run_tree"] = run_tree
        if conversation_id:
            extra_fields["conversation_id"] = conversation_id
        if retrieval:
            extra_fields["retrieval"] = retrieval
        # What the run consumed, for budget checks (resource_budget): tokens,
        # model calls (the spans that report tokens, counted once each, as
        # above) and the wall-clock time from the first span to the last.
        usage: Dict[str, Any] = {}
        if total_tokens:
            usage["total_tokens"] = total_tokens
            usage["llm_calls"] = len(leaf_usage)
            # Input and output are priced differently, so the split is kept,
            # unless a span reported only a total.
            if all(tin is not None for _, tin, _ in leaf_usage):
                usage["input_tokens"] = sum(tin for _, tin, _ in leaf_usage)
                usage["output_tokens"] = sum(tout for _, _, tout in leaf_usage)
        starts, ends = [], []
        for span in spans:
            try:
                start, end = int(span.get("start_time_nano") or 0), int(span.get("end_time_nano") or 0)
            except (TypeError, ValueError):
                continue
            if start and end >= start:
                starts.append(start)
                ends.append(end)
        if starts:
            usage["duration_ms"] = round((max(ends) - min(starts)) / 1_000_000, 1)
        if usage:
            extra_fields["usage"] = usage
        # The run's outcome is its root span's: an agent can recover from a
        # step that failed.
        root_status = next((n["status"] for n, span in zip(run_tree, spans)
                            if span is root_span), None)
        if root_status:
            extra_fields["status"] = root_status

        return CanonicalTrace(
            id=trace_id,
            task_description=task_description or f"OTEL Trace {trace_id[:16]}",
            conversation=conversation,
            agent_name=agent_name or model,
            metadata_table=metadata_table,
            extra_fields=extra_fields,
        )

    @staticmethod
    def _run_type(attrs: dict) -> str:
        op = attrs.get("gen_ai.operation.name")
        kind = OPENINFERENCE_KINDS.get(str(attrs.get("openinference.span.kind") or "").upper())
        if op == "execute_tool" or attrs.get("tool.name") or attrs.get("tool.parameters") \
                or attrs.get("tool.input"):
            return "tool"
        if op in AGENT_OPERATIONS:
            return "chain"
        if op in LLM_OPERATIONS:
            return "llm"
        if kind:
            return kind
        if any(k.startswith(("gen_ai.", "llm.")) for k in attrs):
            return "llm"
        return "chain"

    @staticmethod
    def _execute_tool(attrs: dict) -> Optional[tuple]:
        """``(name, arguments, result, call_id)`` for an ``execute_tool`` span."""
        if attrs.get("gen_ai.operation.name") != "execute_tool" and not (
                attrs.get("gen_ai.tool.name")
                and attrs.get("gen_ai.operation.name") not in LLM_OPERATIONS):
            return None
        return (attrs.get("gen_ai.tool.name"), attrs.get("gen_ai.tool.call.arguments"),
                attrs.get("gen_ai.tool.call.result"), attrs.get("gen_ai.tool.call.id"))

    @staticmethod
    def _span_events(span: dict) -> List[dict]:
        events = []
        for e in span.get("events") or []:
            if not isinstance(e, dict):
                continue
            attrs = e.get("attributes") or {}
            if isinstance(attrs, list):
                attrs = {a.get("key", ""): _any_value(a.get("value"))
                         for a in attrs if isinstance(a, dict)}
            events.append({"name": e.get("name", ""), "attributes": attrs,
                           "body": e.get("body")})
        return events

    def _span_messages(self, span: dict) -> Optional[Tuple[List[dict], List[dict], List[dict]]]:
        """``(system, inputs, outputs)`` messages, or None for a flat-string span."""
        attrs = span.get("attributes", {})
        keys = ("gen_ai.system_instructions", "gen_ai.input.messages", "gen_ai.output.messages")

        def from_keys(source: dict):
            if not any(source.get(k) not in (None, "", []) for k in keys):
                return None
            return (_normalize_messages(source.get(keys[0]), "system"),
                    _normalize_messages(source.get(keys[1]), "user"),
                    _normalize_messages(source.get(keys[2]), "assistant"))

        found = from_keys(attrs)
        if found is not None:
            return found

        events = self._span_events(span)
        for ev in events:
            if ev["name"] == "gen_ai.client.inference.operation.details":
                found = from_keys(ev["attributes"])
                if found is not None:
                    return found

        inputs: List[dict] = []
        outputs: List[dict] = []
        for ev in events:
            ev_attrs = ev["attributes"]
            # Sent as a log record, the event's fields are its body, a map
            # ({"content": ..., "tool_calls": ...}; a choice's {"message": ...}).
            body = _maybe_json(ev.get("body"))
            fields = {**body, **ev_attrs} if isinstance(body, dict) else ev_attrs
            if ev["name"] in _MESSAGE_EVENTS:
                role = _MESSAGE_EVENTS[ev["name"]]
                content = fields.get("content", body if not isinstance(body, dict) else None)
                msg = {"role": role, "content": content,
                       "tool_calls": fields.get("tool_calls"),
                       "tool_call_id": fields.get("id")}
                inputs.extend(_normalize_messages([msg], role))
            elif ev["name"] == "gen_ai.choice":
                message = _maybe_json(fields.get("message", body))
                outputs.extend(_normalize_messages(
                    [message] if isinstance(message, dict) else message, "assistant"))
        if inputs or outputs:
            return [], inputs, outputs

        indexed: Dict[str, Dict[int, Dict[str, Any]]] = {"input": {}, "output": {}}
        for key, value in attrs.items():
            for pattern, side in _INDEXED:
                m = pattern.match(key)
                if m:
                    indexed[side].setdefault(int(m.group(1)), {})[m.group(2)] = value
                    break
        if not indexed["input"] and not indexed["output"]:
            return None
        return ([], self._indexed_messages(indexed["input"], "user"),
                self._indexed_messages(indexed["output"], "assistant"))

    @staticmethod
    def _indexed_messages(by_index: Dict[int, Dict[str, Any]], default_role: str) -> List[dict]:
        """Rebuild messages from ``<prefix>.<i>.<field>`` attributes."""
        messages = []
        for i in sorted(by_index):
            fields = by_index[i]
            calls: Dict[int, Dict[str, Any]] = {}
            for name, value in fields.items():
                m = re.match(r"^tool_calls\.(\d+)\.(?:tool_call\.)?(?:function\.)?(\w+)$", name)
                if m:
                    calls.setdefault(int(m.group(1)), {})[m.group(2)] = value
            texts = [v for k, v in sorted(fields.items())
                     if re.match(r"^contents\.\d+\.message_content\.text$", k)]
            content = fields.get("content")
            if content is None and texts:
                content = "\n".join(str(t) for t in texts)
            messages.append({
                "role": fields.get("role") or default_role,
                "content": content,
                "tool_calls": [{"id": c.get("id"), "function": {
                    "name": c.get("name"), "arguments": c.get("arguments")}}
                    for _, c in sorted(calls.items())],
                "tool_call_id": fields.get("tool_call_id"),
            })
        return _normalize_messages(messages, default_role)

    def _get_start_time(self, span: dict) -> int:
        """Start time in nanoseconds, for sorting; 0 when the span has none."""
        try:
            nano = int(span.get("start_time_nano") or 0)
        except (ValueError, TypeError):
            nano = 0
        if nano:
            return nano
        start = span.get("start_time") or span.get("startTime")
        if isinstance(start, (int, float)):
            return int(start)
        if isinstance(start, str) and start:
            try:
                moment = datetime.fromisoformat(start.replace("Z", "+00:00"))
            except ValueError:
                return 0
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return int(moment.timestamp() * 1_000_000_000)
        return 0

    def _compute_duration(self, span: dict) -> str:
        """Compute human-readable duration from span timestamps."""
        try:
            start = int(span.get("start_time_nano", "0"))
            end = int(span.get("end_time_nano", "0"))
            if start and end and end > start:
                duration_ms = (end - start) / 1_000_000
                if duration_ms < 1000:
                    return f"{duration_ms:.0f}ms"
                return f"{duration_ms / 1000:.2f}s"
        except (ValueError, TypeError):
            pass
        return ""

    def _is_otlp_format(self, data: Any) -> bool:
        """Check if data is in OTLP nested format."""
        return isinstance(data, dict) and "resourceSpans" in data

    def detect(self, data: Any) -> bool:
        # OTLP nested format
        if isinstance(data, dict) and "resourceSpans" in data:
            return True

        # Flattened per-span format
        items = data if isinstance(data, list) else [data]
        if not items:
            return False
        first = items[0]
        if not isinstance(first, dict):
            return False

        # Must have trace_id + span_id (distinguishes from other formats)
        has_trace_id = "trace_id" in first or "traceId" in first
        has_span_id = "span_id" in first or "spanId" in first
        return has_trace_id and has_span_id
