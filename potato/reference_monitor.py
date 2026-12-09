"""
Reference monitor: annotator drift and careless answers without overlap or
gold (AI assistance wave 1, idea 4).

Agreement over time needs several annotators per item, psychometrics needs
overlap, and gold needs authored items that regulars learn to spot. A fixed,
calibrated decision model gives a signal on every item instead, including
items one person labelled.

For each annotator, each counted answer is a 0/1 outcome: a **confident
disagreement**, when the model is at least ``confident`` sure of another
label and gives theirs less than ``implausible``. The admin card shows each
annotator's rate with an anytime-valid confidence sequence (the one the
labeling engine's drift audit uses, so it can be looked at after every label
without piling up false alarms), the rate on each label they used, their
median seconds per item, and a flag:

* **above the team**: the lower end of their interval is above the team's
  median rate;
* **rising**: the lower end on their later answers is above the upper end on
  their earlier ones.

A flag means "look at these items", never pass or fail, and nothing happens
automatically: the model can be the one that is wrong, and on subjective
schemes people legitimately disagree with it. The items behind a flag are
listed so a person can check.

**The calibration gate.** A scheme is reported only once its calibration
passes ``decision_assist.min_calibration_labels``; until then its entry says
why (``gate_closed``).

**Which answers count.** Only answers the annotator gave before seeing any
assistance: hold-out pairs (quality-control items excluded), the first
answers the second look keeps, and, in studies with no page-level
suggestions, answers with no assistance shown before them. An answer given
beside a suggestion from the same model would match it trivially.
"""

from __future__ import annotations

import statistics
from typing import Any, Dict, List, Optional

DEFAULTS = {"enabled": False, "schemes": None, "confident": 0.9, "implausible": 0.05,
            "alpha": 0.05, "min_labels": 30, "every": 25}
