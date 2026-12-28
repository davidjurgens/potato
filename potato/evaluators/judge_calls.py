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
import math
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The judge calls made by the evaluation in progress, if one is collecting.
_CALLS: contextvars.ContextVar = contextvars.ContextVar("potato_judge_calls", default=None)

#: Which repeated run of an agent the evaluation in progress is scoring. Each
#: run's verdicts are cached apart, so N repeats ask the judge N times and a
#: retest figure includes the judge's own variation.
_RUN: contextvars.ContextVar = contextvars.ContextVar("potato_judge_run", default=0)

#: ``JudgeCall.error`` when the judge answered without the verdict it was asked for.
UNREADABLE = "reply unreadable"


class judging_run:
    """``with judging_run(i):`` judge calls inside score agent run ``i``."""

    def __init__(self, run_index: int):
        self.run_index = int(run_index or 0)

    def __enter__(self):
        self._token = _RUN.set(self.run_index)
        return self

    def __exit__(self, *exc):
        _RUN.reset(self._token)
        return False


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
    cache_hit: bool = False     # served from the verdict store: no request was made
    cache_read_input_tokens: Optional[int] = None      # from the provider's prompt cache
    cache_creation_input_tokens: Optional[int] = None  # written to it
    truncated: bool = False     # the reply hit the output token limit
    redaction: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    @property
    def failure(self) -> str:
        """The comment on a result this call gave no verdict for."""
        return f"judge {UNREADABLE}" if self.error == UNREADABLE else "judge unavailable"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class VerdictStore:
    """Judge replies kept on disk, keyed by everything that shapes the reply.

    The key covers the provider, the model, the judge's generation settings
    (temperature, max tokens; never a secret), the evaluator and its version,
    the exact prompt sent after masking, the reply format and a repetition
    index. Any change to one of those is a new request; asking the same
    question again returns the stored answer. Failed calls are not stored.
    """

    def __init__(self, path: str):
        import os
        import sqlite3
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS verdicts "
                       "(key TEXT PRIMARY KEY, reply TEXT NOT NULL, stored_at REAL NOT NULL)")

    def get(self, key: str) -> Optional[Any]:
        import json
        import sqlite3
        with sqlite3.connect(self.path) as db:
            row = db.execute("SELECT reply FROM verdicts WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        stored = json.loads(row[0])
        return stored.get("value")

    def put(self, key: str, reply: Any) -> None:
        import json
        import sqlite3
        if hasattr(reply, "model_dump"):
            reply = reply.model_dump()
        try:
            text = json.dumps({"value": reply})
        except (TypeError, ValueError):
            return  # a reply that is not JSON is not stored
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT OR REPLACE INTO verdicts VALUES (?, ?, ?)",
                       (key, text, time.time()))


def verdict_store_for(config: Optional[Dict[str, Any]]) -> Optional[VerdictStore]:
    """The store ``evaluators.cache`` names, or None.

    On by default when the config has somewhere to put it
    (``output_annotation_dir``, else ``task_dir``); ``enabled: false`` turns
    it off and ``path`` moves it.
    """
    import os
    config = config or {}
    settings = (config.get("evaluators") or {}).get("cache") or {}
    if settings.get("enabled") is False:
        return None
    path = settings.get("path")
    if path and not os.path.isabs(path):
        # Relative to the task, like every other path in the config, not to
        # wherever the server happened to start.
        path = os.path.join(config.get("task_dir") or ".", path)
    if not path:
        base = config.get("output_annotation_dir") or config.get("task_dir")
        if not base:
            return None
        path = os.path.join(base, "eval_cache", "judge_verdicts.sqlite")
    try:
        return VerdictStore(path)
    except Exception as e:  # an unwritable path costs the cache, not the evaluation
        logger.warning("Judge verdict cache unavailable at %s: %s", path, e)
        return None


