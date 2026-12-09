"""
The Assistance arms comparison (AI assistance wave 1, idea 2), behind the
admin tab of the same name.

``assist_experiment`` puts each (annotator, item) pair in a named arm (see
assist_holdout.py). For every scheme the study's decision model can answer,
this compares the arms on:

* **answers**: how many pairs in each arm answered the scheme;
* **match the model**: how often the answer equals the decision model's top
  answer, asked about every item offline (one pass, cached), assisted or not;
* **split by whether the model was right**: the reference for an item is the
  majority answer of its ``none``-arm (unassisted) annotators. Matching the
  model more where it is right is help; matching it more where it is wrong is
  over-reliance (Bansal et al. 2021; Vasconcelos et al. 2023). The two are
  reported separately so they cannot cancel out;
* **match the reference**: accuracy against the unassisted majority;
* **seconds per item**, from the annotation telemetry;
* for arms with the second look: prompts, placebo prompts, changes, and
  **flip precision**, the share of changes that moved to the reference.

The difference in model matching between each arm and ``none`` carries a 95%
bootstrap interval over items. An arm with fewer than MIN_PAIRS answers is
counted but not compared.
"""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

from potato.assist_holdout import NONE_ARM, assigned_arm, experiment_settings, is_quality_control_item

MIN_PAIRS = 10
CHOICE_TYPES = ("radio", "select", "likert", "triage", "slider")


def _rate(hits: List[bool]) -> Optional[float]:
    return round(sum(hits) / len(hits), 4) if hits else None


def _bootstrap(by_item: Dict[str, Dict[str, List[bool]]], arm: str, rounds: int = 1000,
               seed: int = 0):
    """95% interval for (model match in ``arm``) - (model match in none),
    resampling items that have answers in both."""
    items = [i for i, groups in by_item.items() if groups.get(arm) and groups.get(NONE_ARM)]
    if len(items) < 5:
        return None
    rng = random.Random(seed)
    diffs = []
    for _ in range(rounds):
        sample = [rng.choice(items) for _ in items]
        a = [h for i in sample for h in by_item[i][arm]]
        b = [h for i in sample for h in by_item[i][NONE_ARM]]
        diffs.append(sum(a) / len(a) - sum(b) / len(b))
    diffs.sort()
    return [round(diffs[int(0.025 * rounds)], 4), round(diffs[int(0.975 * rounds) - 1], 4)]


def _seconds(user_state, instance_id: str) -> Optional[float]:
    data = (getattr(user_state, "instance_id_to_behavioral_data", None) or {}).get(instance_id)
    total = getattr(data, "total_time_ms", None) if data is not None else None
    if total is None and isinstance(data, dict):
        total = data.get("total_time_ms")
    return round(float(total) / 1000.0, 3) if total else None