SCHEME_TYPES = ("radio", "select", "likert", "slider", "triage")
#: Most items listed behind a flag.
LISTED = 20


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("reference_monitor") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("reference_monitor")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.reference_monitor must be a mapping")
    for key in ("confident", "implausible", "alpha"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1:
            raise ValueError(f"decision_assist.reference_monitor.{key} must be between 0 and 1")
    for key in ("min_labels", "every"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"decision_assist.reference_monitor.{key} must be a whole number "
                             f"of at least 1")
    s = settings(config)
    if s["implausible"] >= s["confident"]:
        raise ValueError("decision_assist.reference_monitor.implausible must be below confident")


def _page_assists(config: Dict[str, Any]) -> bool:
    """Whether the study puts anything on the page before an answer that
    leaves no per-item record: hint buttons, the chat assistant, keyword
    highlights (admin keywords or random distractor words). Pre-annotations
    are recorded per item at render, so they are judged by the record."""
    if (config.get("ai_support") or {}).get("enabled"):
        return True
    if (config.get("chat_support") or {}).get("enabled"):
        return True
    keywords = config.get("keyword_highlight_settings") or {}
    return bool(config.get("keyword_highlights_file")
                or (isinstance(keywords, dict) and keywords.get("random_word_probability")))


def counted_answer(config: Dict[str, Any], user_id: str, instance_id: str, user_state,
                   scheme: Dict[str, Any]) -> Optional[str]:
    """The answer this annotator gave before any assistance, or None."""
    from potato.ai.exposure import exposures
    from potato.ai.second_look import saved_answer
    from potato.assist_holdout import is_held_out, is_quality_control_item
    if is_quality_control_item(instance_id):
        return None
    if is_held_out(config, user_id, instance_id):
        answer = saved_answer(user_state, instance_id, scheme)
        return answer if isinstance(answer, str) else None
    records = exposures(user_state, instance_id)
    for record in records:
        first = (record.get("first_answer") or {}).get(scheme["name"])
        if record.get("surface") == "second_look" and isinstance(first, str):
            return first
        # The rationale check records the label chosen when its note appeared.
        if record.get("surface") == "rationale_check" and record.get("scheme") == scheme["name"] \
                and isinstance(record.get("label"), str):
            return record["label"]
    if _page_assists(config) or any(r.get("timing") == "before_answer" for r in records):
        return None
    answer = saved_answer(user_state, instance_id, scheme)
    return answer if isinstance(answer, str) else None


def _outcome(probs: Dict[str, float], answer: str, confident: float, implausible: float) -> int:
    top = max(probs, key=probs.get)
    return int(top != answer and probs[top] >= confident and probs.get(answer, 0.0) < implausible)


def _seconds(user_state, instance_id: str) -> Optional[float]:
    data = (getattr(user_state, "instance_id_to_behavioral_data", None) or {}).get(instance_id)
    total = getattr(data, "total_time_ms", None) if data is not None else None
    return float(total) / 1000.0 if total else None


def annotator_rows(config: Dict[str, Any], user_states: Dict[str, Any], scheme: Dict[str, Any],
                   assist) -> Dict[str, List[Dict[str, Any]]]:
    """Per annotator, their counted answers in the order they annotated them,
    each with the model's distribution."""
    rows: Dict[str, List[Dict[str, Any]]] = {}
    pending = []
    for user_id, state in user_states.items():
        try:
            annotated = list(state.get_annotated_instance_ids())
        except Exception:  # noqa: BLE001
            continue
        order = getattr(state, "instance_id_to_order", None) or {}
        annotated.sort(key=lambda iid: order.get(iid, 10 ** 9))
        for iid in annotated:
            answer = counted_answer(config, str(user_id), str(iid), state, scheme)
            if answer is not None:
                pending.append((str(user_id), str(iid), answer, _seconds(state, iid)))
    if not pending:
        return rows
    answers = assist.predict_many(sorted({iid for _u, iid, _a, _s in pending}), scheme["name"])
    for user_id, iid, answer, seconds in pending:
        model = (answers.get(iid) or {}).get(scheme["name"])
        if model is None:
            continue
        rows.setdefault(user_id, []).append({"item": iid, "answer": answer, "seconds": seconds,
                                             "probs": model.probabilities})
    return rows


def report(config: Dict[str, Any], user_states: Dict[str, Any], assist) -> Dict[str, Any]:
    """The admin card's data: per scheme, per annotator."""
    from potato.labeling_engine.audit.drift import confidence_sequence
    s = settings(config)
    out: Dict[str, Any] = {"settings": {k: s[k] for k in ("confident", "implausible", "alpha",
                                                           "min_labels")},
                           "schemas": {}}
    names = s["schemes"]
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") not in SCHEME_TYPES:
            continue
        if (names is not None and scheme["name"] not in names) or not assist.questions(scheme["name"]):
            continue
        # A confident disagreement is a probability claim ("0.9 sure"), so the
        # scheme waits for the calibration gate like every feature that acts
        # on one.
        gate = assist.status(scheme["name"])
        if not gate.get("ready"):
            out["schemas"][scheme["name"]] = {
                "gate_closed": True,
                "error": f"Off until the model is calibrated for this scheme: {gate.get('reason')}"}
            continue
        try:
            per_user = annotator_rows(config, user_states, scheme, assist)
        except Exception as exc:  # noqa: BLE001
            out["schemas"][scheme["name"]] = {"error": f"the decision model did not answer: {exc}"}
            continue
        annotators = {}
        for user_id, rows in per_user.items():
            outcomes = [_outcome(r["probs"], r["answer"], s["confident"], s["implausible"])
                        for r in rows]
            low, high = confidence_sequence(outcomes, s["alpha"])[-1]
            half = len(outcomes) // 2
            earlier = confidence_sequence(outcomes[:half], s["alpha"])[-1] if half >= 5 else None
            later = confidence_sequence(outcomes[half:], s["alpha"])[-1] if half >= 5 else None
            by_label: Dict[str, List[int]] = {}
            for r, o in zip(rows, outcomes):
                by_label.setdefault(r["answer"], []).append(o)
            seconds = sorted(r["seconds"] for r in rows if r["seconds"])
            annotators[user_id] = {
                "n": len(outcomes), "rate": round(sum(outcomes) / len(outcomes), 4),
                "interval": [round(low, 4), round(high, 4)],
                "by_label": {k: {"n": len(v), "rate": round(sum(v) / len(v), 4)}
                             for k, v in sorted(by_label.items())},
                "median_seconds": seconds[len(seconds) // 2] if seconds else None,
                "earlier": [round(x, 4) for x in earlier] if earlier else None,
                "later": [round(x, 4) for x in later] if later else None,
                "items": [r["item"] for r, o in zip(rows, outcomes) if o][:LISTED],
            }
        rates = [a["rate"] for a in annotators.values() if a["n"] >= s["min_labels"]]
        median = statistics.median(rates) if rates else None
        for entry in annotators.values():
            flags = []
            if entry["n"] >= s["min_labels"]:
                if median is not None and len(rates) >= 3 and entry["interval"][0] > median:
                    flags.append("above the team")
                if entry["earlier"] and entry["later"] and entry["later"][0] > entry["earlier"][1]:
                    flags.append("rising")
            entry["flags"] = flags
        out["schemas"][scheme["name"]] = {"team_median_rate": median, "annotators": annotators}
    return out
