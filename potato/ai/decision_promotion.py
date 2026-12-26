"""
Promoting a study-adapted Laya when it beats the current one (AI assistance
wave 2, idea 11).

``laya-finetune`` training runs fit Laya on the study's labels. This decides
whether a finished run's model should replace the one the annotation page uses,
and does the replacing::

    decision_assist:
      source: {endpoint_type: laya, model: convaiinnovations/laya, ...}
      adapt:
        enabled: true
        scheme: sentiment
        promote: manual          # or auto: after every successful laya-finetune run
        min_eval_labels: 40

**The comparison.** Both models answer the study's unassisted answers (the
hold-out pairs) on items no training run used for fitting or model selection
(the train and val splits of every recorded run). When the run ledger cannot
be read there is no comparison. Those answers are split in
two by a hash of the item id: each model's temperature is fitted on one half,
and its negative log-likelihood, expected calibration error and accuracy are
measured on the other. The challenger is promoted only when its NLL on that
half is lower. Labels given after assistance never enter the comparison, so a
model cannot win by matching answers it helped produce.

**Promotion** writes ``<task_dir>/.potato/decision_model.json``, which points
the study's decision model at the run's checkpoint and at a calibration
(``decision_model/<run>/calibration.json``) refitted on both halves once the
comparison has chosen the model, so it counts every answer the comparison
used. The calibration gate then applies to that count as usual: when it is
under ``min_calibration_labels``, promotion closes the gate, and the result
says so (``gate_closed``). Every exposure record
names the model, so analyses can be split by model version; changing models in
the middle of an assistance-arms study confounds the arms unless they are
analysed within a version.

A rejected run is remembered and not compared again.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "scheme": None, "promote": "manual", "min_eval_labels": 40}
POINTER = "decision_model.json"
TRAINER = "laya-finetune"
EVAL_LIMIT = 600

_lock = threading.Lock()


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("adapt") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("adapt")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.adapt must be a mapping")
    if raw.get("promote", "manual") not in ("manual", "auto"):
        raise ValueError("decision_assist.adapt.promote must be manual or auto")
    n = raw.get("min_eval_labels", DEFAULTS["min_eval_labels"])
    if isinstance(n, bool) or not isinstance(n, int) or n < 4:
        raise ValueError("decision_assist.adapt.min_eval_labels must be a whole number of at "
                         "least 4")
    if not raw.get("enabled"):
        return
    source = (config.get("decision_assist") or {}).get("source") or {}
    if source.get("endpoint_type") != "laya":
        raise ValueError("decision_assist.adapt promotes laya-finetune checkpoints, so "
                         "decision_assist.source.endpoint_type must be laya")
    scheme = next((s for s in config.get("annotation_schemes") or []
                   if isinstance(s, dict) and s.get("name") == raw.get("scheme")), None)
    if scheme is None or scheme.get("annotation_type") not in ("radio", "select", "likert"):
        raise ValueError("decision_assist.adapt.scheme must name a radio, select or likert "
                         "scheme")


# -- the pointer -----------------------------------------------------------------------

def _dir(config: Dict[str, Any]) -> str:
    return os.path.join(str(config.get("task_dir") or "."), ".potato")


def pointer_path(config: Dict[str, Any]) -> str:
    return os.path.join(_dir(config), POINTER)


def read_pointer(config: Dict[str, Any]) -> Dict[str, Any]:
    try:
        with open(pointer_path(config), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: str, data: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
    os.replace(path + ".tmp", path)


def apply_pointer(config: Dict[str, Any], source: Dict[str, Any]) -> Dict[str, Any]:
    """``source`` with the promoted model and calibration, when there is one."""
    if not settings(config)["enabled"]:
        return source
    current = read_pointer(config).get("current") or {}
    if current.get("model") and os.path.isdir(current["model"]):
        return {**source, "model": current["model"],
                "calibration": current.get("calibration") or source.get("calibration")}
    return source


# -- the comparison ------------------------------------------------------------------------

def _endpoint(source: Dict[str, Any], model: str):
    from potato.ai.ai_endpoint import AIEndpointFactory
    from potato.ai.decision_assist import source_ai_config
    ai_config = {k: v for k, v in source_ai_config({**source, "model": model}).items()
                 if k != "calibration"}
    return AIEndpointFactory.create_endpoint({"ai_support": {
        "enabled": True, "endpoint_type": "laya", "ai_config": ai_config}})


def _halves(rows: List[Tuple[str, str, str]]) -> Tuple[list, list]:
    from potato.assist_holdout import holdout_draw
    fit, test = [], []
    for row in rows:
        (fit if holdout_draw("decision-promotion", "", row[1]) < 0.5 else test).append(row)
    return fit, test


def evaluate(question, texts: Dict[str, str], rows_fit, rows_test, endpoint) -> Dict[str, Any]:
    """Fit a temperature on ``rows_fit`` and score on ``rows_test``."""
    from potato.ai.decision_calibration import (calibrate_distribution,
                                                expected_calibration_error, fit_question,
                                                negative_log_likelihood)
    items = sorted({iid for _u, iid, _l in rows_fit + rows_test})
    answers = endpoint.decide_batch([texts[i] for i in items], [question])
    probs = {iid: a[0].probabilities for iid, a in zip(items, answers)}
    fit_pairs = [(probs[i], label) for _u, i, label in rows_fit]
    test_pairs = [(probs[i], label) for _u, i, label in rows_test]
    entry = fit_question(fit_pairs, question.options)
    calibrated = [(calibrate_distribution(p, entry), g) for p, g in test_pairs]
    accuracy = sum(1 for p, g in calibrated if max(p, key=p.get) == g) / max(1, len(calibrated))
    # The calibration a promoted model is given: fitted on every answer, both
    # halves, once the halves have done their job of choosing the model.
    full = fit_question(fit_pairs + test_pairs, question.options)
    return {"entry": entry, "full_entry": full,
            "nll": round(negative_log_likelihood(test_pairs, entry), 4),
            "ece": round(expected_calibration_error(calibrated), 4),
            "accuracy": round(accuracy, 4)}


def challenger_run(config: Dict[str, Any]):
    from potato.training import store
    s = settings(config)
    pointer = read_pointer(config)
    skip = set(pointer.get("rejected") or []) | {(pointer.get("current") or {}).get("run_id")}
    for run in store.list_runs(config, limit=50, trainer=TRAINER, status="success"):
        if s["scheme"] in run.schema_names and run.run_id not in skip and run.artifact_dir:
            if os.path.isdir(os.path.join(run.artifact_dir, "model")):
                return run
    return None


def compare(config: Dict[str, Any], user_states: Dict[str, Any], run=None,
            endpoint_factory=None) -> Dict[str, Any]:
    """Current against challenger on the held-out unassisted answers."""
    from potato.ai.decision_assist import unassisted_labels
    from potato.ai.decision_endpoint import questions_for_scheme
    from potato.training import store
    s = settings(config)
    run = run or challenger_run(config)
    if run is None:
        return {"challenger": None, "note": "no laya-finetune run to compare"}
    scheme = next(x for x in config.get("annotation_schemes") or []
                  if isinstance(x, dict) and x.get("name") == s["scheme"])
    [question] = questions_for_scheme(scheme, "")
    # Items any run fitted on or selected a model with (train and val). An
    # unreadable ledger stops the comparison: treating it as empty would score
    # a model on the items it memorized.
    try:
        trained = store.fitted_split_ids(config, ("train", "val"))
    except Exception as exc:  # noqa: BLE001
        return {"challenger": run.run_id,
                "note": f"cannot read the training splits ({type(exc).__name__}: {exc}); "
                        f"no comparison"}
    rows = [r for r in unassisted_labels(config, user_states, s["scheme"])
            if r[1] not in trained and r[2] in question.options][:EVAL_LIMIT]
    if len(rows) < int(s["min_eval_labels"]):
        return {"challenger": run.run_id, "eval_labels": len(rows),
                "note": f"{len(rows)} unassisted answers on items no run trained on; "
                        f"decision_assist.adapt.min_eval_labels is {s['min_eval_labels']}"}
    fit_rows, test_rows = _halves(rows)
    if not fit_rows or not test_rows:
        return {"challenger": run.run_id, "eval_labels": len(rows),
                "note": "both halves of the answers need items"}
    from potato.ai.decision_assist import get_decision_assist
    assist = get_decision_assist(config)
    texts = {iid: assist._text(iid) for iid in {r[1] for r in rows}}
    source = (config.get("decision_assist") or {}).get("source") or {}
    current_model = apply_pointer(config, dict(source))["model"]
    make = endpoint_factory or (lambda model: _endpoint(source, model))
    current = evaluate(question, texts, fit_rows, test_rows, make(current_model))
    challenger = evaluate(question, texts, fit_rows, test_rows,
                          make(os.path.join(run.artifact_dir, "model")))
    return {"challenger": run.run_id, "eval_labels": len(rows), "fit_labels": len(fit_rows),
            "test_labels": len(test_rows), "current_model": current_model,
            "current": {k: v for k, v in current.items() if k not in ("entry", "full_entry")},
            "candidate": {k: v for k, v in challenger.items()
                          if k not in ("entry", "full_entry")},
            "better": challenger["nll"] < current["nll"],
            "calibration_labels": len(fit_rows) + len(test_rows),
            "_entry": challenger["full_entry"], "_run": run}


def promote(config: Dict[str, Any], user_states: Dict[str, Any], run=None,
            endpoint_factory=None, force: bool = False) -> Dict[str, Any]:
    """Compare, and promote the challenger when it is better (or ``force``,
    when an admin decides on the numbers). A run that loses is remembered."""
    with _lock:
        result = compare(config, user_states, run, endpoint_factory)
        chosen = result.pop("_run", None)
        entry = result.pop("_entry", None)
        if chosen is None or "better" not in result:
            return {**result, "promoted": False}
        pointer = read_pointer(config)
        if not (result["better"] or force):
            pointer["rejected"] = sorted(set(pointer.get("rejected") or []) | {chosen.run_id})
            _write_json(pointer_path(config), pointer)
            return {**result, "promoted": False}
        s = settings(config)
        calibration = os.path.join(_dir(config), "decision_model", chosen.run_id,
                                   "calibration.json")
        _write_json(calibration, {
            "v": 1, "method": "temperature", "questions": {s["scheme"]: entry},
            "n": {s["scheme"]: result["calibration_labels"]},
            "metrics": {"val_nll_after": result["candidate"]["nll"],
                        "val_ece_after": result["candidate"]["ece"],
                        "val_accuracy_after": result["candidate"]["accuracy"]},
            "run_id": chosen.run_id})
        history = list(pointer.get("history") or [])
        if pointer.get("current"):
            history.append(pointer["current"])
        pointer["current"] = {"run_id": chosen.run_id,
                              "model": os.path.join(chosen.artifact_dir, "model"),
                              "calibration": calibration, "promoted_at": time.time(),
                              "comparison": {k: result[k] for k in ("current", "candidate",
                                                                    "test_labels")}}
        pointer["history"] = history[-20:]
        _write_json(pointer_path(config), pointer)
        from potato.ai.decision_assist import reset
        reset()
        logger.info("decision_assist: promoted %s (NLL %.4f against %.4f)", chosen.run_id,
                    result["candidate"]["nll"], result["current"]["nll"])
        from potato.ai.decision_assist import DEFAULT_MIN_CALIBRATION_LABELS, block
        minimum = int(block(config).get("min_calibration_labels",
                                        DEFAULT_MIN_CALIBRATION_LABELS))
        if result["calibration_labels"] < minimum:
            logger.warning("decision_assist: the promoted model's calibration counts %d "
                           "answers; min_calibration_labels is %d, so the features that act "
                           "on its probabilities are off until it has more",
                           result["calibration_labels"], minimum)
        return {**result, "promoted": True,
                "gate_closed": result["calibration_labels"] < minimum}


def after_training_run(config: Dict[str, Any], run) -> None:
    """With ``promote: auto``, compare and promote after a laya-finetune run."""
    s = settings(config)
    if not s["enabled"] or s["promote"] != "auto" or run.trainer != TRAINER \
            or s["scheme"] not in run.schema_names:
        return
    from potato.user_state_management import get_user_state_manager
    usm = get_user_state_manager()
    try:
        outcome = promote(config, {u: usm.get_user_state(u) for u in usm.get_user_ids()}, run)
        logger.info("decision_assist.adapt after %s: %s", run.run_id,
                    "promoted" if outcome.get("promoted") else outcome.get("note", "kept"))
    except Exception as exc:  # noqa: BLE001 - a failed comparison keeps the current model
        logger.warning("decision_assist.adapt comparison after %s failed: %s", run.run_id, exc)
