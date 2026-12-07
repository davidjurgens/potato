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
    keeps its name; any other id, or one too long for a file name (macOS
    allows 255 bytes), is cleaned, cut to 100 characters and suffixed with a
    hash of the original, so two ids that clean to the same text get
    different files.
    """
    raw = str(trace_id)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", raw).lstrip(".")
    if not safe or safe != raw or len(safe) > 100:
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

    Returns a truthy value on success ("added", "updated", or "held" when an
    annotated item kept its version) and False on failure.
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


def _merge_otel_spans(trace_id: str, spans: list):
    """``(spans, ours)``: this trace's spans so far plus ``spans``.

    A span sent again replaces its copy. ``ours`` says whether an earlier batch
    of this trace came through this route: the span store under
    ``ingested_traces/otel_spans/`` is written only after the item is added or
    updated, so it exists only for items this route made. It also lets a batch
    that arrives after a restart merge.
    """
    from potato.trace_converter.converters.otel_converter import OTELConverter
    path = _otel_spans_path(trace_id)
    merged = {}
    ours = False
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                store = json.load(f)
            # The store names the trace it belongs to; only that exact id is ours.
            if isinstance(store, dict) and store.get("trace_id") == str(trace_id):
                ours = True
                for i, span in enumerate(store.get("spans") or []):
                    merged[OTELConverter.span_key(span) or f"_old{i}"] = span
        except (OSError, ValueError, TypeError):
            logger.warning("Unreadable span store for trace %s; starting over", trace_id)
    for i, span in enumerate(spans):
        merged[OTELConverter.span_key(span) or f"_new{len(merged)}_{i}"] = span
    return list(merged.values()), ours


def _save_otel_spans(trace_id: str, spans: list) -> None:
    with open(_otel_spans_path(trace_id), "w", encoding="utf-8") as f:
        json.dump({"trace_id": str(trace_id), "spans": spans}, f)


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
        "status": "accepted",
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

    trace = receiver.process_webhook(payload, format_hint="langsmith")
    if trace is None:
        _stats["errors"] += 1
        return jsonify({"error": "Failed to process LangSmith payload"}), 422

    success = _inject_trace(trace)
    if not success:
        return jsonify({"error": "Failed to inject trace"}), 500

    return jsonify({
        "status": "accepted",
        "trace_id": trace.get("id"),
        "steps": len(trace.get("steps", [])),
    })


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
                # Mask the new spans before they meet the stored, masked ones,
                # so the repeated history in each chat span still lines up.
                spans = _mask_spans(spans)
                merged, ours = _merge_otel_spans(trace_id, spans)
                ct = converter.convert_trace(trace_id, merged)
            except Exception:
                logger.warning("OTLP convert failed for trace %s", trace_id, exc_info=True)
                _stats["errors"] += 1
                continue
            traces.append(ct)
            outcome = _inject_trace(ct.to_dict(), update_existing=ours)
            if outcome:
                _save_otel_spans(trace_id, merged)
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
