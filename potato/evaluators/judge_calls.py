"""
The one path from an evaluator to a judge model.

The labeling engine sends every model request through ``RunContext.call``,
which redacts, caches, retries and logs. The evaluators called
``endpoint.query`` directly, so a judge verdict had no record of the model that
gave it, what it cost, or whether personal data went to a third-party API.
``JudgeClient`` gives them the same steps, without the labeling engine's store:

1. PII redaction, when the evaluator's config turns it on and the endpoint is
   remote (``pii_redaction: {enabled: true, categories: [...]}``).
2. The call, through ``query_with_usage`` when the endpoint has it, retried on
   transient failures (a timeout, a dropped connection, a 429 or 5xx).
3. A :class:`JudgeCall` record: provider, model, prompt template, a hash of the
   prompt actually sent, token usage, cost, latency, redaction counts, error.

Every judge evaluator attaches its records to
``EvaluationResult.metadata["judge_calls"]``.
``tests/unit/test_evaluators_judge_calls.py`` checks that each one does.

Cost is ``None`` when the model has no price, never a guess (see
``potato/ai/cost.py``); a model on this machine or a self-hosted type costs 0.
"""

from __future__ import annotations

import contextvars
import functools
import hashlib
import logging
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The judge calls made by the evaluation in progress, if one is collecting.
_CALLS: contextvars.ContextVar = contextvars.ContextVar("potato_judge_calls", default=None)


def text_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


