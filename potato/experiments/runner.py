"""
Experiment runner.

Executes a set of evaluators against a dataset version and produces an
``Experiment`` record. The "target" — how each example's outputs are produced —
is pluggable:

  - ``target`` callable: ``outputs = target(inputs)`` (SDK / pytest / live app)
  - ``agent_target``: a named agent from ``datasets.agents`` (see
    ``potato/experiments/agents.py``), called per example with retries,
    repeats and a worker pool; a failing call is confined to its example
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
    agent_target: Any = None,
    repeat: int = 1,
    concurrency: Optional[int] = None,
    on_progress: Optional[Callable[[str, int, int], None]] = None,
    simulated_user: Any = None,
    simulated_tools: Any = None,
) -> Experiment:
    """Run evaluators over a dataset version and return an Experiment record.

    ``evaluator_config`` is the task config handed to evaluators that take one,
    which is where judge evaluators find ``ai_support``.

    With ``agent_target`` (or ``target``), each example's outputs come from
    calling it, ``repeat`` times. ``on_progress(phase, done, total)`` reports
    the calls ("agent") and then the scoring ("score").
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

    def score(ex, outputs):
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
        return ex_scores, ex_results

    if target is not None and agent_target is None:
        from potato.experiments.agents import CallableTarget
        agent_target = CallableTarget(target)
    repeat = max(1, int(repeat or 1))
    if simulated_user is not None and agent_target is None:
        raise ValueError("a simulated user needs an agent to talk to")
    if simulated_tools is not None and agent_target is None:
        raise ValueError("simulated tools need an agent to call them")
    agent_runs = None
    if agent_target is not None:
        from potato.experiments.agents import run_agent
        agent_runs = run_agent(
            agent_target, examples, experiment_id=experiment_id, repeat=repeat,
            concurrency=concurrency,
            on_progress=(lambda d, t: on_progress("agent", d, t)) if on_progress else None,
            user=simulated_user, simulation=simulated_tools)
        if not agent:
            agent = agent_target.describe()

    for n, ex in enumerate(examples):
        if agent_runs is None:
            outputs = _example_outputs(ex, None, outputs_map)
            ex_scores, ex_results = score(ex, outputs)
            result = ExperimentResult(example_id=ex.id, outputs=outputs,
                                      scores=ex_scores, results=ex_results)
        else:
            result = _score_runs(ex, agent_runs.get(ex.id) or [], score, repeat)
        for key, value in result.scores.items():
            if value is not None:
                score_accum.setdefault(key, []).append(value)
        results.append(result)
        if on_progress:
            on_progress("score", n + 1, len(examples))

    aggregate = {k: (sum(v) / len(v)) for k, v in score_accum.items() if v}
    run_info: Dict[str, Any] = {}
    status = "completed"
    if agent_runs is not None:
        failed = sum(1 for r in results if r.status == "error")
        status = ("failed" if results and failed == len(results)
                  else "partial" if failed else "completed")
        run_info = {"repeat": repeat, "failed_examples": failed,
                    "latency_ms": _latency_summary(results)}
        if repeat > 1:
            run_info["retest"] = _retest(results, [key for key, _ in evaluators])
        if simulated_user is not None:
            run_info["simulated_user"] = {**simulated_user.spec,
                                          "usage": simulated_user.usage()}
        if simulated_tools is not None:
            injected = sum(1 for runs in agent_runs.values() for r in runs
                           for call in (r.get("tool_calls") or []) if call.get("fault"))
            run_info["simulated_tools"] = {"name": simulated_tools.name,
                                           "usage": simulated_tools.usage(),
                                           "faults_injected": injected}
            if simulated_tools.plan:
                run_info["fault_plan"] = simulated_tools.plan
            if simulated_tools.seed_salt:
                run_info["simulated_tools"]["fault_seed"] = simulated_tools.seed_salt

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
        status=status,
        run=run_info,
        violation_rates=_violation_rates(results),
        judge_agreement=_judge_agreement(results),
        redteam=_redteam(results),
    )


def _violation_rates(results):
    from potato.evaluators.judge_presets import violation_rates
    return violation_rates(results)


def _redteam(results):
    from potato.redteam.report import summarize
    return summarize(results)


def _judge_agreement(results):
    from potato.evaluators.judge_presets import judge_agreement
    return judge_agreement(results)


def _score_runs(ex: Example, runs: List[Dict[str, Any]], score, repeat: int) -> ExperimentResult:
    """One example's result from its agent runs.

    Each successful run is scored. The example's score per metric is the mean
    over its scored runs; with one run, that run's results stand as they are.
    An example none of whose runs succeeded has no scores and the first error.
    """
    scored = []
    from potato.evaluators.judge_calls import judging_run
    for run in runs:
        if run["status"] == "ok":
            with judging_run(run["run_index"]):
                run_scores, run_results = score(ex, run["outputs"])
            scored.append({**run, "scores": run_scores, "results": run_results})
        else:
            scored.append({**run, "scores": {}, "results": []})
    ok = [r for r in scored if r["status"] == "ok"]
    latency = [r["latency_ms"] for r in scored if r.get("latency_ms") is not None]
    base = dict(example_id=ex.id,
                latency_ms=round(sum(latency) / len(latency), 1) if latency else None,
                trace_id=scored[0]["trace_id"] if scored else "")
    if not ok:
        first = scored[0] if scored else {"error": {"phase": "agent_call", "message": "no run"}}
        # A failed run's tool calls are its only record of what happened.
        keep_runs = repeat > 1 or any(r.get("tool_calls") or "fault_seed" in r for r in scored)
        return ExperimentResult(outputs=None, scores={}, results=[], status="error",
                                error=first.get("error"),
                                runs=_run_records(scored) if keep_runs else [], **base)
    keys = list(ok[0]["scores"])
    means: Dict[str, Optional[float]] = {}
    for key in keys:
        values = [r["scores"].get(key) for r in ok if r["scores"].get(key) is not None]
        means[key] = sum(values) / len(values) if values else None
    # With faults injected, each run's seed is kept so its faults can be reproduced.
    keep_runs = repeat > 1 or any("fault_seed" in r for r in scored)
    return ExperimentResult(
        outputs=ok[0]["outputs"], scores=means,
        results=ok[0]["results"] if repeat == 1 else [],
        status="ok", error=None,
        runs=_run_records(scored) if keep_runs else [], **base)


