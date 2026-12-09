"""
Second look on confident disagreement (AI assistance wave 1, idea 1).

The annotator labels as usual. When they press Next, the answer is saved and
then checked against the study's calibrated decision model: if the model is
at least ``model_threshold`` sure of another label and gives theirs less than
``annotator_threshold``, a short note asks them to look again, with Keep my
answer and Change. By default it does not say what the model thinks
(``reveal: none``); naming the label or showing the distribution is a
different condition, best run as its own arm (``assist_experiment``).

Rules it follows (plans/ai-assistance-ideas.md, section 2.2):

* The first answer is saved before the check and kept in the exposure record,
  so every item still has an unassisted first answer.
* No check on quality-control items, held-out pairs, items blind for the
  labeling engine, or pairs whose arm does not include ``second_look``.
* Off for a scheme until its calibration passes the gate
  (``decision_assist.min_calibration_labels``): an uncalibrated 0.9 means
  nothing.
* **Placebo prompts**: a share (``placebo_rate``) of answers the model agrees
  with get the same note, so a note does not mean "you are wrong" (with two
  options it would otherwise name the answer), and so the effect of simply
  being asked can be measured.
* At most ``max_rate`` of an annotator's answered items are prompted.
* One prompt per item: after Keep or Change, Next moves on.
* The model's view never reaches the browser before it is due; with
  ``reveal: none`` it never does.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SCHEME_TYPES = ("radio", "select", "likert", "slider", "triage", "multiselect")
REVEALS = ("none", "label", "distribution")
DEFAULTS = {"enabled": False, "schemes": None, "model_threshold": 0.9,
            "annotator_threshold": 0.05, "reveal": "none", "placebo_rate": 0.03,
            "max_rate": 0.15}
#: Longest the check waits for a model answer still in flight, in seconds. A
#: slow model means no prompt, never a stuck Next button.
WAIT_SECONDS = 2.0
MESSAGE = "Take a second look at this one before moving on."
MESSAGE_MULTI = ("Take a second look before moving on: one of your choices, or one you "
                 "left out, may deserve another look.")


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("second_look") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("second_look")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.second_look must be a mapping")
    for key in ("model_threshold", "annotator_threshold", "placebo_rate", "max_rate"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f"decision_assist.second_look.{key} must be a number from 0 to 1")
    if raw.get("reveal", "none") not in REVEALS:
        raise ValueError(f"decision_assist.second_look.reveal must be one of {', '.join(REVEALS)}")
    s = settings(config)
    if s["annotator_threshold"] >= s["model_threshold"]:
        raise ValueError("decision_assist.second_look.annotator_threshold must be below "
                         "model_threshold")
    schemes = raw.get("schemes")
    if schemes is not None:
        known = {x.get("name"): x for x in config.get("annotation_schemes") or []
                 if isinstance(x, dict)}
        if not isinstance(schemes, list):
            raise ValueError("decision_assist.second_look.schemes must be a list of scheme names")
        for name in schemes:
            scheme = known.get(name)
            if scheme is None:
                raise ValueError(f"decision_assist.second_look.schemes names '{name}', which "
                                 f"is not an annotation scheme")
            if scheme.get("annotation_type") not in SCHEME_TYPES:
                raise ValueError(f"decision_assist.second_look: scheme '{name}' is "
                                 f"{scheme.get('annotation_type')}; the second look covers "
                                 f"{', '.join(SCHEME_TYPES)}")


# -- answers ----------------------------------------------------------------------

def _format_number(value: Any) -> Optional[str]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return str(int(number)) if number.is_integer() else f"{number:g}"


def saved_answer(user_state, instance_id: str, scheme: Dict[str, Any]) -> Any:
    """The annotator's saved answer in the decision model's terms: an option
    string, or for multiselect a frozenset of labels; None when unanswered."""
    try:
        labels = user_state.get_label_annotations(instance_id) or {}
    except Exception:  # noqa: BLE001
        return None
    name, kind = scheme.get("name"), scheme.get("annotation_type")
    entries = [(label.get_name(), value) for label, value in labels.items()
               if getattr(label, "get_schema", lambda: None)() == name
               and value not in (None, False, "", "false")]
    if kind == "multiselect":
        picked = frozenset(n for n, _v in entries if n not in ("free_response", "text_box"))
        return picked or None
    if kind == "triage":
        for n, value in entries:
            if n == "decision" and str(value) in ("accept", "reject"):
                return str(value)
        return None
    if kind == "slider":
        for n, value in entries:
            if n == "slider":
                return _format_number(value)
        return None
    if kind == "select":
        # A dropdown saves the chosen option as the value of its one input,
        # whose label name is "select-one".
        for _n, value in entries:
            if isinstance(value, str) and value.strip():
                return value
        return None
    for n, _value in entries:
        if n not in ("free_response", "text_box", "bad_text"):
            return str(n)
    return None


def disagreement(scheme: Dict[str, Any], answers: Dict[str, Any], answer: Any,
                 model_threshold: float, annotator_threshold: float) -> Optional[Dict[str, Any]]:
    """The model's confident disagreement with ``answer``, or None.

    One question (choice, score): the model's top option is not the answer,
    has at least ``model_threshold``, and the answer has under
    ``annotator_threshold``. Multiselect (one yes/no per label): some label
    the annotator ticked has p(yes) under ``annotator_threshold`` while the
    model is ``model_threshold`` sure it does not apply, or the reverse for a
    label left out.
    """
    from potato.ai.decision_endpoint import LABEL_SEPARATOR
    name = scheme.get("name")
    if scheme.get("annotation_type") == "multiselect":
        prefix = f"{name}{LABEL_SEPARATOR}"
        for qid, model in answers.items():
            if not qid.startswith(prefix):
                continue
            label = qid[len(prefix):]
            p_yes = float(model.probabilities.get("yes", 0.0))
            ticked = label in answer
            p_theirs, p_other = (p_yes, 1 - p_yes) if ticked else (1 - p_yes, p_yes)
            if p_other >= model_threshold and p_theirs < annotator_threshold:
                return {"label": label, "model_label": "no" if ticked else "yes",
                        "model_p": round(p_other, 4), "annotator_p": round(p_theirs, 4)}
        return None
    model = answers.get(name)
    if model is None:
        return None
    probs = model.probabilities
    top = max(probs, key=probs.get)
    if top == answer:
        return None
    p_top, p_answer = float(probs[top]), float(probs.get(answer, 0.0))
    if p_top >= model_threshold and p_answer < annotator_threshold:
        return {"model_label": top, "model_p": round(p_top, 4),
                "annotator_p": round(p_answer, 4)}
    return None


# -- the check ------------------------------------------------------------------------

def eligible_schemes(config: Dict[str, Any], assist) -> List[Dict[str, Any]]:
    named = settings(config)["schemes"]
    out = []
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") not in SCHEME_TYPES:
            continue
        if named is not None and scheme.get("name") not in named:
            continue
        if assist.ready(scheme["name"]):
            out.append(scheme)
    return out


def _prompted_share(user_state) -> float:
    from potato.ai.exposure import exposures
    try:
        answered = list(user_state.get_annotated_instance_ids())
    except Exception:  # noqa: BLE001
        return 0.0
    if not answered:
        return 0.0
    prompted = sum(1 for iid in answered
                   if any(r.get("prompted", True) for r in exposures(user_state, iid, "second_look")))
    return prompted / len(answered)


def check(config: Dict[str, Any], user_state, user_id: str, instance_id: str,
          assist) -> Dict[str, Any]:
    """Whether to show the note for this saved answer.

    One check per item: the first call that finds a saved answer and a model
    answer records it (``prompted`` true or false) whatever the outcome, and
    later calls answer "already asked". Otherwise an annotator could save one
    answer after another and read off which the model agrees with before
    settling. The reason is for the server log; the route sends the page only
    ``{prompt: false}`` when there is no note.
    """
    from potato.ai.exposure import exposures, log_exposure
    from potato.assist_holdout import assigned_arm, holdout_draw, study_secret, surface_on
    s = settings(config)
    if not s["enabled"] or assist is None:
        return {"prompt": False, "reason": "off"}
    if not surface_on(config, user_id, instance_id, "second_look"):
        return {"prompt": False, "reason": "not in this arm"}
    if exposures(user_state, instance_id, "second_look"):
        return {"prompt": False, "reason": "already asked"}
    if _prompted_share(user_state) >= s["max_rate"]:
        return {"prompt": False, "reason": "rate cap"}
    found, first_answers, distributions = None, {}, {}
    for scheme in eligible_schemes(config, assist):
        answer = saved_answer(user_state, instance_id, scheme)
        if answer is None:
            continue
        try:
            answers = assist.wait(instance_id, scheme["name"], timeout=WAIT_SECONDS)
        except Exception as exc:  # noqa: BLE001
            logger.info("second look: no model answer for %s: %s", instance_id, exc)
            answers = None
        if not answers:
            continue
        first_answers[scheme["name"]] = sorted(answer) if isinstance(answer, frozenset) else answer
        from potato.ai.decision_assist import answer_distribution
        distributions[scheme["name"]] = {k: round(v, 4) for k, v in
                                         answer_distribution(answers, scheme).items()}
        if found is None:
            hit = disagreement(scheme, answers, answer, s["model_threshold"],
                               s["annotator_threshold"])
            if hit:
                found = (scheme, hit)
    if not first_answers:
        return {"prompt": False, "reason": "nothing to check"}
    placebo = False
    if found is None:
        draw = holdout_draw("second-look-placebo", str(user_id), str(instance_id),
                            secret=study_secret(config))
        if draw >= s["placebo_rate"]:
            log_exposure(user_state, instance_id, next(iter(first_answers)), "second_look", "after_answer",
                         shown=[], arm=assigned_arm(config, user_id, instance_id),
                         model=assist.model_version, calibration=assist.calibration_hash,
                         prompted=False, first_answer=first_answers,
                         model_distribution=distributions)
            return {"prompt": False, "reason": "agrees", "checked": True}
        placebo = True
        scheme = next(x for x in eligible_schemes(config, assist) if x["name"] in first_answers)
        hit = {}
    else:
        scheme, hit = found
    multi = scheme.get("annotation_type") == "multiselect"
    response = {"prompt": True, "token": secrets.token_hex(8), "scheme": scheme["name"],
                "message": MESSAGE_MULTI if multi else MESSAGE}
    if s["reveal"] == "label" and hit:
        response["model_label"] = hit.get("label", hit["model_label"]) if multi else hit["model_label"]
    elif s["reveal"] == "distribution":
        response["distribution"] = distributions.get(scheme["name"], {})
    log_exposure(user_state, instance_id, scheme["name"], "second_look", "after_answer",
                 shown=[response.get("model_label")] if response.get("model_label") else [],
                 arm=assigned_arm(config, user_id, instance_id), model=assist.model_version,
                 calibration=assist.calibration_hash, prompted=True, placebo=placebo,
                 token=response["token"],
                 reveal=s["reveal"], first_answer=first_answers, model_distribution=distributions,
                 disagreement=hit or None)
    return response


def record_choice(user_state, instance_id: str, token: str, choice: str) -> bool:
    """Keep or Change, on the exposure record the token names."""
    from potato.ai.exposure import exposures
    if choice not in ("keep", "change"):
        raise ValueError("choice must be keep or change")
    for record in exposures(user_state, instance_id, "second_look"):
        if record.get("token") == token:
            record["choice"] = choice
            return True
    return False