def ai_support_from(config: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The judge's ``ai_support`` block: ``judge_alignment.ai_support`` first."""
    config = config or {}
    return (config.get("judge_alignment") or {}).get("ai_support") or config.get("ai_support")


class JudgeClient:
    """A judge endpoint plus the steps every judge request goes through."""

    def __init__(self, config: Optional[Dict[str, Any]] = None, endpoint: Any = None,
                 *, owner: str = "evaluator", retries: int = 2,
                 cache: Optional[VerdictStore] = None, use_cache: bool = True):
        self.config = config or {}
        self.owner = owner
        self.retries = max(0, int(retries))
        self._cache = cache if use_cache else None
        # use_cache=False: every query is a request (a simulated user's turn,
        # which must vary from run to run, is not a verdict to reuse).
        self._cache_resolved = cache is not None or not use_cache
        self._endpoint = endpoint
        self._endpoint_initialized = endpoint is not None
        ai_support = ai_support_from(self.config) or {}
        self.provider = str(ai_support.get("endpoint_type") or
                            getattr(endpoint, "endpoint_type", "") or "")
        ai_config = ai_support.get("ai_config") or {}
        self._model = str(ai_config.get("model") or "")
        self.base_url = ai_config.get("base_url") or ai_config.get("api_base")
        from potato.evaluators.base import is_secret_key, params_hash
        # What the judge is asked with, besides the prompt: temperature, max
        # tokens and so on. Secrets are left out; they change nothing.
        self.settings_hash = params_hash(
            {k: v for k, v in ai_config.items() if not is_secret_key(k)})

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
        return _is_local(self.provider, self.base_url, self.model)

    def _cost(self, usage: Optional[Dict[str, Any]]) -> Optional[float]:
        if not usage or usage.get("input_tokens") is None or usage.get("output_tokens") is None:
            return None
        from potato.ai import cost
        overrides = (self.config.get("ai_budget") or {}).get("prices")
        # Self-hosted types, systemone off hosted Jev, and unlisted models on
        # this machine come back as (0, 0); a hosted service with no row, None.
        prices = cost.price_for(self.model, self.provider, overrides, self.base_url)
        if prices is None:
            return None
        total = usage["input_tokens"] * prices[0] + usage["output_tokens"] * prices[1]
        if self.provider.lower() == "anthropic":
            # Anthropic reports cached prompt tokens apart from input_tokens:
            # writes bill at 1.25x the input price, reads at 0.1x. (OpenAI's
            # cached tokens are inside prompt_tokens already; nothing to add.)
            total += (usage.get("cache_creation_input_tokens") or 0) * prices[0] * 1.25
            total += (usage.get("cache_read_input_tokens") or 0) * prices[0] * 0.1
        return total / 1e6

    # ----- the call -----

    @property
    def cache(self) -> Optional[VerdictStore]:
        if not self._cache_resolved:
            self._cache_resolved = True
            self._cache = verdict_store_for(self.config)
        return self._cache

    def _cache_key(self, text: str, template: str, output_format: Any, sample: Any) -> str:
        fmt = ""
        if output_format is not None:
            fields = getattr(output_format, "model_fields", None) or {}
            fmt = f"{getattr(output_format, '__name__', output_format)}:{sorted(fields)}"
        parts = [self.provider, self.model, self.settings_hash, template, fmt,
                 str(sample), text_hash(text)]
        return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()

    def query(self, prompt: str, output_format: Any = None, *,
              template: str = "", prefix: str = "", sample: int = 0,
              usable: Optional[Callable[[Dict[str, Any]], bool]] = None) -> Tuple[Any, JudgeCall]:
        """Send one judge request. Returns ``(reply, record)``.

        ``reply`` is None when the call failed; ``record.error`` says why.

        ``usable`` says whether a parsed reply holds the verdict asked for. A
        reply that does not (prose, a missing or malformed field) is a failed
        call with the error ``UNREADABLE``: no field may fall back to a
        default, which would read as a verdict.

        ``prefix`` is text that many of this evaluator's prompts start with (the
        transcript every rubric question is about). It is sent first, and an
        endpoint with explicit prompt caching marks it for reuse. ``sample``
        numbers repeated asks of the same question: a repetition is a new
        request, not the stored answer to the first.

        A reply served from the verdict store is plain JSON: for a pydantic
        ``output_format`` it is the model's fields as a dict, not the model.
        Only a readable reply is stored, and a stored one that is not readable
        (an older version kept some) is asked again (see ``_readable``).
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
            prefix, prefix_info = redact(prefix, settings.get("categories"))
            prompt, prompt_info = redact(prompt, settings.get("categories"))
            record.redaction = _merge_redaction(prefix_info, prompt_info)
        record.prompt_hash = text_hash(prefix + prompt)

        cache = self.cache
        run = _RUN.get()
        # Run 0 keeps the key a single run always had, so stored verdicts stay valid.
        sample_key = sample if not run else f"{run}:{sample}"
        key = self._cache_key(prefix + prompt, template, output_format, sample_key) if cache else None
        if cache is not None:
            try:
                stored = cache.get(key)
            except Exception as e:
                logger.warning("%s: verdict cache read failed: %s", self.owner, e)
                stored = None
            if stored is not None and self._readable(endpoint, stored, output_format, usable):
                record.cache_hit = True
                record.input_tokens = record.output_tokens = 0
                record.cost_usd = 0.0
                collected = _CALLS.get()
                if collected is not None:
                    collected.append(record)
                return stored, record

        from potato.labeling_engine.runtime.calls import _is_transient
        reply, usage = None, None
        started = time.time()
        for attempt in range(1 + self.retries):
            record.attempts = attempt + 1
            try:
                if hasattr(endpoint, "query_with_usage"):
                    out = (endpoint.query_with_usage(prompt, output_format, prefix=prefix)
                           if prefix else endpoint.query_with_usage(prompt, output_format))
                    if isinstance(out, tuple) and len(out) == 2 and (
                            out[1] is None or isinstance(out[1], dict)):
                        reply, usage = out
                    else:
                        reply = out
                else:
                    reply = endpoint.query(prefix + prompt, output_format)
                record.error = None
                break
            except Exception as e:  # the reason goes on the record
                record.error = f"{type(e).__name__}: {e}"[:500]
                if not _is_transient(e) or attempt == self.retries:
                    break
                time.sleep(min(8.0, 0.5 * 2 ** attempt))
        record.latency_ms = round((time.time() - started) * 1000.0, 1)
        if not isinstance(usage, dict) and getattr(endpoint, "last_truncated", False) is True:
            usage = {"truncated": True}  # an endpoint that only sets the attribute
        if isinstance(usage, dict):
            record.input_tokens = usage.get("input_tokens")
            record.output_tokens = usage.get("output_tokens")
            record.cache_read_input_tokens = usage.get("cache_read_input_tokens")
            record.cache_creation_input_tokens = usage.get("cache_creation_input_tokens")
            record.truncated = bool(usage.get("truncated"))
        record.cost_usd = self._cost(usage if isinstance(usage, dict) else None)
        collected = _CALLS.get()
        if collected is not None:
            collected.append(record)
        if record.error:
            logger.error("%s: judge call failed: %s", self.owner, record.error)
            return None, record
        readable = self._readable(endpoint, reply, output_format, usable)
        if usable is not None and not readable:
            record.error = UNREADABLE
            logger.warning("%s: the judge's reply held no readable verdict", self.owner)
            return None, record
        # A cut-off reply would come back on every rerun: ask again instead.
        if cache is not None and readable and not record.truncated:
            try:
                cache.put(key, reply)
            except Exception as e:
                logger.warning("%s: verdict cache write failed: %s", self.owner, e)
        return reply, record

    @staticmethod
    def _readable(endpoint: Any, reply: Any, output_format: Any,
                  usable: Optional[Callable[[Dict[str, Any]], bool]]) -> bool:
        """Whether a reply is one an evaluator can use.

        ``usable`` decides when given. Otherwise the reply must parse to an
        object with at least one field of the requested format: the endpoint's
        parser returns text it cannot read as ``{"response": text}``.
        """
        if reply is None:
            return False
        if output_format is None and usable is None:
            return True
        try:
            parsed = parse_reply(endpoint, reply)
        except Exception:
            return False
        if not isinstance(parsed, dict) or not parsed:
            return False
        if usable is not None:
            return usable(parsed)
        fields = getattr(output_format, "model_fields", None)
        return not fields or bool(set(fields) & set(parsed))


def _merge_redaction(*infos):
    infos = [i for i in infos if i]
    if not infos:
        return None
    categories: Dict[str, int] = {}
    spans: List[str] = []
    for info in infos:
        for cat, n in info.get("categories", {}).items():
            categories[cat] = categories.get(cat, 0) + n
        spans.extend(info.get("spans", []))
    return {"categories": categories, "spans": spans}


def parse_reply(endpoint: Any, response: Any) -> Dict[str, Any]:
    """A judge reply as a dict, whatever shape the endpoint returned.

    Models often wrap JSON in fences or prose; the endpoint's own parser strips
    those when it has one. A pydantic reply gives the fields the judge set, not
    the model's defaults.
    """
    import json
    if isinstance(response, str):
        if hasattr(endpoint, "parseStringToJson"):
            return endpoint.parseStringToJson(response) or {}
        return json.loads(response)
    if hasattr(response, "model_dump"):
        return response.model_dump(exclude_unset=True)
    if hasattr(response, "dict"):
        return response.dict(exclude_unset=True)
    return response or {}


def read_bool(value: Any) -> Optional[bool]:
    """A judge's yes or no: a boolean, 1 or 0, or the words true/false/yes/no.

    None for anything else, null included. ``bool("false")`` is True, so a
    verdict must not be read with ``bool``.
    """
    if isinstance(value, str):
        return {"true": True, "yes": True, "1": True,
                "false": False, "no": False, "0": False}.get(value.strip().lower())
    if isinstance(value, (bool, int, float)) and value in (0, 1):
        return bool(value)
    return None


def read_score(value: Any) -> Optional[float]:
    """A judge's score, clamped to 0-1; None when it is not a finite number."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return min(1.0, max(0.0, number)) if math.isfinite(number) else None


def read_items(value: Any, flag: str) -> Optional[List[bool]]:
    """The yes or no under ``flag`` of every item in a judge's list, or None
    when it is not a list or any item has none: a share of the rest would be a
    verdict on part of what was asked."""
    if not isinstance(value, list):
        return None
    flags = [read_bool(item.get(flag)) if isinstance(item, dict) else None for item in value]
    return None if None in flags else flags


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
