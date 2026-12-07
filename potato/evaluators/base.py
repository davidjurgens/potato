"""
Core abstractions for the Potato evaluators library.

Evaluators are Flask-free and dependency-light so they can run inside the
automation engine (Phase 4), the experiment runner (Phase 2), and a user's
pytest suite (Phase 5) without importing the web server.

The single shared contract is:

    evaluator.evaluate(outputs=..., reference_outputs=..., inputs=...)
        -> EvaluationResult

so heuristic, trajectory, and LLM-judge evaluators are interchangeable.
"""

from __future__ import annotations

import functools
import hashlib
import inspect
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

#: Constructor arguments that say where a judge runs, not what it measures.
#: The judge's provider and model are recorded separately.
_NOT_PARAMS = frozenset({"self", "endpoint", "config"})


def _stable(value: Any) -> Any:
    """A JSON value for hashing, the same in every process.

    Sets are sorted (their iteration order follows the per-process string
    hash). A compiled regex is its pattern and flags; a function is its name
    and a hash of its bytecode, so two lambdas that differ hash apart. Any
    other object is its type name, which says nothing about its state: two
    such objects with different settings hash the same.
    """
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): _stable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_stable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_stable(v) for v in value), key=lambda v: json.dumps(v, sort_keys=True))
    import re
    if isinstance(value, re.Pattern):
        return {"regex": value.pattern, "flags": int(value.flags)}
    code = getattr(value, "__code__", None)
    if code is not None:
        body = hashlib.sha256(code.co_code + repr(code.co_names).encode()).hexdigest()[:12]
        return {"function": f"{getattr(value, '__module__', '')}."
                            f"{getattr(value, '__qualname__', '')}:{body}"}
    return type(value).__name__


#: Fragments that mark a key as a secret, matched against the key lowercased
#: with every separator removed ("x-api-key" -> "xapikey", "authToken" ->
#: "authtoken"). Matching fails safe: a setting dropped by mistake makes a
#: rescore report "different settings"; a secret kept by mistake is on disk.
#: A bare "key" is not one: evaluators take `key`, `question_key`, `context_key`.
_SECRET_FRAGMENTS = ("apikey", "accesskey", "privatekey", "secretkey", "secret", "token",
                     "passw", "credential", "authoriz", "bearer", "passphrase", "signingkey")
#: Settings that contain a fragment and are not secrets.
_NOT_SECRET = frozenset({"maxtokens", "maxoutputtokens", "maxnewtokens", "maxcompletiontokens",
                         "tokenizer", "tokenbudget"})


def is_secret_key(key) -> bool:
    """Whether a settings key names a secret (see ``_SECRET_FRAGMENTS``)."""
    flat = re.sub(r"[^a-z0-9]", "", str(key).lower())
    return flat not in _NOT_SECRET and any(f in flat for f in _SECRET_FRAGMENTS)


def params_hash(params: Dict[str, Any]) -> str:
    text = json.dumps(_stable(params), sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass
class EvaluationResult:
    """The normalized result every evaluator returns.

    Attributes:
        key: Name of the metric (e.g. "trajectory_match"). One evaluator may
            emit one key; aggregation downstream groups by key.
        score: Normalized numeric score, conventionally in [0, 1] where higher
            is better. May be None for purely categorical results.
        value: The raw/categorical value (bool, label, number) when a score is
            not the natural representation.
        comment: Human-readable explanation (judge reasoning, mismatch detail).
        metadata: Arbitrary extra detail (per-step breakdown, matched pairs).
    """

    key: str
    score: Optional[float] = None
    value: Any = None
    comment: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "score": self.score,
            "value": self.value,
            "comment": self.comment,
            "metadata": self.metadata,
        }


class Evaluator:
    """Base class for all evaluators.

    Subclasses set ``key`` and implement ``evaluate``. Instances are callable
    so they can be passed anywhere a plain function evaluator is expected.
    """

    key: str = "evaluator"
    #: Raise when a change makes this evaluator score differently (a prompt
    #: rewrite, a new rule). Every result records it, so scores from before
    #: and after a change are not compared as if they were the same metric.
    version: int = 1

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        init = cls.__dict__.get("__init__")
        if init is not None and not getattr(init, "__records_params__", False):
            cls.__init__ = _records_params(init)
        evaluate = cls.__dict__.get("evaluate")
        if evaluate is not None and not getattr(evaluate, "__adds_provenance__", False):
            cls.evaluate = _adds_provenance(evaluate)

    def provenance(self) -> Dict[str, Any]:
        """What produced a score: this evaluator, its version, its parameters, its judge."""
        record = {
            "evaluator": self.key,
            "class": type(self).__name__,
            "version": type(self).version,
            "params_hash": params_hash(getattr(self, "_params", {})),
        }
        judge = getattr(self, "_judge", None)
        if judge is not None:
            record["judge"] = {"provider": judge.provider, "model": judge.model,
                               # The prompt a remote judge sees depends on this.
                               "masking": judge.masking()}
        return record

    def evaluate(
        self,
        *,
        outputs: Any = None,
        reference_outputs: Any = None,
        inputs: Any = None,
        **kwargs: Any,
    ) -> EvaluationResult:  # pragma: no cover - abstract
        raise NotImplementedError

    def __call__(self, **kwargs: Any) -> EvaluationResult:
        return self.evaluate(**kwargs)


def _records_params(init):
    """Keep the outermost constructor's arguments, for ``params_hash``."""
    signature = inspect.signature(init)

    @functools.wraps(init)
    def wrapper(self, *args, **kwargs):
        if "_params" not in self.__dict__:
            try:
                bound = signature.bind_partial(self, *args, **kwargs)
                bound.apply_defaults()
                params = {k: v for k, v in bound.arguments.items() if k not in _NOT_PARAMS}
                extra = params.pop("kwargs", None) or params.pop("kw", None) or {}
                if isinstance(extra, dict):
                    params.update({k: v for k, v in extra.items() if k not in _NOT_PARAMS})
            except TypeError:
                params = {}
            self.__dict__["_params"] = params
        init(self, *args, **kwargs)
    wrapper.__records_params__ = True
    return wrapper


def _adds_provenance(evaluate):
    @functools.wraps(evaluate)
    def wrapper(self, *args, **kwargs):
        result = evaluate(self, *args, **kwargs)
        if isinstance(result, EvaluationResult):
            result.metadata = {**(result.metadata or {}), "provenance": self.provenance()}
        return result
    wrapper.__adds_provenance__ = True
    # Keep markers an inner decorator set (collects_judge_calls).
    for marker in ("__collects_judge_calls__",):
        if getattr(evaluate, marker, False):
            setattr(wrapper, marker, True)
    return wrapper