def arms_report(config: Dict[str, Any], user_states: Dict[str, Any], assist) -> Dict[str, Any]:
    """The comparison for every scheme the decision model answers."""
    from potato.ai.exposure import exposures
    from potato.ai.second_look import saved_answer
    experiment = experiment_settings(config)
    if experiment is None:
        return {"note": "No assistance arms: set assist_experiment to compare kinds of "
                        "assistance (see docs/ai-intelligence/assistance_arms.md)."}
    arm_names = [a["name"] for a in experiment["arms"]]
    report: Dict[str, Any] = {"unit": experiment["unit"], "arms": arm_names, "schemas": {}}
    if assist is None:
        report["note"] = ("decision_assist is off, so there is no model answer to compare "
                          "with; counts and times only.")
    schemes = [s for s in config.get("annotation_schemes") or []
               if isinstance(s, dict) and s.get("annotation_type") in CHOICE_TYPES]
    from potato.assist_adaptive import exploring, settings as adaptive_settings
    # With adaptive help, only the exploration share is still a randomized
    # sample for every annotator. Dropping just the pairs the policy decided
    # would keep mostly the annotators with no clear effect: a selection on
    # the outcome (potato-skill review).
    exploration_only = bool(adaptive_settings(config)["enabled"])
    if exploration_only:
        report["note"] = ("assist_experiment.adaptive is on: the comparison uses the "
                          "exploration pairs only, the share that keeps its random arm.")
    for scheme in schemes:
        name = scheme["name"]
        rows = []                                   # (arm, user, item, answer, seconds, state)
        left_out = 0
        for user_id, state in user_states.items():
            try:
                annotated = state.get_annotated_instance_ids()
            except Exception:  # noqa: BLE001
                continue
            for iid in annotated:
                if is_quality_control_item(iid):
                    continue
                answer = saved_answer(state, iid, scheme)
                if answer is None:
                    continue
                if exploration_only and not exploring(config, str(user_id), str(iid)):
                    left_out += 1
                    continue
                arm = assigned_arm(config, user_id, iid) or "?"
                rows.append((arm, user_id, iid, answer, _seconds(state, iid), state))
        if not rows:
            report["schemas"][name] = {"note": "no answers yet"}
            continue

        reference = {}
        unassisted = defaultdict(Counter)
        for arm, _u, iid, answer, _s, _st in rows:
            if arm == NONE_ARM:
                unassisted[iid][answer] += 1
        for iid, counts in unassisted.items():
            (top, n), *rest = counts.most_common()
            if not rest or rest[0][1] < n:          # no tie
                reference[iid] = top

        model = {}
        if assist is not None and assist.questions(name):
            try:
                answers = assist.predict_many(sorted({iid for _a, _u, iid, *_ in rows}), name)
                model = {iid: a[name].value for iid, a in answers.items() if a and name in a}
            except Exception as exc:  # noqa: BLE001
                report["schemas"][name] = {"error": f"the decision model did not answer: {exc}"}
                continue

        arms: Dict[str, Dict[str, Any]] = {}
        by_item: Dict[str, Dict[str, List[bool]]] = defaultdict(lambda: defaultdict(list))
        for arm in arm_names:
            mine = [r for r in rows if r[0] == arm]
            match = [r[3] == model[r[2]] for r in mine if r[2] in model]
            right = [r[3] == model[r[2]] for r in mine
                     if r[2] in model and r[2] in reference and model[r[2]] == reference[r[2]]]
            wrong = [r[3] == model[r[2]] for r in mine
                     if r[2] in model and r[2] in reference and model[r[2]] != reference[r[2]]]
            ref = [r[3] == reference[r[2]] for r in mine if r[2] in reference and arm != NONE_ARM]
            seconds = sorted(r[4] for r in mine if r[4])
            for r in mine:
                if r[2] in model:
                    by_item[r[2]][arm].append(r[3] == model[r[2]])
            entry = {"answers": len(mine), "match_model": _rate(match),
                     "match_model_when_right": _rate(right), "n_model_right": len(right),
                     "match_model_when_wrong": _rate(wrong), "n_model_wrong": len(wrong),
                     "match_reference": _rate(ref),
                     "median_seconds": seconds[len(seconds) // 2] if seconds else None}
            looks = [rec for r in mine for rec in exposures(r[5], r[2], "second_look")
                     if rec.get("prompted", True)
                     and rec.get("first_answer", {}).get(name) is not None]
            if looks:
                changes = [(rec, r) for r in mine for rec in exposures(r[5], r[2], "second_look")
                           if rec.get("choice") == "change"]
                toward = [r[3] == reference.get(r[2]) for _rec, r in changes if r[2] in reference]
                entry["second_look"] = {
                    "prompts": len(looks), "placebo": sum(1 for x in looks if x.get("placebo")),
                    "changes": len(changes), "flip_precision": _rate(toward),
                    "n_changes_with_reference": len(toward)}
            arms[arm] = entry
        result = {"arms": arms, "n_items_with_reference": len(reference),
                  "n_items_with_model_answer": len(model)}
        if arms.get(NONE_ARM, {}).get("answers", 0) >= MIN_PAIRS:
            for arm in arm_names:
                if arm == NONE_ARM or arms[arm]["answers"] < MIN_PAIRS:
                    continue
                a, b = arms[arm]["match_model"], arms[NONE_ARM]["match_model"]
                if a is not None and b is not None:
                    arms[arm]["match_model_difference"] = round(a - b, 4)
                    arms[arm]["difference_ci95"] = _bootstrap(by_item, arm)
        else:
            result["note"] = (f"fewer than {MIN_PAIRS} answers in the none arm: arms are counted "
                              f"but not compared yet")
        if exploration_only:
            result["non_exploration_pairs_left_out"] = left_out
        report["schemas"][name] = result
    return report
