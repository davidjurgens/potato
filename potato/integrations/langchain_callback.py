"""
LangChain Callback Handler for Potato

Automatically sends LangChain agent traces to a Potato instance
for human evaluation and annotation.

Requires: pip install langchain-core>=0.1.0

Usage:
    from potato.integrations.langchain_callback import PotatoCallbackHandler

    handler = PotatoCallbackHandler(potato_url="http://localhost:8000")
    chain.invoke({"input": "..."}, config={"callbacks": [handler]})
"""

import json
import logging
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Sequence, Union

import requests

logger = logging.getLogger(__name__)


def _run_name(serialized: Optional[Dict[str, Any]], kwargs: Dict[str, Any],
              default: str) -> str:
    """A run's name. Newer langchain-core passes ``serialized=None`` for
    runnables and the name as a keyword."""
    if kwargs.get("name"):
        return str(kwargs["name"])
    serialized = serialized or {}
    if serialized.get("name"):
        return str(serialized["name"])
    ident = serialized.get("id")
    if isinstance(ident, list) and ident:
        return str(ident[-1])
    return default


def _message_text(content: Any) -> str:
    """A message's text: a string, or the text parts of a content list."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p)
                       for p in content)
    return "" if content is None else str(content)


def _safe_serialize(obj: Any) -> Any:
    """Convert an object to a JSON-safe representation."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _safe_serialize(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_safe_serialize(v) for v in obj]
    # Fall back to string representation
    try:
        return str(obj)
    except Exception:
        return "<unserializable>"


try:
    from langchain_core.callbacks import BaseCallbackHandler as _CallbackBase
except ImportError:  # pragma: no cover - langchain-core is an optional extra
    class _CallbackBase:
        """The attributes LangChain's callback manager reads off a handler.

        Used only when langchain-core is not installed, so the handler can
        still be imported and unit-tested without it.
        """
        raise_error = False
        run_inline = False
        ignore_llm = False
        ignore_chain = False
        ignore_agent = False
        ignore_retriever = False
        ignore_chat_model = False
        ignore_retry = False
        ignore_custom_event = False