@dataclass
class JudgeCall:
    """What one judge request was, and what it cost."""
    provider: str = ""
    model: str = ""
    template: str = ""          # the evaluator's prompt template id
    prompt_hash: str = ""       # hash of the prompt as sent (after redaction)
    latency_ms: float = 0.0
    attempts: int = 0
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    cost_usd: Optional[float] = None
    cache_hit: bool = False
    redaction: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def ai_support_from(config: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The judge's ``ai_support`` block: ``judge_alignment.ai_support`` first."""
    config = config or {}
    return (config.get("judge_alignment") or {}).get("ai_support") or config.get("ai_support")


class JudgeClient:
    """A judge endpoint plus the steps every judge request goes through."""

    def __init__(self, config: Optional[Dict[str, Any]] = None, endpoint: Any = None,
                 *, owner: str = "evaluator", retries: int = 2):
        self.config = config or {}
        self.owner = owner
        self.retries = max(0, int(retries))
        self._endpoint = endpoint
        self._endpoint_initialized = endpoint is not None
        ai_support = ai_support_from(self.config) or {}
        self.provider = str(ai_support.get("endpoint_type") or
                            getattr(endpoint, "endpoint_type", "") or "")
        ai_config = ai_support.get("ai_config") or {}
        self._model = str(ai_config.get("model") or "")
        self.base_url = ai_config.get("base_url") or ai_config.get("api_base")

    # ----- endpoint -----

    @property
    def endpoint(self):
        if not self._endpoint_initialized:
            self._endpoint_initialized = True
            ai_support = ai_support_from(self.config)
            if not ai_support:
                logger.warning("%s: no ai_support configured", self.owner)
                return None
            try:
                from potato.ai.ai_endpoint import AIEndpointFactory
                self._endpoint = AIEndpointFactory.create_endpoint({"ai_support": ai_support})
            except Exception as e:  # pragma: no cover - provider-dependent
                logger.error("%s: failed to create endpoint: %s", self.owner, e)
                self._endpoint = None
        return self._endpoint

    @property
    def model(self) -> str:
        return self._model or str(getattr(self._endpoint, "model", "") or "")

    # ----- policy -----

    def _redaction_settings(self) -> Optional[Dict[str, Any]]:
        settings = (self.config.get("evaluators") or {}).get("pii_redaction") or {}
        return settings if settings.get("enabled") else None

    def masking(self) -> Optional[List[str]]:
        """The categories masked in this judge's prompts, or None when it sees them as is."""
        settings = self._redaction_settings()
        if settings is None or self._is_local():
            return None
        from potato.labeling_engine.governance.redact import DEFAULT_CATEGORIES
        return sorted(settings.get("categories") or DEFAULT_CATEGORIES)

    def _is_local(self) -> bool:
        from potato.labeling_engine.runtime.calls import _is_local
        return _is_local(self.provider, self.base_url)

    def _cost(self, usage: Optional[Dict[str, Any]]) -> Optional[float]:
        if not usage or usage.get("input_tokens") is None or usage.get("output_tokens") is None:
            return None
        from potato.ai import cost
        if self.provider.lower() in cost.LOCAL_ENDPOINTS and not self._is_local():
            # A hosted service the price table lists as free: not known, not 0.
            return None
        overrides = (self.config.get("ai_budget") or {}).get("prices")
        prices = cost.price_for(self.model, self.provider, overrides)
        if prices is None:
            return 0.0 if self._is_local() else None
        return (usage["input_tokens"] * prices[0] + usage["output_tokens"] * prices[1]) / 1e6

    # ----- the call -----

    def query(self, prompt: str, output_format: Any = None, *,
              template: str = "") -> Tuple[Any, JudgeCall]:
        """Send one judge request. Returns ``(reply, record)``.

        ``reply`` is None when the call failed; ``record.error`` says why.
        """
        record = JudgeCall(provider=self.provider, model=self.model, template=template)
        endpoint = self.endpoint
        if endpoint is None:
            record.error = "no judge endpoint configured"
            return None, record  # no call was made, so nothing is collected
        record.model = self.model

        settings = self._redaction_settings()
        if settings is not None and not self._is_local():
            from potato.labeling_engine.governance.redact import redact
            prompt, record.redaction = redact(prompt, settings.get("categories"))
        record.prompt_hash = text_hash(prompt)

        from potato.labeling_engine.runtime.calls import _is_transient
        reply, usage = None, None
        started = time.time()
        for attempt in range(1 + self.retries):
            record.attempts = attempt + 1
            try:
                if hasattr(endpoint, "query_with_usage"):
                    out = endpoint.query_with_usage(prompt, output_format)
                    if isinstance(out, tuple) and len(out) == 2 and (
                            out[1] is None or isinstance(out[1], dict)):
                        reply, usage = out
                    else:
                        reply = out
                else:
                    reply = endpoint.query(prompt, output_format)
                record.error = None
                break
            except Exception as e:  # the reason goes on the record
                record.error = f"{type(e).__name__}: {e}"[:500]
                if not _is_transient(e) or attempt == self.retries:
                    break
                time.sleep(min(8.0, 0.5 * 2 ** attempt))
        record.latency_ms = round((time.time() - started) * 1000.0, 1)
        if isinstance(usage, dict):
            record.input_tokens = usage.get("input_tokens")
            record.output_tokens = usage.get("output_tokens")
        record.cost_usd = self._cost(usage if isinstance(usage, dict) else None)
        collected = _CALLS.get()
        if collected is not None:
            collected.append(record)
        if record.error:
            logger.error("%s: judge call failed: %s", self.owner, record.error)
            return None, record
        return reply, record


def parse_reply(endpoint: Any, response: Any) -> Dict[str, Any]:
    """A judge reply as a dict, whatever shape the endpoint returned.

    Models often wrap JSON in fences or prose; the endpoint's own parser strips
    those when it has one.
    """
    import json
    if isinstance(response, str):
        if hasattr(endpoint, "parseStringToJson"):
            return endpoint.parseStringToJson(response) or {}
        return json.loads(response)
    if hasattr(response, "model_dump"):
        return response.model_dump()
    if hasattr(response, "dict"):
        return response.dict()
    return response or {}


def records(calls: List[JudgeCall]) -> List[Dict[str, Any]]:
    return [c.to_dict() for c in calls]


def collects_judge_calls(evaluate: Callable) -> Callable:
    """Decorate an evaluator's ``evaluate`` to attach its judge calls.

    Every ``JudgeClient.query`` made while it runs is added to the result's
    ``metadata["judge_calls"]``. A context variable carries the list, so
    evaluations running at the same time keep their calls apart.
    """
    @functools.wraps(evaluate)
    def wrapper(self, *args, **kwargs):
        token = _CALLS.set([])
        try:
            result = evaluate(self, *args, **kwargs)
            calls = _CALLS.get()
        finally:
            _CALLS.reset(token)
        if calls and hasattr(result, "metadata"):
            result.metadata = {**(result.metadata or {}), "judge_calls": records(calls)}
        return result
    wrapper.__collects_judge_calls__ = True
    return wrapper
