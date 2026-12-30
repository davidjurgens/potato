"""
A statistical regression gate: did a change make the agent worse, beyond noise?

Every metric is read as higher-is-better, as every built-in evaluator is
(a judge preset scores 1 for not violated, redteam_attack 1 for withstood).
Compare a lower-is-better metric (latency, cost) only after inverting it.

An absolute threshold ("mean correct >= 0.8") fails a good change on a bad day
and passes a regression that stays above the line. This compares a candidate
experiment with a baseline on the same examples instead:

- **Pass/fail metrics** (every paired score 0 or 1): an exact McNemar test on
  the examples where the two runs disagree.
- **Graded metrics**: a paired bootstrap of the score differences
  (:func:`potato.server_utils.eval_stats.paired_bootstrap`).
- **Several metrics**: the p-values are corrected with Holm's method, so
  checking ten metrics does not give ten chances of a false alarm.
- **Too few pairs**: below ``min_pairs`` shared examples a metric is reported
  as not enough data, not as passed or failed.

A metric regresses when the candidate's mean is lower by more than
``tolerance`` and the corrected p-value is below ``alpha``. An example the
candidate's agent failed on (status ``error``) scores 0 on every metric, since
a crash is not a pass, and with ``repeat`` each crashed run of an example
counts 0 in its mean; set ``errors_as_failures=False`` to leave them out.
This holds when it failed on every example and has no score at all.

:func:`threshold_check` is the absolute check with the noise taken into
account: with ``mode="noise_tolerant"`` a metric fails only when the upper end
of its confidence interval is below the minimum, and with ``mode="strict"``
unless the lower end is at or above it. Repeated runs (``repeat``) narrow the
interval.

Run it from CI::

    python -m potato.experiments.regression_gate --store <datasets dir> \\
        --candidate exp-0012 --baseline exp-0009

which prints the report and exits 1 on a regression.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

MODES = ("mean", "noise_tolerant", "strict")


def mcnemar_p(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value for ``b`` and ``c`` discordant pairs
    (a binomial test of b against n = b + c at p = 0.5)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def holm(pvalues: Dict[str, float]) -> Dict[str, float]:
    """Holm-Bonferroni adjusted p-values, monotone in the original order."""
    ordered = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(ordered)
    adjusted: Dict[str, float] = {}
    running = 0.0
    for rank, (key, p) in enumerate(ordered):
        running = max(running, min(1.0, (m - rank) * p))
        adjusted[key] = running
    return adjusted


def _scores(exp, metric: str, errors_as_failures: bool) -> Dict[str, float]:
    out = {}
    for result in exp.results:
        runs = getattr(result, "runs", None) or []
        if errors_as_failures and runs and any(r.get("status") != "ok" for r in runs):
            # A repeated example's score is the mean of its successful runs
            # only; with crashes counting, it is the mean over every run, a
            # crashed run scoring 0 (as retest counts failed trials).
            ok_scores = [(r.get("scores") or {}).get(metric) for r in runs if r.get("status") == "ok"]
            ok_scores = [float(v) for v in ok_scores
                         if v is not None and not (isinstance(v, float) and math.isnan(v))]
            if ok_scores or all(r.get("status") != "ok" for r in runs):
                # A metric that never applied to this example (no ok run
                # scored it) gets no zeros from its crashes.
                crashed = sum(1 for r in runs if r.get("status") != "ok")
                out[result.example_id] = sum(ok_scores) / (len(ok_scores) + crashed)
            continue
        value = (result.scores or {}).get(metric)
        if value is None and errors_as_failures and getattr(result, "status", "ok") == "error":
            value = 0.0
        if value is not None and not (isinstance(value, float) and math.isnan(value)):
            out[result.example_id] = float(value)
    return out


def _metrics(exp) -> List[str]:
    seen: Dict[str, None] = {}
    for result in exp.results:
        for key, value in (result.scores or {}).items():
            if value is not None:
                seen.setdefault(key, None)
    return list(seen)


def _shared_metrics(candidate, baseline) -> List[str]:
    """The baseline's metrics that the candidate was evaluated on too.

    Scores alone don't show that: a candidate whose agent failed on every
    example has none, and neither has a metric whose judge never answered.
    """
    ran = set(_metrics(candidate)) | {e.get("key") for e in candidate.evaluators or []}
    crashed = bool(candidate.results) and all(r.status == "error" for r in candidate.results)
    if crashed and not candidate.evaluators:  # an older record, without its evaluators
        return _metrics(baseline)
    return [m for m in _metrics(baseline) if m in ran]


def compare_metric(candidate, baseline, metric: str, errors_as_failures: bool = True,
                   seed: int = 12345) -> Dict[str, Any]:
    """The paired comparison for one metric, before correction."""
    from potato.server_utils.eval_stats import paired_bootstrap
    cand = _scores(candidate, metric, errors_as_failures)
    base = _scores(baseline, metric, errors_as_failures)
    shared = sorted(set(cand) & set(base))
    pairs: List[Tuple[float, float]] = [(base[e], cand[e]) for e in shared]
    n = len(pairs)
    out: Dict[str, Any] = {"n": n, "baseline_mean": None, "candidate_mean": None,
                           "difference": None, "p_value": None, "test": None}
    if not n:
        return out
    out["baseline_mean"] = round(sum(b for b, _ in pairs) / n, 4)
    out["candidate_mean"] = round(sum(c for _, c in pairs) / n, 4)
    out["difference"] = round(out["candidate_mean"] - out["baseline_mean"], 4)
    if all(v in (0.0, 1.0) for pair in pairs for v in pair):
        lost = sum(1 for b, c in pairs if b == 1.0 and c == 0.0)
        gained = sum(1 for b, c in pairs if b == 0.0 and c == 1.0)
        out.update(test="mcnemar", p_value=round(mcnemar_p(lost, gained), 6),
                   newly_failing=lost, newly_passing=gained)
    else:
        boot = paired_bootstrap([c for _, c in pairs], [b for b, _ in pairs], seed=seed)
        out.update(test="paired_bootstrap", p_value=boot["p_value"],
                   ci=[boot["lo"], boot["hi"]])
    return out


def gate(candidate, baseline, metrics: Optional[Sequence[str]] = None, alpha: float = 0.05,
         min_pairs: int = 20, tolerance: float = 0.0,
         errors_as_failures: bool = True) -> Dict[str, Any]:
    """Compare ``candidate`` with ``baseline`` on every metric (or ``metrics``).

    Returns ``{passed, regressions, improvements, not_enough_data, metrics,
    settings}``; ``passed`` is False when any metric regressed.
    """
    if not (math.isfinite(alpha) and 0 < alpha < 1):
        raise ValueError("alpha must be between 0 and 1")
    if min_pairs < 2:
        raise ValueError("min_pairs must be at least 2")
    # NaN is not below 0, and nothing is below -NaN: it would turn the gate off.
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance must be a number, 0 or more")
    names = list(metrics) if metrics else _shared_metrics(candidate, baseline)
    results = {m: compare_metric(candidate, baseline, m, errors_as_failures) for m in names}
    tested = {m: r["p_value"] for m, r in results.items()
              if r["n"] >= min_pairs and r["p_value"] is not None}
    adjusted = holm(tested) if tested else {}
    regressions, improvements, thin = [], [], []
    for metric, r in results.items():
        if metric not in adjusted:
            r["verdict"] = "not_enough_data"
            thin.append(metric)
            continue
        r["p_adjusted"] = round(adjusted[metric], 6)
        significant = adjusted[metric] < alpha
        if significant and r["difference"] < -tolerance:
            r["verdict"] = "regressed"
            regressions.append(metric)
        elif significant and r["difference"] > 0:
            r["verdict"] = "improved"
            improvements.append(metric)
        else:
            r["verdict"] = "no_significant_change"
    return {"passed": not regressions, "regressions": regressions, "improvements": improvements,
            "not_enough_data": thin, "metrics": results,
            "settings": {"alpha": alpha, "min_pairs": min_pairs, "tolerance": tolerance,
                         "errors_as_failures": errors_as_failures, "correction": "holm",
                         "candidate": candidate.id, "baseline": baseline.id}}


def threshold_check(values: Sequence[float], minimum: float, mode: str = "mean",
                    confidence: float = 0.95) -> Dict[str, Any]:
    """Whether a metric meets ``minimum``, with its confidence interval.

    ``mean``: the mean is at or above the minimum. ``noise_tolerant``: fail only
    when the whole interval is below it. ``strict``: pass only when the whole
    interval is at or above it.
    """
    from potato.server_utils.eval_stats import bootstrap_ci
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    ci = bootstrap_ci(list(values), confidence=confidence)
    if ci["mean"] is None:
        return {"passed": False, "mean": None, "lo": None, "hi": None, "n": 0, "mode": mode}
    if mode == "mean":
        passed = ci["mean"] >= minimum
    elif mode == "noise_tolerant":
        passed = ci["hi"] >= minimum
    else:
        passed = ci["lo"] >= minimum
    return {"passed": passed, **ci, "mode": mode, "minimum": minimum}


def format_report(report: Dict[str, Any]) -> str:
    lines = [f"Regression gate: {report['settings']['candidate']} against "
             f"{report['settings']['baseline']} (alpha {report['settings']['alpha']}, Holm-corrected)"]
    for metric, r in sorted(report["metrics"].items()):
        if r["verdict"] == "not_enough_data":
            lines.append(f"  {metric}: not enough data ({r['n']} shared examples, "
                         f"{report['settings']['min_pairs']} needed)")
            continue
        extra = (f", {r['newly_failing']} newly failing, {r['newly_passing']} newly passing"
                 if r["test"] == "mcnemar" else "")
        lines.append(f"  {metric}: {r['baseline_mean']} -> {r['candidate_mean']} "
                     f"(n={r['n']}, {r['test']}, p={r['p_adjusted']}{extra}): "
                     f"{r['verdict'].replace('_', ' ')}")
    lines.append("PASSED" if report["passed"] else f"FAILED: {', '.join(report['regressions'])} regressed")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m potato.experiments.regression_gate",
                                     description="Fail when a candidate experiment regressed "
                                                 "against a baseline, beyond noise.")
    parser.add_argument("--store", required=True,
                        help="The experiments' directory (the datasets base dir, or $POTATO_EVAL_STORE)")
    parser.add_argument("--storage", default="file", help="file or sqlite (default file)")
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--metric", action="append", default=[], help="Repeatable; default all shared")
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument("--min-pairs", type=int, default=20)
    parser.add_argument("--tolerance", type=float, default=0.0)
    parser.add_argument("--skip-errors", action="store_true",
                        help="Leave out examples the agent failed on instead of scoring them 0")
    parser.add_argument("--json", action="store_true", help="Print the report as JSON")
    args = parser.parse_args(argv)
    from potato.experiments.storage import create_experiment_store
    store = create_experiment_store(args.storage, args.store)
    found = {name: store.get(eid) for name, eid in (("candidate", args.candidate),
                                                     ("baseline", args.baseline))}
    missing = [f"{name} {getattr(args, name)}" for name, exp in found.items() if exp is None]
    if missing:
        print(f"Not found in {args.store}: {', '.join(missing)}", file=sys.stderr)
        return 2
    try:
        report = gate(found["candidate"], found["baseline"], metrics=args.metric or None,
                      alpha=args.alpha, min_pairs=args.min_pairs, tolerance=args.tolerance,
                      errors_as_failures=not args.skip_errors)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else format_report(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