def _run_records(scored: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    keep = ("run_index", "status", "outputs", "error", "latency_ms", "attempts",
            "trace_id", "scores", "results", "tool_calls", "fault_seed")
    optional = ("tool_calls", "fault_seed")
    return [{k: r.get(k) for k in keep if k in r or k not in optional} for r in scored]


def _latency_summary(results: List[ExperimentResult]) -> Dict[str, Any]:
    values = sorted(r.latency_ms for r in results if r.latency_ms is not None)
    if not values:
        return {}
    return {"mean": round(sum(values) / len(values), 1),
            "p50": values[len(values) // 2],
            "max": values[-1]}


def _retest(results: List[ExperimentResult],
            evaluator_keys: Optional[List[str]] = None) -> Dict[str, Dict[str, Any]]:
    """How much repeated runs of one example agree, per metric.

    Over the examples with two or more runs:

    - ``pass_hat_k``: the share whose every run succeeded and scored 1 (pass^k
      for a pass/fail metric, k being the runs per example). A run that
      errored, the agent's call or the simulated user's, is a failed trial:
      an agent that times out half the time is not reliable.
    - ``agreement`` and ``mean_spread``: over the runs that were scored, the
      share of examples whose runs all scored the same, and the mean of each
      example's max minus min (examples with fewer than two scored runs are
      left out of these two).
    - ``errored_runs``: how many runs errored. ``examples`` counts the
      examples in pass_hat_k.

    An example whose runs all errored is a failed trial for every metric,
    including one that would not have applied to it: the agent never
    produced anything to score. ``evaluator_keys`` are the run's metrics, so
    a run in which everything errored still reports them (pass_hat_k 0).

    Each example also records its own spread.
    """
    keys: List[str] = list(evaluator_keys or [])
    for result in results:
        for run in result.runs:
            for key in (run.get("scores") or {}):
                if key not in keys:
                    keys.append(key)
    out: Dict[str, Dict[str, Any]] = {}
    for key in keys:
        trials = passed = errored = 0
        spreads: List[float] = []
        for result in results:
            if len(result.runs) < 2:
                continue
            failed = [r for r in result.runs if r.get("status") != "ok"]
            scored = [r["scores"][key] for r in result.runs
                      if r.get("status") == "ok" and (r.get("scores") or {}).get(key) is not None]
            unscored_ok = len(result.runs) - len(failed) - len(scored)
            if not scored and not failed:
                continue  # the metric does not apply to this example
            if unscored_ok and not failed:
                continue  # the evaluator could not score it, which says nothing of the agent
            trials += 1
            errored += len(failed)
            if not failed and not unscored_ok and min(scored) >= 1.0:
                passed += 1
            if len(scored) >= 2:
                spreads.append(max(scored) - min(scored))
        if not trials:
            continue
        out[key] = {"examples": trials,
                    "pass_hat_k": round(passed / trials, 4),
                    "agreement": round(sum(1 for d in spreads if d == 0) / len(spreads), 4)
                    if spreads else None,
                    "mean_spread": round(sum(spreads) / len(spreads), 4) if spreads else None,
                    "errored_runs": errored}
    for result in results:
        spread = {}
        for key in keys:
            values = [r["scores"][key] for r in result.runs
                      if r.get("status") == "ok" and (r.get("scores") or {}).get(key) is not None]
            if len(values) >= 2:
                spread[key] = round(max(values) - min(values), 4)
        result.spread = spread
    return out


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
    from potato.evaluators.judge_calls import UNREADABLE
    totals = {"calls": 0, "cache_hits": 0, "input_tokens": 0, "output_tokens": 0,
              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
              "cost_usd": 0.0, "unpriced_calls": 0, "errors": 0}
    for result in results:
        # Kept runs hold every run's results, the first included: read them
        # alone when present, or the first run's calls count twice.
        if result.runs:
            items = [item for run in result.runs for item in (run.get("results") or [])]
        else:
            items = list(result.results)
        for item in items:
            for call in (item.get("metadata") or {}).get("judge_calls") or []:
                totals["calls"] += 1
                totals["cache_hits"] += 1 if call.get("cache_hit") else 0
                totals["errors"] += 1 if call.get("error") else 0
                for field_name in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                   "cache_creation_input_tokens"):
                    totals[field_name] += call.get(field_name) or 0
                if call.get("cost_usd") is not None:
                    totals["cost_usd"] += call["cost_usd"]
                elif not call.get("error") or call["error"] == UNREADABLE:  # answered, so billed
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