class PotatoCallbackHandler(_CallbackBase):
    """
    LangChain callback handler that sends completed traces to Potato.

    Collects run events (chain, LLM, tool starts/ends), tracks
    parent-child relationships, and POSTs the full trace to Potato's
    webhook endpoint when the root chain completes.

    The payload uses the LangSmith format expected by
    ``POST /api/traces/langsmith``.

    It subclasses LangChain's ``BaseCallbackHandler``. It used to be a plain
    class with the right method names, and LangChain's callback manager
    reads attributes off every handler (``ignore_chain``, ``raise_error``):
    under real LangChain the first chain call raised ``AttributeError`` out
    of the user's own ``invoke`` and no trace was ever sent.

    Args:
        potato_url: Base URL of the Potato server (e.g., ``http://localhost:8000``)
        api_key: API key for authenticating with Potato's webhook endpoint
        endpoint: Webhook path (default ``/api/traces/langsmith``)
        send_timeout: HTTP timeout in seconds for the POST request (default 10)
        metadata: Extra metadata dict attached to every trace
    """

    def __init__(
        self,
        potato_url: str,
        api_key: str = "",
        endpoint: str = "/api/traces/langsmith",
        send_timeout: int = 10,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        super().__init__()
        self.potato_url = potato_url.rstrip("/")
        self.api_key = api_key
        self.endpoint = endpoint
        self.send_timeout = send_timeout
        self.extra_metadata = metadata or {}

        # Run tracking — protected by lock for thread-safety
        self._lock = threading.Lock()
        self._runs: Dict[str, dict] = {}  # run_id -> run dict
        #: run_id -> the id of the root run it belongs to. A handler passed in
        #: config to many invokes (or to batch(), or concurrent ainvoke) sees
        #: several traces at once; each is sent alone when its root ends.
        self._root_of: Dict[str, str] = {}
        #: Kept for callers that read it: the most recent root seen.
        self._root_run_id: Optional[str] = None
        self._pending_sends: List[threading.Thread] = []

    # ------------------------------------------------------------------
    # LangChain BaseCallbackHandler interface
    # ------------------------------------------------------------------

    def on_chain_start(
        self,
        serialized: Dict[str, Any],
        inputs: Dict[str, Any],
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        self._start_run(
            run_id=str(run_id),
            parent_run_id=str(parent_run_id) if parent_run_id else None,
            run_type="chain",
            name=_run_name(serialized, kwargs, "chain"),
            inputs=inputs,
            tags=tags,
            metadata=metadata,
        )

    def on_chain_end(
        self,
        outputs: Dict[str, Any],
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        **kwargs: Any,
    ) -> None:
        self._end_run(str(run_id), outputs=outputs)

    def on_chain_error(
        self,
        error: BaseException,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        **kwargs: Any,
    ) -> None:
        self._end_run(str(run_id), error=error)

    def on_llm_start(
        self,
        serialized: Dict[str, Any],
        prompts: List[str],
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        self._start_run(
            run_id=str(run_id),
            parent_run_id=str(parent_run_id) if parent_run_id else None,
            run_type="llm",
            name=(serialized or {}).get("name", "llm"),
            # `input` is the key the receiver reads a step's text from.
            inputs={"prompts": prompts, "input": "\n\n".join(prompts)},
            tags=tags,
            metadata=metadata,
        )

    def on_chat_model_start(
        self,
        serialized: Dict[str, Any],
        messages: List[List[Any]],
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        """A chat model's start. Without it LangChain fell back to
        ``on_llm_start`` with each conversation flattened to one string."""
        convs = [[{"role": getattr(m, "type", "user"),
                   "content": _message_text(getattr(m, "content", m))}
                  for m in conv] for conv in (messages or [])]
        text = "\n\n".join(
            "\n".join(f"{m['role']}: {m['content']}" for m in conv) for conv in convs)
        self._start_run(
            run_id=str(run_id),
            parent_run_id=str(parent_run_id) if parent_run_id else None,
            run_type="llm",
            name=(serialized or {}).get("name", "chat_model"),
            inputs={"messages": convs, "input": text},
            tags=tags,
            metadata=metadata,
        )

    def on_llm_end(
        self,
        response: Any,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        **kwargs: Any,
    ) -> None:
        output = {}
        if hasattr(response, "generations") and response.generations:
            texts = []
            for gen_list in response.generations:
                for gen in gen_list:
                    text = getattr(gen, "text", "") or ""
                    if not text and getattr(gen, "message", None) is not None:
                        # A chat generation whose content is a list of parts.
                        text = _message_text(gen.message.content)
                    texts.append(text if text else str(gen))
            output = {"text": "\n".join(texts)}
        self._end_run(str(run_id), outputs=output)

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        **kwargs: Any,
    ) -> None:
        self._end_run(str(run_id), error=error)

    def on_tool_start(
        self,
        serialized: Dict[str, Any],
        input_str: str,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        self._start_run(
            run_id=str(run_id),
            parent_run_id=str(parent_run_id) if parent_run_id else None,
            run_type="tool",
            name=_run_name(serialized, kwargs, "tool"),
            inputs={"input": input_str},
            tags=tags,
            metadata=metadata,
        )

    def on_tool_end(
        self,
        output: str,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        **kwargs: Any,
    ) -> None:
        self._end_run(str(run_id), outputs={"output": output})

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        **kwargs: Any,
    ) -> None:
        self._end_run(str(run_id), error=error)

    # Retriever callbacks
    def on_retriever_start(
        self,
        serialized: Dict[str, Any],
        query: str,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        self._start_run(
            run_id=str(run_id),
            parent_run_id=str(parent_run_id) if parent_run_id else None,
            run_type="retriever",
            name=_run_name(serialized, kwargs, "retriever"),
            inputs={"query": query},
            tags=tags,
            metadata=metadata,
        )

    def on_retriever_end(
        self,
        documents: Any,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        **kwargs: Any,
    ) -> None:
        output = {"documents": _safe_serialize(documents)}
        self._end_run(str(run_id), outputs=output)

    # Text callbacks (no-ops — captured by LLM callbacks)
    def on_text(self, text: str, **kwargs: Any) -> None:
        pass

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _start_run(
        self,
        run_id: str,
        parent_run_id: Optional[str],
        run_type: str,
        name: str,
        inputs: Any,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        run = {
            "id": run_id,
            "parent_run_id": parent_run_id,
            "run_type": run_type,
            "name": name,
            "inputs": _safe_serialize(inputs),
            "outputs": {},
            "status": "running",
            "start_time": time.time(),
            "end_time": None,
            "tags": tags or [],
            "metadata": metadata or {},
        }

        with self._lock:
            self._runs[run_id] = run
            # A run whose parent this handler never saw is a root here. That
            # is the usual case for a handler attached to one component
            # (ChatOpenAI(callbacks=[handler])) inside a chain invoked
            # without it: the run's parent is the chain, which never reaches
            # this handler and never "ends" here, so the trace was never sent.
            root = self._root_of.get(parent_run_id, run_id) if parent_run_id else run_id
            self._root_of[run_id] = root
            if root == run_id:
                self._root_run_id = run_id
            self._drop_stale_runs()

    def _end_run(
        self,
        run_id: str,
        outputs: Optional[Dict[str, Any]] = None,
        error: Optional[BaseException] = None,
    ) -> None:
        with self._lock:
            run = self._runs.get(run_id)
            if run is None:
                return

            run["end_time"] = time.time()
            run["latency"] = run["end_time"] - run["start_time"]

            if error:
                run["status"] = "error"
                run["outputs"] = {"error": str(error)}
            else:
                run["status"] = "completed"
                run["outputs"] = _safe_serialize(outputs or {})

            # A root's end sends its trace: its own runs, and only those.
            is_root = self._root_of.get(run_id) == run_id
            trace_runs = []
            if is_root:
                ids = [rid for rid, root in self._root_of.items() if root == run_id]
                trace_runs = [self._runs[rid] for rid in ids if rid in self._runs]
                # Sent once, then forgotten. Every run collected used to stay,
                # so the next invoke's POST carried the first trace too; the
                # server took the first trace's root, found it already ingested,
                # and the new trace was lost.
                for rid in ids:
                    self._runs.pop(rid, None)
                    self._root_of.pop(rid, None)

        if is_root:
            self._send_trace(trace_runs, run_id)

    #: Runs kept while their root has not ended. A root that never ends (a
    #: process killed mid-chain, an abandoned stream) would otherwise stay in
    #: a long-lived handler for good.
    MAX_PENDING_RUNS = 10000

    def _drop_stale_runs(self) -> None:
        """Forget the oldest unfinished traces once too many runs are held.
        Called with the lock held."""
        if len(self._runs) <= self.MAX_PENDING_RUNS:
            return
        roots = sorted({root for root in self._root_of.values()},
                       key=lambda r: (self._runs.get(r) or {}).get("start_time", 0))
        dropped = 0
        while len(self._runs) > self.MAX_PENDING_RUNS * 0.9 and roots:
            old = roots.pop(0)
            for rid in [rid for rid, root in self._root_of.items() if root == old]:
                self._runs.pop(rid, None)
                self._root_of.pop(rid, None)
                dropped += 1
        if dropped:
            logger.warning("Dropped %d runs of traces that never finished; more than "
                           "%d runs were waiting", dropped, self.MAX_PENDING_RUNS)

    def _build_payload(self, runs: Optional[List[dict]] = None,
                       root_id: Optional[str] = None) -> dict:
        """A LangSmith-format payload for one trace.

        Every run carries ``trace_id`` (the root's id), so the receiver
        groups them as one trace however the POST is batched. With no
        arguments, everything collected so far, as before.
        """
        if runs is None:
            with self._lock:
                runs = list(self._runs.values())
                root_id = self._root_run_id
        root_run = next((r for r in runs if r["id"] == root_id), None)

        payload = {
            "runs": [
                {
                    "id": r["id"],
                    "trace_id": root_id or r["id"],
                    "parent_run_id": r["parent_run_id"],
                    "run_type": r["run_type"],
                    "name": r["name"],
                    "inputs": r["inputs"],
                    "outputs": r["outputs"],
                    "status": r["status"],
                    "latency": r.get("latency"),
                    "tags": r.get("tags", []),
                }
                for r in runs
            ],
        }

        if root_run:
            payload["project_name"] = root_run.get("name", "langchain")

        return payload

    def _send_trace(self, runs: Optional[List[dict]] = None,
                    root_id: Optional[str] = None) -> None:
        """POST one trace to Potato in a background thread."""
        payload = self._build_payload(runs, root_id)

        def _do_send():
            try:
                url = f"{self.potato_url}{self.endpoint}"
                headers = {"Content-Type": "application/json"}
                if self.api_key:
                    headers["Authorization"] = f"Bearer {self.api_key}"

                resp = requests.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self.send_timeout,
                )
                if resp.status_code < 300:
                    body = resp.json()
                    if isinstance(body, dict) and body.get("status") == "already_present":
                        logger.warning("Potato already had trace %s; nothing was added",
                                       body.get("trace_id"))
                    else:
                        logger.info("Trace sent to Potato: %s", body)
                else:
                    logger.warning(
                        "Potato returned %s: %s", resp.status_code, resp.text
                    )
            except Exception as e:
                logger.error("Failed to send trace to Potato: %s", e)

        thread = threading.Thread(target=_do_send, daemon=True)
        with self._lock:
            self._pending_sends.append(thread)
        thread.start()

    def flush(self, timeout: float = 30.0) -> None:
        """Block until all pending sends complete (or timeout)."""
        with self._lock:
            threads = list(self._pending_sends)
        for t in threads:
            t.join(timeout=timeout)
        with self._lock:
            self._pending_sends = [t for t in self._pending_sends if t.is_alive()]

    def reset(self) -> None:
        """Clear all collected runs (for reuse across multiple chains)."""
        with self._lock:
            self._runs.clear()
            self._root_of.clear()
            self._root_run_id = None
