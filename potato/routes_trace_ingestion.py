"""
Trace Ingestion API Routes

Provides endpoints for receiving agent traces from external platforms:
- POST /api/traces/webhook       - Generic webhook receiver
- POST /api/traces/langsmith     - LangSmith-specific webhook
- POST /api/traces/otel          - OTLP span export (JSON or protobuf, optionally gzipped);
                                   also at /api/traces/otel/v1/traces
- GET  /api/traces/stream        - SSE stream for new trace notifications
- GET  /api/traces/status        - Ingestion status and stats
"""

import hashlib
import json
import logging
from datetime import datetime
import os
import re
import threading
import time
from functools import wraps

from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    request,
    session as flask_session,
    redirect,
    url_for,
)

from potato.trace_ingestion.webhook_receiver import WebhookReceiver
from potato.trace_ingestion.sse_notifier import SSENotifier

logger = logging.getLogger(__name__)

trace_ingestion_bp = Blueprint("trace_ingestion", __name__)

# Module-level state
_sse_notifier = SSENotifier()
_stats = {"received": 0, "processed": 0, "updated": 0, "held": 0, "errors": 0,
          "last_received": None}


def _login_required(f):
    """Require user authentication."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if "username" not in flask_session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def _get_webhook_receiver():
    """Create a webhook receiver from the current app config.

    Always reads from current_app.config so that each Flask app instance
    uses its own trace_ingestion settings (important when multiple test
    servers run in the same process).
    """
    ingestion_config = current_app.config.get("trace_ingestion", {})
    api_key = ingestion_config.get("api_key", "")
    return WebhookReceiver(
        api_key=api_key,
        allow_unauthenticated=bool(ingestion_config.get("allow_unauthenticated", False)),
    )


def _trace_file_path(traces_dir: str, trace_id) -> str:
    """Where a trace is saved: one file directly inside traces_dir.

    The id comes from the request body (an OTLP traceId is passed through
    as-is), so it is never used as a path. An id made only of safe characters
    and no capital letters keeps its name; any other id, or one too long for
    a file name (macOS allows 255 bytes), is cleaned, cut to 100 characters
    and suffixed with a hash of the original, so two ids that clean to the
    same text get different files, and so do "Item1" and "item1" on a file
    system that does not tell case apart (macOS, Windows).
    """
    raw = str(trace_id)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", raw).lstrip(".")
    if not safe or safe != raw or len(safe) > 100 or safe != safe.lower():
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        safe = f"{safe[:100] or 'trace'}_{digest}"
    root = os.path.realpath(traces_dir)
    path = os.path.realpath(os.path.join(root, f"{safe}.json"))
    if not path.startswith(root + os.sep):
        raise ValueError("trace id does not name a file inside the traces directory")
    return path


def _traces_dir() -> str:
    """``<task_dir>/ingested_traces``, created on first use.

    The potato config holds task_dir; Flask's app.config does not, which wrote
    traces under the working directory.
    """
    from potato.server_utils.config_module import config as potato_config
    task_dir = potato_config.get("task_dir") or current_app.config.get("task_dir", ".")
    traces_dir = os.path.join(task_dir, "ingested_traces")
    os.makedirs(traces_dir, exist_ok=True)
    return traces_dir


def _pii_settings():
    """``trace_ingestion.pii_redaction`` when it is on, else None."""
    settings = (current_app.config.get("trace_ingestion") or {}).get("pii_redaction") or {}
    return settings if settings.get("enabled") else None


def _mask(value):
    """``(value, counts)`` with personal data masked when the config asks for it."""
    settings = _pii_settings()
    if settings is None:
        return value, {}
    from potato.labeling_engine.governance.redact import redact_value
    return redact_value(value, settings.get("categories"))


def _mask_spans(spans: list) -> list:
    """Raw spans with their attribute and event text masked; ids and times kept."""
    if _pii_settings() is None:
        return spans
    out = []
    for span in spans:
        if not isinstance(span, dict):
            out.append(span)
            continue
        span = dict(span)
        for key in ("attributes", "events"):
            if key in span:
                span[key], _ = _mask(span[key])
        out.append(span)
    return out


#: Serializes the read-merge-write of one OTel trace's spans across requests.
_otel_merge_lock = threading.Lock()


def _inject_trace(trace: dict, update_existing: bool = False):
    """Inject a normalized trace as a new annotation item.

    With ``update_existing``, a trace whose id is already an item replaces that
    item's data (its annotations are kept). The OTel route uses this because an
    SDK exports one trace in several batches; every other source adds once.

    Returns a truthy value on success ("added", "updated", "held" when an
    annotated item kept its version, or "already_present" when the id is
    already an item and ``update_existing`` is off) and False on failure.
    """
    try:
        from potato.item_state_management import get_item_state_manager
        from potato.server_utils.config_module import config as potato_config
        from potato.server_utils.runtime_items import record_runtime_item

        ism = get_item_state_manager()
        traces_dir = _traces_dir()

        # Masked before anything is written: the file, the item, the journal.
        trace_id = trace.get("id", f"trace_{int(time.time())}")
        trace, _ = _mask(trace)
        trace["id"] = trace_id  # an id is an identifier, not personal data
        if _pii_settings() is not None:
            # Counted from the stored text, so it stays right when an OTel
            # trace's spans were masked on arrival and merged over batches.
            found = re.findall(r"\[(EMAIL|URL|IP|CARD|SSN|PHONE|HANDLE)\]", json.dumps(trace))
            if found:
                counts = {}
                for cat in found:
                    counts[cat.lower()] = counts.get(cat.lower(), 0) + 1
                trace["pii_redaction"] = {"categories": counts}
        trace_path = _trace_file_path(traces_dir, trace_id)
        item_data = {
            "id": trace_id,
            "text": trace.get("task_description", "Ingested trace"),
            **trace,
        }
        # The sender chose every key, so no value is ever read as a server
        # file path (item_files.py). Set after **trace: a payload cannot clear it.
        from potato.server_utils.item_files import mark_untrusted
        mark_untrusted(item_data, "trace_ingestion")

        if update_existing and ism.has_item(trace_id):
            old = ism.get_item(trace_id).get_data() or {}
            annotated = bool(getattr(ism, "instance_annotators", {}).get(trace_id))
            old_turns = old.get("conversation") or []
            if annotated and trace.get("conversation", [])[:len(old_turns)] != old_turns:
                # Annotations point at turns by position. A batch that only adds
                # turns keeps them valid; one that would change turns already
                # annotated is held, and the item keeps what was annotated.
                _stats["held"] += 1
                logger.warning(
                    "Trace %s is annotated and the new batch changes turns already "
                    "shown; the item keeps its annotated version", trace_id)
                return "held"
            with open(trace_path, "w", encoding="utf-8") as f:
                json.dump(trace, f, indent=2)
            ism.update_item(trace_id, item_data)
            # The journal replays the latest record for an id on restart.
            record_runtime_item(potato_config, trace_id, item_data, "trace_ingestion")
            _stats["updated"] += 1
            logger.info(f"Updated trace: {trace_id}")
            return "updated"

        # The same trace sent again (a retried webhook, a re-run rule) is not
        # an error. add_item raises on an existing id, which answered 500.
        if ism.has_item(trace_id):
            return "already_present"

        # Add as item to the annotation queue
        ism.add_item(trace_id, item_data)
        with open(trace_path, "w", encoding="utf-8") as f:
            json.dump(trace, f, indent=2)
        record_runtime_item(potato_config, trace_id, item_data, "trace_ingestion")

        _stats["processed"] += 1

        # Notify connected annotators
        ingestion_config = current_app.config.get("trace_ingestion", {})
        if ingestion_config.get("notify_annotators", True):
            _sse_notifier.notify_new_trace(
                trace_id=trace_id,
                task_description=trace.get("task_description", ""),
                source=trace.get("metadata", {}).get("source", "webhook"),
            )

        logger.info(f"Injected trace: {trace_id}")
        return "added"

    except Exception as e:
        logger.error(f"Failed to inject trace: {e}")
        _stats["errors"] += 1
        return False


def _otel_spans_path(trace_id: str) -> str:
    """The span store for a trace, named by a hash of its exact id.

    Not by the id itself: on a case-insensitive file system "item1" and "Item1"
    name one file, and a cleaned unsafe id can equal another, safe one. Either
    would let a trace see, and then update, another item.
    """
    spans_dir = os.path.join(_traces_dir(), "otel_spans")
    os.makedirs(spans_dir, exist_ok=True)
    digest = hashlib.sha256(str(trace_id).encode("utf-8")).hexdigest()
    return os.path.join(spans_dir, f"{digest}.json")


def _load_otel_store(trace_id: str):
    """``(spans, log_events, ours)`` kept for a trace so far.

    ``ours`` says whether an earlier batch of this trace became an item through
    this route. The store under ``ingested_traces/otel_spans/`` can also hold
    log events that came before any of their spans, with no item yet; only a
    store marked ``ingested`` (or written before that mark existed, when a
    store was saved only after the item was) makes the trace ours.
    """
    path = _otel_spans_path(trace_id)
    if not os.path.isfile(path):
        return [], [], False
    try:
        with open(path, encoding="utf-8") as f:
            store = json.load(f)
    except (OSError, ValueError, TypeError):
        logger.warning("Unreadable span store for trace %s; starting over", trace_id)
        return [], [], False
    # The store names the trace it belongs to; only that exact id is ours.
    if not isinstance(store, dict) or store.get("trace_id") != str(trace_id):
        return [], [], False
    return (list(store.get("spans") or []), list(store.get("log_events") or []),
            bool(store.get("ingested", True)))


def _merge_otel_spans(trace_id: str, spans: list):
    """``(spans, ours)``: this trace's spans so far plus ``spans``. A span sent
    again replaces its copy."""
    old, _events, ours = _load_otel_store(trace_id)
    return _merged_spans(old, spans), ours


def _merged_spans(old: list, new: list) -> list:
    from potato.trace_converter.converters.otel_converter import OTELConverter
    merged = {}
    for i, span in enumerate(old):
        merged[OTELConverter.span_key(span) or f"_old{i}"] = span
    for i, span in enumerate(new):
        merged[OTELConverter.span_key(span) or f"_new{len(merged)}_{i}"] = span
    return list(merged.values())


def _event_key(event: dict) -> str:
    """The same log record sent twice (an exporter retry) is kept once."""
    return hashlib.sha256(json.dumps(event, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _merged_events(old: list, new: list) -> list:
    seen, out = set(), []
    for event in list(old) + list(new):
        key = _event_key(event)
        if key not in seen:
            seen.add(key)
            out.append(event)
    return out


def _with_log_events(spans: list, events: list) -> list:
    """Spans with each log event added to its span's events, in time order,
    so the converter reads a message sent as a log as it reads a span event."""
    from potato.trace_converter.converters.otel_converter import OTELConverter
    by_span: dict = {}
    for event in sorted(events, key=lambda e: _nanos(e.get("time_nano"))):
        by_span.setdefault(str(event.get("span_id") or ""), []).append(
            {"name": event.get("name", ""), "attributes": event.get("attributes") or {},
             "body": event.get("body")})
    out = []
    for span in spans:
        extra = by_span.get(OTELConverter.span_key(span))
        if extra:
            span = dict(span)
            span["events"] = list(span.get("events") or []) + extra
        out.append(span)
    return out


def _save_otel_store(trace_id: str, spans: list, events: list, ingested: bool) -> None:
    with open(_otel_spans_path(trace_id), "w", encoding="utf-8") as f:
        json.dump({"trace_id": str(trace_id), "spans": spans, "log_events": events,
                   "ingested": ingested}, f)


def _save_otel_spans(trace_id: str, spans: list) -> None:
    _old, events, _ours = _load_otel_store(trace_id)
    _save_otel_store(trace_id, spans, events, True)


def _root_span_id(spans: list) -> str:
    """The span with no parent in the trace (the first, if several)."""
    from potato.trace_converter.converters.otel_converter import OTELConverter
    ids = {OTELConverter.span_key(s) for s in spans}
    for span in sorted(spans, key=lambda s: int(s.get("start_time_nano") or 0)):
        parent = span.get("parent_span_id", span.get("parentSpanId", ""))
        if not parent or parent not in ids:
            return OTELConverter.span_key(span)
    return ""


def _ingest_otel(converter, trace_id: str, spans: list = (), events: list = ()):
    """Merge a batch of spans and log events into a trace and add or update its
    item. ``(trace, outcome)``; ``(None, "pending")`` when the trace has no
    spans yet (its log events wait in the store for them)."""
    spans = _mask_spans(list(spans))
    events = _mask_events(list(events))
    old_spans, old_events, ours = _load_otel_store(trace_id)
    merged = _merged_spans(old_spans, spans)
    all_events = _merged_events(old_events, events)
    if not merged:
        _save_otel_store(trace_id, [], all_events, ours)
        return None, "pending"
    ct = converter.convert_trace(trace_id, _with_log_events(merged, all_events))
    trace = ct.to_dict()
    # Where the trace came from, so its verdicts can go back to it
    # (trace_ingestion.writeback.otel) and it counts as an ingested trace.
    meta = trace.get("metadata") if isinstance(trace.get("metadata"), dict) else {}
    trace["metadata"] = {**meta, "source": "otel", "original_id": str(trace_id),
                         "span_id": _root_span_id(merged)}
    # An agent run by an experiment sends its trace context; its spans then
    # say which run they are.
    run = _experiment_run(trace_id)
    if run:
        trace["metadata"]["experiment_run"] = run
    outcome = _inject_trace(trace, update_existing=ours)
    if outcome == "already_present":
        # The id is an item this route did not make (a data-file item, or a
        # trace from another source): leave it alone, ingest nothing, and
        # write no span store, which would mark the item as ours next time.
        outcome = False
    if outcome:
        _save_otel_store(trace_id, merged, all_events, True)
    return ct, outcome


def _experiment_run(trace_id: str):
    try:
        from potato.eval_datasets.manager import get_datasets_manager
        from potato.experiments.agents import run_for_trace
        mgr = get_datasets_manager()
        return run_for_trace(str(trace_id), mgr.experiments if mgr is not None else None)
    except Exception:  # noqa: BLE001 - a link is a convenience, never a reason to drop spans
        logger.debug("experiment run lookup failed for %s", trace_id, exc_info=True)
        return None


def _mask_events(events: list) -> list:
    """Log events with their attributes and body masked; ids and times kept."""
    if _pii_settings() is None:
        return events
    out = []
    for event in events:
        if isinstance(event, dict):
            event = dict(event)
            for key in ("attributes", "body"):
                if key in event:
                    event[key], _ = _mask(event[key])
        out.append(event)
    return out


@trace_ingestion_bp.route("/api/traces/webhook", methods=["POST"])
def webhook_endpoint():
    """
    Generic webhook endpoint for receiving agent traces.

    Authentication: Bearer token or X-API-Key header.
    """
    receiver = _get_webhook_receiver()

    # Validate authentication
    if not receiver.validate_auth(dict(request.headers)):
        return jsonify({"error": "Unauthorized"}), 401

    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "Invalid JSON payload"}), 400

    _stats["received"] += 1
    _stats["last_received"] = time.time()

    format_hint = request.args.get("format", "auto")
    trace = receiver.process_webhook(payload, format_hint)

    if trace is None:
        _stats["errors"] += 1
        return jsonify({"error": "Failed to process payload"}), 422

    success = _inject_trace(trace)
    if not success:
        return jsonify({"error": "Failed to inject trace"}), 500

    return jsonify({
        "status": "already_present" if success == "already_present" else "accepted",
        "trace_id": trace.get("id"),
        "steps": len(trace.get("steps", [])),
    })


@trace_ingestion_bp.route("/api/traces/langsmith", methods=["POST"])
def langsmith_webhook():
    """LangSmith-specific webhook endpoint."""
    receiver = _get_webhook_receiver()

    if not receiver.validate_auth(dict(request.headers)):
        return jsonify({"error": "Unauthorized"}), 401

    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "Invalid JSON payload"}), 400

    _stats["received"] += 1
    _stats["last_received"] = time.time()

    # Nothing to make an item from; it used to become an empty item with a
    # fresh random id on every post.
    if isinstance(payload, dict) and "runs" in payload and not (
            isinstance(payload["runs"], list)
            and any(isinstance(r, dict) for r in payload["runs"])):
        return jsonify({"error": "The payload's runs list is empty"}), 422

    # One item per trace: a rule webhook batches a polling window's runs.
    results = []
    for part in receiver.split_langsmith_batch(payload):
        trace = receiver.process_webhook(part, format_hint="langsmith")
        if trace is None:
            _stats["errors"] += 1
            results.append({"status": "failed", "error": "could not be processed"})
            continue
        outcome = _inject_trace(trace)
        results.append({
            "status": ("already_present" if outcome == "already_present"
                       else "accepted" if outcome else "failed"),
            "trace_id": trace.get("id"),
            "steps": len(trace.get("steps", [])),
        })

    if all(r["status"] == "failed" for r in results):
        status = 422 if all("trace_id" not in r for r in results) else 500
        return jsonify({"error": "Failed to process LangSmith payload",
                        "traces": results}), status
    # A single trace keeps the response it always had; a batch lists each.
    if len(results) == 1:
        return jsonify(dict(results[0]))
    counts = {k: sum(1 for r in results if r["status"] == k)
              for k in ("accepted", "already_present", "failed")}
    # The top-level status says what happened to the batch as a whole.
    status = ("accepted" if counts["accepted"] == len(results)
              else "already_present" if counts["already_present"] == len(results)
              else "partial")
    return jsonify({"status": status, "counts": counts, "traces": results,
                    "trace_id": next((r.get("trace_id") for r in results
                                      if r.get("trace_id")), None)})


#: Ceiling on a decompressed OTLP body when the app sets no MAX_CONTENT_LENGTH.
_OTLP_MAX_BYTES = 64 * 1024 * 1024


class _OtlpBodyError(Exception):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def _otlp_body_bytes() -> bytes:
    """The request body, gunzipped when sent with ``Content-Encoding: gzip``.

    The decompressed size is capped at the app's MAX_CONTENT_LENGTH, so a small
    compressed body cannot expand into an unbounded one.
    """
    raw = request.get_data(cache=False)
    if (request.headers.get("Content-Encoding") or "").strip().lower() != "gzip":
        return raw
    import zlib
    limit = int(current_app.config.get("MAX_CONTENT_LENGTH") or _OTLP_MAX_BYTES)
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        body = inflater.decompress(raw, limit + 1)
    except zlib.error:
        raise _OtlpBodyError("Body is not valid gzip", 400)
    if len(body) > limit or inflater.unconsumed_tail:
        raise _OtlpBodyError("Decompressed body is too large", 413)
    # A cut-off stream inflates to a prefix, and a protobuf prefix can parse
    # at a field boundary with spans missing; a second member would be ignored.
    if not inflater.eof or inflater.unused_data:
        raise _OtlpBodyError("Body is not one complete gzip stream", 400)
    return body


def _hex_ids(node):
    """Protobuf ``bytes`` ids come out of MessageToDict as base64; OTLP JSON uses hex."""
    import base64
    if isinstance(node, list):
        for item in node:
            _hex_ids(item)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key in ("traceId", "spanId", "parentSpanId") and isinstance(value, str):
                try:
                    node[key] = base64.b64decode(value).hex()
                except (ValueError, TypeError):
                    pass
            else:
                _hex_ids(value)


def _otlp_payload():
    """``(payload, is_protobuf)`` for an OTLP/HTTP traces request.

    Accepts the JSON and the protobuf encodings, either gzipped. Protobuf
    needs the ``opentelemetry-proto`` package (``pip install potato-annotation[otel]``).
    """
    body = _otlp_body_bytes()
    if (request.mimetype or "").lower() == "application/x-protobuf":
        try:
            from google.protobuf.json_format import MessageToDict
            from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
                ExportTraceServiceRequest,
            )
        except ImportError:
            raise _OtlpBodyError(
                "OTLP/protobuf needs the opentelemetry-proto package "
                "(pip install 'potato-annotation[otel]'); or export OTLP/JSON instead", 415)
        message = ExportTraceServiceRequest()
        try:
            message.ParseFromString(body)
        except Exception:
            raise _OtlpBodyError("Body is not an OTLP ExportTraceServiceRequest", 400)
        payload = MessageToDict(message)
        _hex_ids(payload)
        return payload, True
    try:
        return json.loads(body), False
    except (ValueError, UnicodeDecodeError):
        raise _OtlpBodyError("Invalid JSON payload", 400)


def _otlp_logs_payload():
    """``(payload, is_protobuf)`` for an OTLP/HTTP logs request."""
    body = _otlp_body_bytes()
    if (request.mimetype or "").lower() == "application/x-protobuf":
        try:
            from google.protobuf.json_format import MessageToDict
            from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
                ExportLogsServiceRequest,
            )
        except ImportError:
            raise _OtlpBodyError(
                "OTLP/protobuf needs the opentelemetry-proto package "
                "(pip install 'potato-annotation[otel]'); or export OTLP/JSON instead", 415)
        message = ExportLogsServiceRequest()
        try:
            message.ParseFromString(body)
        except Exception:
            raise _OtlpBodyError("Body is not an OTLP ExportLogsServiceRequest", 400)
        payload = MessageToDict(message)
        _hex_ids(payload)
        return payload, True
    try:
        return json.loads(body), False
    except (ValueError, UnicodeDecodeError):
        raise _OtlpBodyError("Invalid JSON payload", 400)


#: Log events that carry a GenAI conversation; any other log record is ignored.
_GENAI_LOG_EVENTS = ("gen_ai.system.message", "gen_ai.user.message", "gen_ai.assistant.message",
                     "gen_ai.tool.message", "gen_ai.choice",
                     "gen_ai.client.inference.operation.details")


def _genai_log_events(payload) -> tuple:
    """``({trace id: [event]}, skipped)`` from an OTLP logs export.

    The event name is the record's ``eventName`` (OTLP 1.5+) or its
    ``event.name`` attribute (earlier SDKs). A GenAI record without a trace
    and span id cannot be placed in a conversation, and is counted as skipped.
    """
    from potato.trace_converter.converters.otel_converter import OTELConverter, _any_value
    flatten = OTELConverter()._flatten_otlp_attributes
    by_trace: dict = {}
    skipped = 0
    for rl in (payload or {}).get("resourceLogs") or []:
        for sl in (rl or {}).get("scopeLogs") or []:
            for record in (sl or {}).get("logRecords") or []:
                if not isinstance(record, dict):
                    continue
                attrs = flatten(record.get("attributes") or [])
                name = record.get("eventName") or attrs.pop("event.name", "")
                if name not in _GENAI_LOG_EVENTS:
                    continue
                trace_id, span_id = record.get("traceId") or "", record.get("spanId") or ""
                if not trace_id or not span_id:
                    skipped += 1
                    continue
                by_trace.setdefault(trace_id, []).append({
                    "name": name, "span_id": span_id, "attributes": attrs,
                    "body": _any_value(record.get("body")) if record.get("body") else None,
                    "time_nano": _nanos(record.get("timeUnixNano") or record.get("observedTimeUnixNano")),
                })
    return by_trace, skipped


def _nanos(value) -> int:
    """A log record's time as integer nanoseconds; 0 when it is not a number.

    OTLP/JSON sends it as a string, but some exporters send a JSON number
    ("1.7e+18"), and a value that cannot be read must not stop the trace."""
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0
        return int(number) if number == number and abs(number) < 1e20 else 0


@trace_ingestion_bp.route("/api/traces/otel/v1/logs", methods=["POST"])
def otel_logs_endpoint():
    """The OTLP logs signal: GenAI events exported as log records.

    Some instrumentations put message content only in log events
    (``gen_ai.user.message``, ``gen_ai.choice``, or
    ``gen_ai.client.inference.operation.details``), sent apart from the spans.
    Each event joins its span in the trace's store, so the conversation is
    rebuilt whichever signal arrives first; events whose spans have not
    arrived wait for them.
    """
    receiver = _get_webhook_receiver()
    if not receiver.validate_auth(dict(request.headers)):
        return jsonify({"error": "Unauthorized"}), 401
    try:
        payload, is_protobuf = _otlp_logs_payload()
    except _OtlpBodyError as e:
        return jsonify({"error": str(e)}), e.status
    if not payload:
        if is_protobuf:
            return Response(b"", status=200, mimetype="application/x-protobuf")
        return jsonify({"error": "Invalid JSON payload"}), 400
    _stats["received"] += 1
    _stats["last_received"] = time.time()
    by_trace, skipped = _genai_log_events(payload)

    from potato.trace_converter.converters.otel_converter import OTELConverter
    converter = OTELConverter()
    updated, pending, held = [], [], []
    for trace_id, events in by_trace.items():
        with _otel_merge_lock:
            try:
                ct, outcome = _ingest_otel(converter, trace_id, events=events)
            except Exception:
                logger.warning("OTLP logs merge failed for trace %s", trace_id, exc_info=True)
                _stats["errors"] += 1
                continue
        if outcome == "pending":
            pending.append(trace_id)
        elif outcome == "held":
            held.append(ct.id)
        elif outcome:
            updated.append(ct.id)
    if is_protobuf:
        return Response(b"", status=200, mimetype="application/x-protobuf")
    body = {"status": "accepted", "trace_ids": updated, "waiting_for_spans": pending}
    if held:
        body["held"] = held
    if skipped:
        body["skipped"] = skipped
    return jsonify(body)


@trace_ingestion_bp.route("/api/traces/otel", methods=["POST"])
@trace_ingestion_bp.route("/api/traces/otel/v1/traces", methods=["POST"])
def otel_endpoint():
    """OpenTelemetry / OpenInference ingest endpoint.

    Accepts an OTLP span export (``{"resourceSpans": [...]}``), as JSON or
    protobuf and optionally gzipped, from any OTel-instrumented agent
    framework (LangGraph, CrewAI, OpenAI Agents SDK, Pydantic AI, …) and
    converts the GenAI/OpenInference spans into Potato traces.

    ``/api/traces/otel/v1/traces`` is the path an OTel SDK posts to when
    ``OTEL_EXPORTER_OTLP_ENDPOINT`` is set to ``<server>/api/traces/otel``.
    """
    receiver = _get_webhook_receiver()
    if not receiver.validate_auth(dict(request.headers)):
        return jsonify({"error": "Unauthorized"}), 401

    try:
        payload, is_protobuf = _otlp_payload()
    except _OtlpBodyError as e:
        return jsonify({"error": str(e)}), e.status
    if not payload:
        if is_protobuf:  # an empty export is valid protobuf
            return Response(b"", status=200, mimetype="application/x-protobuf")
        return jsonify({"error": "Invalid JSON payload"}), 400

    _stats["received"] += 1
    _stats["last_received"] = time.time()

    from potato.trace_converter.converters.otel_converter import OTELConverter
    converter = OTELConverter()
    try:
        groups = converter.spans_by_trace(payload)
    except Exception:
        logger.warning("OTLP convert failed", exc_info=True)
        _stats["errors"] += 1
        return jsonify({"error": "Failed to convert the OTLP payload; see the server log"}), 422

    traces = []
    held = []
    ingested = 0
    for trace_id, spans in groups.items():
        # One trace can arrive over several exports: merge, convert the whole
        # trace again, and update the item the first batch created.
        # Only an item an earlier batch of this route made is updated; any
        # other id already in use fails as a duplicate, as it always did.
        with _otel_merge_lock:
            try:
                # The new spans are masked before they meet the stored, masked
                # ones, so the repeated history in each chat span lines up.
                ct, outcome = _ingest_otel(converter, trace_id, spans=spans)
            except Exception:
                logger.warning("OTLP convert failed for trace %s", trace_id, exc_info=True)
                _stats["errors"] += 1
                continue
            traces.append(ct)
            if outcome == "held":
                held.append(ct.id)
            elif outcome:
                ingested += 1
    if groups and not traces:
        return jsonify({"error": "Failed to convert the OTLP payload; see the server log"}), 422
    if is_protobuf:
        # An OTLP exporter expects an ExportTraceServiceResponse; the empty
        # message (zero bytes) means full success.
        return Response(b"", status=200, mimetype="application/x-protobuf")
    if not traces:
        return jsonify({"status": "accepted", "ingested": 0,
                        "note": "no GenAI/OpenInference spans found"}), 200
    body = {"status": "accepted", "ingested": ingested, "trace_ids": [ct.id for ct in traces]}
    if held:
        # Annotated traces whose new batch would change turns already shown.
        body["held"] = held
    return jsonify(body)


def _admin_required(f):
    from potato.server_utils.rbac import Permission, require_permission
    return require_permission(Permission.VIEW_ADMIN_DASHBOARD)(f)


@trace_ingestion_bp.route("/api/traces/pull", methods=["POST"])
@_admin_required
def pull_traces():
    """Fetch a time window of traces from Phoenix or Logfire and add them as
    items. Body: ``source`` (phoenix or logfire), ``project`` (Phoenix),
    ``start_time`` and ``end_time`` (ISO 8601). Where to fetch from and the
    credentials come only from ``trace_ingestion.pull`` in the config."""
    from potato.server_utils.config_module import config as potato_config
    from potato.trace_ingestion.pull import PullProblem, pull
    if not (current_app.config.get("trace_ingestion") or {}).get("enabled"):
        return jsonify({"error": "trace_ingestion is not enabled"}), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "the request body must be an object"}), 400
    for key in ("project", "start_time", "end_time"):
        if body.get(key) is not None and not isinstance(body[key], str):
            return jsonify({"error": f"{key} must be a string"}), 400
    # Checked here rather than forwarded: a malformed time came back from
    # the service as a bare "HTTP 4xx".
    times = {}
    for key in ("start_time", "end_time"):
        value = (body.get(key) or "").strip()
        if not value:
            times[key] = None
            body[key] = None        # blank is absent, not a time to send
            continue
        try:
            times[key] = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return jsonify({"error": f"{key} must be an ISO 8601 time, e.g. "
                                     f"2026-12-01T00:00:00Z"}), 400
        body[key] = value
    if times["start_time"] and times["end_time"]:
        try:
            if times["start_time"] >= times["end_time"]:
                return jsonify({"error": "start_time must be before end_time"}), 400
        except TypeError:
            return jsonify({"error": "give start_time and end_time both with a time "
                                     "zone or both without"}), 400
    try:
        fetched = pull(potato_config, str(body.get("source") or ""), project=body.get("project") or "",
                       start_time=body.get("start_time") or None,
                       end_time=body.get("end_time") or None)
    except PullProblem as exc:
        return jsonify({"error": str(exc)}), exc.status
    from potato.item_state_management import get_item_state_manager
    ism = get_item_state_manager()
    added, already, failed = [], [], []
    for trace in fetched["traces"]:
        if ism.has_item(trace["id"]):
            already.append(trace["id"])  # pulled before: kept with its annotations
            continue
        (added if _inject_trace(trace) else failed).append(trace["id"])
    if fetched["cut_short"]:
        logger.warning(
            "Pull from %s stopped at its limit (%d spans): the window %s to %s has more "
            "than one pull returns. Pull narrower windows to get all of it.",
            body.get("source"), fetched["spans"], body.get("start_time"), body.get("end_time"))
    return jsonify({"added": added, "already_present": already, "failed": failed,
                    "partial": fetched["partial"], "spans": fetched["spans"],
                    "cut_short": fetched["cut_short"]})


@trace_ingestion_bp.route("/api/traces/stream")
@_login_required
def trace_stream():
    """SSE stream for real-time trace ingestion notifications."""
    client_queue = _sse_notifier.add_client()

    return Response(
        _sse_notifier.generate_sse_stream(client_queue),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@trace_ingestion_bp.route("/api/traces/status")
@_login_required
def ingestion_status():
    """Get trace ingestion status and statistics."""
    return jsonify({
        "enabled": True,
        "stats": _stats,
        "sse_clients": _sse_notifier.client_count,
    })
