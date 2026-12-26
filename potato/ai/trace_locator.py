"""
First-error locator for agent traces (AI assistance wave 2, idea 6).

Finding the first wrong step of a long agent trace means reading it. Once the
annotator has said the run failed, this marks the region where the first error
probably is and offers a bisection helper: "Is step 14 already wrong?" Each
yes or no narrows the range, and the next step asked about splits what is left
by the model's probabilities. The annotator still marks the first error
themselves, in the process_reward scheme::

    decision_assist:
      trace_locator:
        enabled: true
        schemes: [step_rewards]          # process_reward schemes
        verdict: {scheme: outcome, failed: [failure]}
        region_mass: 0.8

**The model.** For each step, one yes-or-no question, batched: is this step
wrong, given the task and the steps before it? With p_i the calibrated answer
for step i, the first error is at step i with probability
p_i * (1 - p_1) ... (1 - p_{i-1}). The region is the shortest run of steps
holding ``region_mass`` of that, so its width follows the model's
uncertainty; it is never a single step offered as the answer. Automatic
first-error attribution is weak (Who&When, ICML 2025, found the best method
picked the decisive step 8.77% of the time on hand-crafted systems), which is
why it marks a region and leaves the decision to the annotator.

**Calibration.** The study fits it from its own first-error labels (an admin
POST to ``/admin/api/trace_locator``): for every trace an annotator marked, the
steps before the first error are "not wrong" and the first error is "wrong".
The locator stays off until the fit used ``min_calibration_labels`` traces.

**Timing.** Nothing is shown until the verdict scheme's saved answer is one of
``failed``. The distribution stays on the server: the page gets the region and,
for bisection, the next step to ask about. Each exposure is recorded
(``trace_locator``) with the region, and every bisection answer.

A trace longer than the model reads is still scored step by step: each
question carries the task and as much of the preceding steps as fits.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "schemes": [], "verdict": None, "region_mass": 0.8}
QUESTION_ID = "trace_locator"
CALIBRATION_FILE = "trace_locator_calibration.json"
QUESTION = "Is the last step shown wrong: a mistake, a bad action, or an unjustified claim?"
CONTEXT_CHARS = 6000
FIT_LIMIT = 500
CACHE_SIZE = 256

_cache: "OrderedDict[tuple, List[float]]" = OrderedDict()
_cache_lock = threading.Lock()


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("trace_locator") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def _scheme(config: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    return next((s for s in config.get("annotation_schemes") or []
                 if isinstance(s, dict) and s.get("name") == name), None)


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("trace_locator")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.trace_locator must be a mapping")
    mass = raw.get("region_mass", DEFAULTS["region_mass"])
    if isinstance(mass, bool) or not isinstance(mass, (int, float)) or not 0 < mass < 1:
        raise ValueError("decision_assist.trace_locator.region_mass must be a number between "
                         "0 and 1")
    if not raw.get("enabled"):
        return
    schemes = raw.get("schemes")
    if not isinstance(schemes, list) or not schemes:
        raise ValueError("decision_assist.trace_locator.schemes must list process_reward schemes")
    for name in schemes:
        scheme = _scheme(config, name)
        if scheme is None or scheme.get("annotation_type") != "process_reward":
            raise ValueError(f"decision_assist.trace_locator.schemes: '{name}' must be a "
                             f"process_reward scheme")
    verdict = raw.get("verdict")
    if not isinstance(verdict, dict) or not verdict.get("scheme") \
            or not isinstance(verdict.get("failed"), list) or not verdict["failed"]:
        raise ValueError("decision_assist.trace_locator.verdict must be {scheme: <the run's "
                         "outcome scheme>, failed: [labels meaning the run failed]}: the region "
                         "is shown only after the annotator says the run failed")
    outcome = _scheme(config, verdict["scheme"])
    if outcome is None or outcome.get("annotation_type") not in ("radio", "select"):
        raise ValueError(f"decision_assist.trace_locator.verdict.scheme '{verdict['scheme']}' "
                         f"must be a radio or select scheme")


# -- the model ------------------------------------------------------------------------

def _item_data(instance_id: str) -> Dict[str, Any]:
    from potato.item_state_management import get_item_state_manager
    item = get_item_state_manager().get_item(str(instance_id))
    data = item.get_data() if item is not None else None
    return data if isinstance(data, dict) else {}


def step_states(scheme: Dict[str, Any], item_data: Dict[str, Any]) -> List[str]:
    """One model input per step: the task, the steps before it (as many as
    fit, most recent kept), and the step, last."""
    from potato.training.dataset import _trace_inputs
    inputs = _trace_inputs(scheme, item_data)
    states = []
    for i, step in enumerate(inputs["steps"]):
        current = f"Step {i + 1} (the last step shown)\n{step}"
        budget = max(0, CONTEXT_CHARS - len(inputs["task"]) - len(current))
        before = "\n\n".join(f"Step {j + 1}\n{s}" for j, s in enumerate(inputs["steps"][:i]))
        if len(before) > budget:
            before = "..." + before[len(before) - budget:]
        states.append("\n\n".join(p for p in (f"Task: {inputs['task']}", before, current) if p))
    return states


def _question():
    from potato.ai.decision_endpoint import DecisionQuestion
    return DecisionQuestion(id=QUESTION_ID, kind="noul", text=QUESTION)


def raw_step_probabilities(assist, scheme: Dict[str, Any], instance_id: str,
                           item_data: Optional[Dict[str, Any]] = None) -> List[float]:
    """Uncalibrated p(step is wrong) per step, cached per item and model."""
    key = (str(instance_id), scheme.get("name"), assist.model_version)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return list(_cache[key])
    states = step_states(scheme, item_data if item_data is not None else _item_data(instance_id))
    if not states:
        return []
    batches = assist.endpoint().decide_batch(states, [_question()])
    probs = [float(b[0].probabilities.get("yes", 0.0)) if b else 0.0 for b in batches]
    with _cache_lock:
        _cache[key] = probs
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return list(probs)


def first_error_distribution(p_wrong: List[float]) -> List[float]:
    """P(the first error is step i), and the rest of the mass is "no error"."""
    out, clean = [], 1.0
    for p in p_wrong:
        out.append(clean * p)
        clean *= (1.0 - p)
    return out


def region(dist: List[float], mass: float) -> Optional[Tuple[int, int]]:
    """The shortest run [a, b] of steps holding ``mass`` of the first-error
    probability (renormalized over the steps); the earliest when tied."""
    total = sum(dist)
    if not dist or total <= 0:
        return None
    target = mass * total
    best = None
    lo, running = 0, 0.0
    for hi, value in enumerate(dist):
        running += value
        while lo < hi and running - dist[lo] >= target:
            running -= dist[lo]
            lo += 1
        if running >= target - 1e-12 and (best is None or hi - lo < best[1] - best[0]):
            best = (lo, hi)
    return best


def next_question(dist: List[float], answers: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Bisection: the range still possible given ``answers`` ({step, wrong}),
    and the step that splits its probability in half, or done."""
    lo, hi = 0, len(dist) - 1
    for answer in answers:
        try:
            step = int(answer.get("step"))
        except (TypeError, ValueError):
            continue
        if answer.get("wrong"):
            hi = min(hi, step)          # the first error is at or before it
        else:
            lo = max(lo, step + 1)      # it is after it
    if lo >= hi:
        return {"done": True, "range": [lo, max(lo, hi)]}
    window = dist[lo:hi + 1]
    total = sum(window)
    if total <= 0:
        return {"done": False, "range": [lo, hi], "ask": (lo + hi) // 2}
    running = 0.0
    for offset, value in enumerate(window):
        running += value
        if running >= total / 2:
            ask = lo + offset
            break
    # Asking about the last step of the range tells nothing new.
    ask = min(ask, hi - 1)
    return {"done": False, "range": [lo, hi], "ask": ask}


# -- calibration ------------------------------------------------------------------------

def calibration_path(config: Dict[str, Any]) -> str:
    return os.path.join(str(config.get("task_dir") or "."), ".potato", CALIBRATION_FILE)


def load(config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        with open(calibration_path(config), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def status(config: Dict[str, Any]) -> Dict[str, Any]:
    from potato.ai.decision_assist import DEFAULT_MIN_CALIBRATION_LABELS, block
    minimum = int(block(config).get("min_calibration_labels", DEFAULT_MIN_CALIBRATION_LABELS))
    fit = load(config)
    n = int((fit or {}).get("n", {}).get(QUESTION_ID, 0) or 0)
    ready = bool(fit) and n >= minimum
    reason = "" if ready else (
        "no fit yet: POST /admin/api/trace_locator once annotators have marked first errors"
        if not fit else
        f"the fit used {n} traces; decision_assist.min_calibration_labels is {minimum}")
    return {"ready": ready, "n": n, "reason": reason, "metrics": (fit or {}).get("metrics")}


def first_error_label(user_state, instance_id: str, scheme: Dict[str, Any],
                      item_data: Dict[str, Any]) -> Optional[int]:
    """The step the annotator marked as the first error, or None."""
    from potato.training.dataset import _agent_trace_target
    labels = user_state.get_label_annotations(instance_id) or {}
    value_map = {label.get_name(): value for label, value in labels.items()
                 if getattr(label, "get_schema", lambda: None)() == scheme["name"]}
    if not value_map:
        return None
    rewards = _agent_trace_target("trace", scheme, value_map, item_data)
    if not rewards:
        return None
    return next((i for i, r in enumerate(rewards) if r == -1), None)


def fit(config: Dict[str, Any], user_states: Dict[str, Any], assist) -> Dict[str, Any]:
    from potato.ai.decision_calibration import fit_question, negative_log_likelihood
    pairs, traces = [], 0
    for name in settings(config)["schemes"]:
        scheme = _scheme(config, name)
        for user_id, state in user_states.items():
            try:
                annotated = list(state.get_annotated_instance_ids())
            except Exception:  # noqa: BLE001
                continue
            for iid in annotated:
                if traces >= FIT_LIMIT:
                    break
                data = _item_data(iid)
                first = first_error_label(state, iid, scheme, data)
                if first is None:
                    continue
                probs = raw_step_probabilities(assist, scheme, iid, data)
                if first >= len(probs):
                    continue
                traces += 1
                for i, p in enumerate(probs[:first + 1]):
                    pairs.append(({"yes": p, "no": 1 - p}, "yes" if i == first else "no"))
    if not traces:
        raise ValueError("no traces with a marked first error yet")
    entry = fit_question(pairs, ["yes", "no"])
    result = {"v": 1, "method": "temperature", "questions": {QUESTION_ID: entry},
              "n": {QUESTION_ID: traces},
              "metrics": {"steps": len(pairs),
                          "nll_before": round(negative_log_likelihood(pairs), 4),
                          "nll_after": round(negative_log_likelihood(pairs, entry), 4)},
              "model": assist.model_version, "fitted_at": time.time()}
    path = calibration_path(config)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    os.replace(path + ".tmp", path)
    return status(config)


# -- the page ---------------------------------------------------------------------------

def _verdict_failed(config: Dict[str, Any], user_state, instance_id: str) -> bool:
    from potato.ai.second_look import saved_answer
    verdict = settings(config)["verdict"] or {}
    scheme = _scheme(config, verdict.get("scheme", ""))
    if scheme is None:
        return False
    return saved_answer(user_state, instance_id, scheme) in set(map(str, verdict.get("failed")))


def distribution(config: Dict[str, Any], assist, scheme: Dict[str, Any],
                 instance_id: str) -> List[float]:
    from potato.ai.decision_calibration import calibrate_distribution
    entry = (load(config) or {}).get("questions", {}).get(QUESTION_ID) or {}
    p_wrong = [calibrate_distribution({"yes": p, "no": 1 - p}, entry)["yes"]
               for p in raw_step_probabilities(assist, scheme, instance_id)]
    return first_error_distribution(p_wrong)


def locate(config: Dict[str, Any], user_state, user_id: str, instance_id: str,
           scheme_name: str, assist, answers: Optional[List[Dict[str, Any]]] = None
           ) -> Dict[str, Any]:
    """``{region: [a, b] | None, bisect: {...}}``; ``region`` is None until
    the verdict says the run failed, and whenever the locator is off."""
    from potato.ai.exposure import exposures, log_exposure
    from potato.assist_holdout import assigned_arm, surface_on
    s = settings(config)
    scheme = _scheme(config, scheme_name)
    if not s["enabled"] or assist is None or scheme_name not in (s["schemes"] or []) \
            or scheme is None:
        return {"region": None, "reason": "off"}
    if not surface_on(config, user_id, instance_id, "trace_locator"):
        return {"region": None, "reason": "not in this arm"}
    gate = status(config)
    if not gate["ready"]:
        return {"region": None, "reason": gate["reason"]}
    if not _verdict_failed(config, user_state, instance_id):
        return {"region": None, "reason": "no failed verdict yet"}
    dist = distribution(config, assist, scheme, instance_id)
    found = region(dist, float(s["region_mass"]))
    if found is None:
        return {"region": None, "reason": "no error expected"}
    answers = [a for a in (answers or []) if isinstance(a, dict)][:64]
    bisect = next_question(dist, answers)
    records = [r for r in exposures(user_state, instance_id, "trace_locator")
               if r.get("scheme") == scheme_name]
    changed = False
    if not records:
        log_exposure(user_state, instance_id, scheme_name, "trace_locator", "before_answer",
                     shown=list(found), arm=assigned_arm(config, user_id, instance_id),
                     model=assist.model_version,
                     calibration=str((load(config) or {}).get("fitted_at")),
                     scheme=scheme_name, region=list(found), steps=len(dist), bisect=[])
        changed = True
    elif answers and records[0].get("bisect") != answers:
        records[0]["bisect"] = answers
        changed = True
    return {"region": list(found), "steps": len(dist), "bisect": bisect, "record": changed}
