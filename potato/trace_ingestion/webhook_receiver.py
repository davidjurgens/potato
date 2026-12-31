"""
Webhook Receiver for Trace Ingestion

Accepts agent traces via HTTP webhooks from external platforms.
Supports generic JSON format and LangSmith-specific format.
Validates webhook authentication via API key.
"""

import hashlib
import hmac
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class WebhookReceiver:
    """Receives and normalizes agent traces from webhook POST requests."""

    def __init__(
        self,
        api_key: str = "",
        allowed_formats: Optional[List[str]] = None,
        allow_unauthenticated: bool = False,
    ):
        self.api_key = api_key
        self.allowed_formats = allowed_formats or ["auto", "generic", "langsmith"]
        self.allow_unauthenticated = allow_unauthenticated

    def validate_auth(self, request_headers: Dict[str, str]) -> bool:
        """Validate webhook authentication.

        With no `trace_ingestion.api_key` configured this used to return True,
        so turning trace ingestion on without also setting a key left an open
        endpoint that writes into the annotation task. It now fails closed;
        an admin who genuinely wants an open receiver (a trusted private
        network, say) sets `trace_ingestion.allow_unauthenticated: true`.
        """
        if not self.api_key:
            return self.allow_unauthenticated

        # Case-insensitively, because HTTP header names are. The route hands
        # this `dict(request.headers)`, and Werkzeug title-cases the names on
        # the way out: "X-API-Key" arrives as "X-Api-Key" and a plain dict
        # lookup missed it. "Authorization" title-cases to itself, which is
        # why Bearer worked and the documented X-API-Key returned 401.
        headers = {str(k).lower(): v for k, v in (request_headers or {}).items()}

        auth = headers.get("authorization", "") or ""
        if auth.startswith("Bearer "):
            return hmac.compare_digest(auth[7:], self.api_key)

        api_key = headers.get("x-api-key", "") or ""
        if api_key:
            return hmac.compare_digest(api_key, self.api_key)

        return False

    def process_webhook(
        self, payload: Dict[str, Any], format_hint: str = "auto"
    ) -> Optional[Dict[str, Any]]:
        """
        Process a webhook payload and normalize to Potato trace format.

        Args:
            payload: Raw webhook JSON payload
            format_hint: "auto", "generic", or "langsmith"

        Returns:
            Normalized trace dict or None on failure
        """
        if format_hint == "auto":
            format_hint = self._detect_format(payload)

        try:
            if format_hint == "langsmith":
                return self._normalize_langsmith(payload)
            else:
                return self._normalize_generic(payload)
        except Exception as e:
            logger.error(f"Failed to process webhook: {e}")
            return None

    @staticmethod
    def split_langsmith_batch(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        """One payload per trace in a LangSmith POST.

        A LangSmith rule's webhook sends every run matched in its polling
        window in one ``runs`` list, which can hold several traces. They were
        all read as one: the first run became the root and every other run,
        from every other trace, one of its steps. Runs are grouped by
        ``trace_id``; a payload whose runs carry none is left whole.
        """
        runs = payload.get("runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list) or not runs \
                or not any(isinstance(r, dict) and r.get("trace_id") for r in runs):
            return [payload]
        by_id = {r.get("id"): r for r in runs if isinstance(r, dict) and r.get("id")}

        def group_of(run: Dict[str, Any]) -> str:
            # A run without trace_id belongs with its parent; follow the
            # parents to one that has it, or to the top of the chain.
            seen = set()
            cur = run
            while isinstance(cur, dict):
                if cur.get("trace_id"):
                    return str(cur["trace_id"])
                parent = cur.get("parent_run_id")
                if not parent or parent in seen or parent not in by_id:
                    return str(parent or cur.get("id") or "")
                seen.add(parent)
                cur = by_id[parent]
            return ""

        groups: Dict[str, List[Dict[str, Any]]] = {}
        for run in runs:
            if not isinstance(run, dict):
                continue
            groups.setdefault(group_of(run), []).append(run)
        rest = {k: v for k, v in payload.items() if k != "runs"}
        return [dict(rest, runs=group) for group in groups.values()]

    def _detect_format(self, payload: Dict[str, Any]) -> str:
        """Auto-detect the payload format."""
        # LangSmith uses "runs" key and has run_type field
        if "runs" in payload or "run_type" in payload:
            return "langsmith"
        return "generic"

    def _normalize_generic(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize a generic webhook payload."""
        trace_id = payload.get("id", str(uuid.uuid4())[:8])
        steps = payload.get("steps", [])

        # Normalize each step
        normalized_steps = []
        for i, step in enumerate(steps):
            normalized_steps.append({
                "step_index": step.get("step_index", i),
                "action_type": step.get("action_type", step.get("type", "unknown")),
                "thought": step.get("thought", ""),
                "observation": step.get("observation", step.get("output", "")),
                "screenshot_url": step.get("screenshot_url", ""),
                "timestamp": step.get("timestamp", i),
                "coordinates": step.get("coordinates"),
                "element": step.get("element"),
                "viewport": step.get("viewport"),
            })

        normalized = {
            "id": f"webhook_{trace_id}",
            "task_description": payload.get(
                "task_description",
                payload.get("task", payload.get("description", "")),
            ),
            "site": payload.get("site", payload.get("url", "")),
            "steps": normalized_steps,
            "metadata": {
                "source": "webhook",
                "format": "generic",
                "received_at": time.time(),
                "original_id": trace_id,
            },
        }
        # Carry through everything else the sender supplied.
        #
        # This used to be an allowlist of four quality signals, so an ingested
        # trace reached the annotator as an envelope of five keys and every
        # field the task's own `instance_display` reads -- repo, judge_score,
        # reasoning, patch, eval_steps -- was silently dropped between the POST
        # and the page. The server diagnosed it precisely in the log ("ALL 4
        # non-lazy field(s) ... are absent from the instance data") while the
        # annotator was shown a blank item and asked to judge it.
        #
        # An allowlist cannot work here: `instance_display` names arbitrary
        # keys, and the receiver has no way to know which. The envelope's own
        # keys still win, so normalization is unchanged for anything that
        # collides.
        for key, value in payload.items():
            normalized.setdefault(key, value)
        return normalized

    def _normalize_langsmith(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Normalize a LangSmith webhook payload."""
        runs = payload.get("runs", [payload] if "run_type" in payload else [])
        if not runs:
            return self._normalize_generic(payload)

        # The root is the run with no parent in this trace; LangSmith does
        # not promise to list it first. The other runs keep their order.
        ids = {r.get("id") for r in runs if isinstance(r, dict)}
        roots = [r for r in runs if isinstance(r, dict)
                 and (not r.get("parent_run_id") or r.get("parent_run_id") not in ids)]
        root_run = roots[0] if roots else runs[0]
        runs = [root_run] + [r for r in runs if r is not root_run]
        trace_id = root_run.get("id", str(uuid.uuid4())[:8])

        # Convert LangSmith runs to steps
        from potato.trace_converter.retrieval import (
            items_from_langchain, retrieval_set, summary,
        )
        steps = []
        retrieval = []
        for i, run in enumerate(runs):
            run_type = run.get("run_type", "chain")
            raw_inputs = run.get("inputs")
            raw_outputs = run.get("outputs")
            # A runnable called with a string has string inputs; only a dict
            # has keys to look up.
            inputs = raw_inputs if isinstance(raw_inputs, dict) else {}
            outputs = raw_outputs if isinstance(raw_outputs, dict) else {}
            observation = _run_text(raw_outputs, ("output", "text", "generations",
                                                  "messages", "answer", "result"))
            step_retrieval = None
            if run_type == "retriever":
                # A retriever run's result is its documents; the output string
                # it used to be reduced to is empty.
                items = items_from_langchain(outputs.get("documents"))
                step_retrieval = retrieval_set(
                    items or [], query=str(inputs.get("query", inputs.get("input", "")) or ""),
                    run_id=run.get("id") or "",
                    status="available" if items is not None else "unavailable")
                step_retrieval["index"] = len(retrieval)
                retrieval.append(step_retrieval)
                observation = summary(step_retrieval)

            step = {
                "step_index": i,
                "action_type": self._langsmith_type_to_action(run_type),
                "thought": _run_text(raw_inputs, ("input", "prompt", "prompts",
                                                  "messages", "question", "query")),
                "observation": observation,
                "screenshot_url": "",
                "timestamp": i,
                "metadata": {
                    "run_id": run.get("id"),
                    "run_type": run_type,
                    "latency": run.get("latency"),
                    "status": run.get("status"),
                },
            }
            if step_retrieval is not None:
                step["retrieval_index"] = step_retrieval["index"]
            steps.append(step)

        # What trace analytics and resource_budget read, under the names the
        # OpenTelemetry converter uses. The outcome is the root run's: an agent
        # can recover from a step that failed.
        measures: Dict[str, Any] = {}
        usage = _runs_usage(runs)
        latency = _number(root_run.get("latency"))
        if latency is not None:
            usage["duration_ms"] = round(latency * 1000, 1)     # sent in seconds
        if usage:
            measures["usage"] = usage
        model = next((m for m in (_run_value(r, "model", "gen_ai.request.model")
                                  for r in runs) if m), None)
        if model:
            measures["model"] = str(model)
        if root_run.get("status"):
            measures["status"] = root_run["status"]

        return {
            "id": f"langsmith_{trace_id}",
            "task_description": root_run.get("name", ""),
            "site": "",
            "steps": steps,
            **({"retrieval": retrieval} if retrieval else {}),
            **measures,
            "metadata": {
                "source": "langsmith",
                "format": "langsmith",
                "received_at": time.time(),
                "original_id": trace_id,
                "project_name": root_run.get("project_name", ""),
            },
        }

    @staticmethod
    def _langsmith_type_to_action(run_type: str) -> str:
        """Map LangSmith run types to action types."""
        mapping = {
            "tool": "click",
            "llm": "type",
            "chain": "navigate",
            "retriever": "scroll",
        }
        return mapping.get(run_type, "wait")


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _run_value(run: Any, *names: str) -> Any:
    """The first of these a run holds, itself or in ``extra``, where the
    tracing SDK puts what ``add_metadata`` was given."""
    if not isinstance(run, dict):
        return None
    extra = run.get("extra") if isinstance(run.get("extra"), dict) else {}
    for name in names:
        for place in (run, extra):
            if place.get(name) not in (None, ""):
                return place[name]
    return None


def _runs_usage(runs: List[Any]) -> Dict[str, Any]:
    """Tokens over a trace's runs, as ``usage``.

    A parent run often repeats the total of the runs inside it, so a run's
    tokens count only when no run nested in it reports any.
    """
    parent_of = {r.get("id"): r.get("parent_run_id") for r in runs if isinstance(r, dict)}
    usage_of: Dict[Any, tuple] = {}
    for run in runs:
        tin = _number(_run_value(run, "prompt_tokens", "input_tokens",
                                 "gen_ai.usage.input_tokens"))
        tout = _number(_run_value(run, "completion_tokens", "output_tokens",
                                  "gen_ai.usage.output_tokens"))
        if tin is not None or tout is not None:
            usage_of[run.get("id")] = (int(tin or 0), int(tout or 0), 0)
            continue
        total = _number(_run_value(run, "total_tokens", "gen_ai.usage.total_tokens"))
        if total is not None:
            usage_of[run.get("id")] = (None, None, int(total))

    repeated = set()
    for run_id in usage_of:
        seen = {run_id}
        parent = parent_of.get(run_id)
        while parent is not None and parent not in seen:
            repeated.add(parent)
            seen.add(parent)
            parent = parent_of.get(parent)
    counted = [u for run_id, u in usage_of.items() if run_id not in repeated]
    total = sum((tin or 0) + (tout or 0) + only for tin, tout, only in counted)
    if not total:
        return {}
    usage: Dict[str, Any] = {"total_tokens": total, "llm_calls": len(counted)}
    if all(tin is not None for tin, _, _ in counted):
        usage["input_tokens"] = sum(tin for tin, _, _ in counted)
        usage["output_tokens"] = sum(tout for _, tout, _ in counted)
    return usage


def _content_text(content: Any) -> str:
    """A message's content as text: a string, or content parts joined.
    A part that is not text is named in brackets rather than dropped."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(_content_text(part) for part in content)
    if isinstance(content, dict):
        kind = str(content.get("type") or "")
        if "text" in content and isinstance(content["text"], str):
            return content["text"]
        if kind in ("image_url", "image", "input_image"):
            return "[image]"
        if kind in ("tool_use", "tool_call", "function_call"):
            return _tool_call_text(content)
        if kind in ("audio", "input_audio", "file"):
            return f"[{kind}]"
        return json.dumps(content, ensure_ascii=False, default=str)
    return str(content)


def _tool_call_text(call: Dict[str, Any]) -> str:
    fn = call.get("function") if isinstance(call.get("function"), dict) else {}
    name = call.get("name") or fn.get("name") or "tool"
    args = call.get("args", call.get("input", fn.get("arguments", "")))
    if not isinstance(args, str):
        args = json.dumps(args, ensure_ascii=False, default=str)
    return f"[tool call {name}({args})]"


def _message_content(message: Any) -> str:
    """The text of one chat message in any of the shapes LangSmith stores:
    ``{"content": ...}``, ``{"kwargs": {"content": ...}}`` (a serialized
    LangChain message), ``{"text": ...}``, or a ``[role, content]`` pair; or
    a list of messages, one per line. Tool calls on an AI message are kept,
    since a message that only calls a tool has empty content."""
    if isinstance(message, str):
        return message
    if isinstance(message, (list, tuple)) and len(message) == 2 \
            and isinstance(message[0], str) and not isinstance(message[1], dict):
        return _content_text(message[1])
    if isinstance(message, (list, tuple)):
        return "\n".join(t for t in (_message_content(m) for m in message) if t)
    if isinstance(message, dict):
        if "kwargs" in message and isinstance(message["kwargs"], dict):
            return _message_content(message["kwargs"])
        if "message" in message:             # a generation wrapping a message
            return _message_content(message["message"])
        text = _content_text(message.get("content", message.get("text")))
        calls = (message.get("tool_calls")
                 or (message.get("additional_kwargs") or {}).get("tool_calls") or [])
        call_text = " ".join(_tool_call_text(c) for c in calls if isinstance(c, dict))
        return " ".join(t for t in (text, call_text) if t)
    return "" if message is None else str(message)


def _run_text(value: Any, keys) -> str:
    """A LangSmith run's input or output as text.

    It used to read only ``inputs.input``/``prompt`` and
    ``outputs.output``/``text``. An LLM run keeps its text in a ``messages``
    array (or ``generations`` on the way out), so a chat run arrived as a
    step with no text; and a runnable called with a plain string has string
    inputs, which raised and lost the whole trace.
    """
    if value is None:
        return ""
    if not isinstance(value, dict):
        return _message_content(value)
    for key in keys:
        if key not in value or value[key] in (None, "", [], {}):
            continue
        found = value[key]
        if key in ("messages", "prompts", "generations") and isinstance(found, list):
            parts = []
            for entry in found:
                if isinstance(entry, list) and entry and not isinstance(entry[0], str):
                    parts.extend(_message_content(m) for m in entry)   # list per prompt
                else:
                    parts.append(_message_content(entry))
            return "\n".join(p for p in parts if p)
        return _message_content(found)
    return ""
