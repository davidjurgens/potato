"""
Experiment runner.

Executes a set of evaluators against a dataset version and produces an
``Experiment`` record. The "target" — how each example's outputs are produced —
is pluggable:

  - ``target`` callable: ``outputs = target(inputs)`` (SDK / pytest / live app)
  - ``outputs_map``: a precomputed ``{example_id: outputs}`` (offline scoring)
  - otherwise outputs are read from ``example.metadata['outputs']`` or
    ``example.inputs['outputs']`` (traces already carrying the agent run)

Evaluators are specified declaratively as ``{"name": ..., "params": {...}}`` and
built via the evaluators registry, so the same runner serves the admin UI, the
automation engine, and the CI plugin.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from potato.eval_datasets.models import Example
from potato.eval_datasets.storage import DatasetStore
from potato.evaluators.registry import build_evaluator
from potato.experiments.models import Experiment, ExperimentResult

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _example_outputs(
    example: Example,
    target: Optional[Callable[[Dict[str, Any]], Any]],
    outputs_map: Optional[Dict[str, Any]],
) -> Any:
    if target is not None:
        return target(example.inputs)
    if outputs_map is not None and example.id in outputs_map:
        return outputs_map[example.id]
    if "outputs" in example.metadata:
        return example.metadata["outputs"]
    if isinstance(example.inputs, dict) and "outputs" in example.inputs:
        return example.inputs["outputs"]
    return example.inputs


def run_experiment(
    dataset_store: DatasetStore,
    dataset_name: str,
    evaluator_specs: List[Dict[str, Any]],
    *,
    experiment_id: str,
    name: str = "",
    target: Optional[Callable[[Dict[str, Any]], Any]] = None,
    outputs_map: Optional[Dict[str, Any]] = None,
    as_of: str = "latest",
    splits: Optional[List[str]] = None,
    metadata: Optional[Dict[str, Any]] = None,
    evaluator_config: Optional[Dict[str, Any]] = None,
    agent: Optional[Dict[str, Any]] = None,
    rescored_from: str = "",
) -> Experiment:
    """Run evaluators over a dataset version and return an Experiment record.

    ``evaluator_config`` is the task config handed to evaluators that take one,
    which is where judge evaluators find ``ai_support``.
    """
    version_id = dataset_store.resolve_version(dataset_name, as_of) or as_of
    examples = dataset_store.list_examples(dataset_name, as_of=as_of, splits=splits)

    # Build evaluators once (reused across examples).
    evaluators = []
    provenance = []
    for spec in evaluator_specs:
        ev = build_evaluator(spec["name"], spec.get("params"), config=evaluator_config)
        # Track the configured key so per-spec keys don't collide.
        key = spec.get("key", ev.key)
        evaluators.append((key, ev))
        entry = {"key": key, "name": spec["name"], **ev.provenance()}
        stored = _storable_params(spec.get("params"))
        if stored is None:
            entry["params_stored"] = False
        else:
            entry["params"] = stored
        provenance.append(entry)

    results: List[ExperimentResult] = []
    score_accum: Dict[str, List[float]] = {}

    for ex in examples:
        outputs = _example_outputs(ex, target, outputs_map)
        ex_scores: Dict[str, Optional[float]] = {}
        ex_results: List[Dict[str, Any]] = []
        for key, ev in evaluators:
            try:
                r = ev.evaluate(
                    outputs=outputs,
                    reference_outputs=ex.reference_outputs,
                    inputs=ex.inputs,
                )
            except Exception as e:  # one evaluator failing must not abort the run
                logger.error(f"Evaluator '{key}' failed on example {ex.id}: {e}")
                ex_scores[key] = None
                ex_results.append({"key": key, "score": None, "comment": f"error: {e}"})
                continue
            ex_scores[key] = r.score
            ex_results.append(r.to_dict())
            if r.score is not None:
                score_accum.setdefault(key, []).append(r.score)
        results.append(ExperimentResult(
            example_id=ex.id, outputs=outputs, scores=ex_scores, results=ex_results,
        ))

    aggregate = {k: (sum(v) / len(v)) for k, v in score_accum.items() if v}

    return Experiment(
        id=experiment_id,
        dataset_name=dataset_name,
        dataset_version=version_id,
        created_at=_now(),
        name=name,
        metadata=metadata or {},
        aggregate_scores=aggregate,
        example_count=len(examples),
        results=results,
        evaluators=provenance,
        agent=dict(agent or {}),
        config_fingerprint=_fingerprint(provenance),
        judge_usage=_judge_usage(results),
        potato_version=_potato_version(),
        rescored_from=rescored_from,
    )


#: Spec params never written to an experiment record: where the judge runs is
#: the server's config, and a key or token in a spec must not land on disk.
_UNSTORED_PARAMS = frozenset({"config", "endpoint"})
from potato.evaluators.base import is_secret_key as _is_secret_key  # noqa: E402


def _storable_params(params: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The spec's params as stored for a rescore, or None if they cannot be.

    ``config``, ``endpoint`` and any key naming a secret are left out (a
    rescore takes the judge from the server's config). Params that are not
    plain JSON (a function, a compiled pattern) cannot be stored; then a rescore
    must be given the evaluators explicitly.
    """
    import json

    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()
                    if k not in _UNSTORED_PARAMS
                    and not _is_secret_key(k)}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value

    cleaned = clean(dict(params or {}))
    try:
        json.dumps(cleaned)
    except (TypeError, ValueError):
        return None
    return cleaned


def _judge_usage(results: List[ExperimentResult]) -> Dict[str, Any]:
    """Totals of every judge call the experiment made, cache hits included.

    ``cost_usd`` sums the priced calls; ``unpriced_calls`` counts the ones with
    no price, so a total that leaves some out says so. Empty when no judge ran.
    """
    totals = {"calls": 0, "cache_hits": 0, "input_tokens": 0, "output_tokens": 0,
              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
              "cost_usd": 0.0, "unpriced_calls": 0, "errors": 0}
    for result in results:
        for item in result.results:
            for call in (item.get("metadata") or {}).get("judge_calls") or []:
                totals["calls"] += 1
                totals["cache_hits"] += 1 if call.get("cache_hit") else 0
                totals["errors"] += 1 if call.get("error") else 0
                for field_name in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                   "cache_creation_input_tokens"):
                    totals[field_name] += call.get(field_name) or 0
                if call.get("cost_usd") is not None:
                    totals["cost_usd"] += call["cost_usd"]
                elif not call.get("error"):
                    totals["unpriced_calls"] += 1
    return totals if totals["calls"] else {}


def _fingerprint(provenance: List[Dict[str, Any]]) -> str:
    """One hash of everything that shapes the scores, for spotting changes."""
    import hashlib
    import json
    text = json.dumps(provenance, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _potato_version() -> str:
    # From the source, not package metadata: an editable install's metadata
    # keeps the version it was installed at.
    try:
        from potato import __version__
        return str(__version__)
    except ImportError:
        return ""
