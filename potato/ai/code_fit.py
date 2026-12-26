"""
QDA code-definition check (AI assistance wave 2, idea 10).

After a coder applies code X to an excerpt, the decision model answers one
yes-or-no question: does this excerpt fit X's current definition (its short
definition, or its definition, from the living codebook)? When the
calibrated probability is under ``threshold``, an occasional note says the
excerpt may not match the definition, with **Keep**, **Recode** and **Revise
the definition**. It never codes anything itself::

    decision_assist:
      code_fit_check:
        enabled: true
        threshold: 0.1
        min_definition_chars: 40
        max_rate: 0.1

**Calibration.** No ``decision-calibrate`` run fits this question, so the
study fits it from its own coding: an admin asks for a fit
(``POST /admin/api/code_fit/fit``) and the model scores every coded excerpt
against every code with a long enough definition. An excerpt's own code is a
"yes", the other codes a "no", and a temperature is fitted on those answers.
The check stays off until the fit used at least
``decision_assist.min_calibration_labels`` coded excerpts. Codes that overlap
make some of the "no" answers wrong, which pushes the fitted probabilities
toward the middle; a low ``threshold`` keeps notes rare for that reason.

The fit also lists coded excerpts that fit none of the definitions well:
candidates for a new code, or for a broader definition.

Interview data is usually sensitive, so the decision model must run on this
server: the server refuses to start otherwise. Qualitative coding is
interpretive: the note is rare (``max_rate`` of the coder's checks at most),
never changes a code, and the coder can turn it off for the session. Only a
coding the coder has saved is checked, at most ``MAX_CHECKS_PER_ITEM`` per
item.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "threshold": 0.1, "min_definition_chars": 40, "max_rate": 0.1}
QUESTION_ID = "code_fit"
CALIBRATION_FILE = "code_fit_calibration.json"
QUESTION = 'Does this excerpt fit the code "{name}", defined as: {definition}'
MESSAGE = 'This excerpt may not match the current definition of "{code}".'
#: Most excerpts one fit scores (each is one model call over every code).
FIT_LIMIT = 2000
#: Most codings checked on one item per coder.
MAX_CHECKS_PER_ITEM = 20
MAX_UNFIT_LISTED = 50

_fit_lock = threading.Lock()


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("code_fit_check") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("code_fit_check")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.code_fit_check must be a mapping")
    for key in ("threshold", "max_rate"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f"decision_assist.code_fit_check.{key} must be a number from 0 to 1")
    chars = raw.get("min_definition_chars", DEFAULTS["min_definition_chars"])
    if isinstance(chars, bool) or not isinstance(chars, int) or chars < 1:
        raise ValueError("decision_assist.code_fit_check.min_definition_chars must be a whole "
                         "number of at least 1")
    if not raw.get("enabled"):
        return
    from potato.codebook.saved_labels import codebook_scheme_names
    if not codebook_scheme_names(config):
        raise ValueError("decision_assist.code_fit_check needs a codebook-backed span scheme "
                         "(a scheme with `codebook:`)")
    source = (config.get("decision_assist") or {}).get("source") or {}
    from potato.ai.assist_router import locality
    from potato.ai.decision_assist import source_ai_config
    if locality(source.get("endpoint_type"), source_ai_config(source)) != "local":
        raise ValueError("decision_assist.code_fit_check sends coded excerpts to the decision "
                         "model, so the model must run on this server; decision_assist.source "
                         "is remote")


# -- the codebook ---------------------------------------------------------------------

def _project(config: Dict[str, Any]) -> str:
    return config.get("annotation_task_name") or "default"


def definitions(config: Dict[str, Any]) -> Dict[str, str]:
    """``{code name: definition}`` for codes whose definition is long enough."""
    from potato.codebook import blocks
    from potato.codebook.codebook import Codebook
    task_dir = str(config.get("task_dir") or ".")
    project = _project(config)
    try:
        name_to_id = Codebook.load(task_dir, project).label_to_id()
        gloss = blocks.gloss_by_code(task_dir, project)
    except Exception as exc:  # noqa: BLE001 - no codebook yet
        logger.info("code fit: no codebook: %s", exc)
        return {}
    minimum = int(settings(config)["min_definition_chars"])
    return {name: gloss[cid].strip() for name, cid in name_to_id.items()
            if len((gloss.get(cid) or "").strip()) >= minimum}


def question(name: str, definition: str, qid: str = QUESTION_ID):
    from potato.ai.decision_endpoint import DecisionQuestion
    return DecisionQuestion(id=qid, kind="noul",
                            text=QUESTION.format(name=name, definition=definition))


def _item_text(instance_id: str) -> str:
    from potato.item_state_management import get_item_state_manager
    item = get_item_state_manager().get_item(str(instance_id))
    return str(item.get_text() or "") if item is not None else ""


def coded_excerpts(config: Dict[str, Any], user_states: Dict[str, Any]
                   ) -> List[Tuple[str, str, str, str]]:
    """``(coder, item, code, excerpt)`` for every saved coding of a span."""
    from potato.codebook.saved_labels import codebook_scheme_names
    schemes = codebook_scheme_names(config)
    out = []
    texts: Dict[str, str] = {}
    for user_id, state in user_states.items():
        try:
            annotated = list(state.get_annotated_instance_ids())
        except Exception:  # noqa: BLE001
            continue
        for iid in annotated:
            for span in (state.get_span_annotations(iid) or {}):
                if not (getattr(span, "get_schema", None) and span.get_schema() in schemes):
                    continue
                if iid not in texts:
                    texts[iid] = _item_text(iid)
                excerpt = texts[iid][span.get_start():span.get_end()].strip()
                if excerpt:
                    out.append((str(user_id), str(iid), span.get_name(), excerpt))
    return out


# -- calibration ----------------------------------------------------------------------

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
        "no fit yet: POST /admin/api/code_fit/fit once coders have coded excerpts" if not fit
        else f"the fit used {n} coded excerpts; decision_assist.min_calibration_labels is {minimum}")
    return {"ready": ready, "n": n, "reason": reason, "metrics": (fit or {}).get("metrics"),
            "unfit": (fit or {}).get("unfit", []), "fitted_at": (fit or {}).get("fitted_at")}


def _scores(assist, excerpt: str, defs: Dict[str, str]) -> Dict[str, float]:
    """Raw p(fit) of one excerpt for every code, in one model call."""
    names = list(defs)
    questions = [question(n, defs[n], qid=f"{QUESTION_ID}:{i}") for i, n in enumerate(names)]
    answers = {a.id: a for a in assist.endpoint().decide(excerpt, questions)}
    return {n: float(answers[f"{QUESTION_ID}:{i}"].probabilities.get("yes", 0.0))
            for i, n in enumerate(names) if f"{QUESTION_ID}:{i}" in answers}


def fit(config: Dict[str, Any], user_states: Dict[str, Any], assist) -> Dict[str, Any]:
    """Score coded excerpts against every definition, fit the temperature,
    write the calibration file and return its status."""
    import time
    from potato.ai.decision_calibration import (calibrate_distribution, fit_question,
                                                negative_log_likelihood)
    defs = definitions(config)
    if len(defs) < 2:
        raise ValueError("the fit needs at least two codes with a definition of "
                         f"{settings(config)['min_definition_chars']} characters or more")
    rows = [r for r in coded_excerpts(config, user_states) if r[2] in defs][:FIT_LIMIT]
    if not rows:
        raise ValueError("no coded excerpts of codes with a definition yet")
    with _fit_lock:
        pairs, scored = [], []
        for coder, iid, code, excerpt in rows:
            scores = _scores(assist, excerpt, defs)
            scored.append((coder, iid, code, excerpt, scores))
            for name, p in scores.items():
                pairs.append(({"yes": p, "no": 1 - p}, "yes" if name == code else "no"))
        entry = fit_question(pairs, ["yes", "no"])
        threshold = float(settings(config)["threshold"])
        unfit = []
        for coder, iid, code, excerpt, scores in scored:
            best = max((calibrate_distribution({"yes": p, "no": 1 - p}, entry)["yes"]
                        for p in scores.values()), default=0.0)
            if best < threshold:
                unfit.append({"coder": coder, "instance_id": iid, "code": code,
                              "excerpt": excerpt[:300], "best_fit": round(best, 4)})
        result = {"v": 1, "method": "temperature", "questions": {QUESTION_ID: entry},
                  "n": {QUESTION_ID: len(rows)},
                  "metrics": {"pairs": len(pairs),
                              "nll_before": round(negative_log_likelihood(pairs), 4),
                              "nll_after": round(negative_log_likelihood(pairs, entry), 4)},
                  "model": assist.model_version, "fitted_at": time.time(),
                  "unfit": unfit[:MAX_UNFIT_LISTED], "unfit_total": len(unfit)}
        path = calibration_path(config)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(result, handle, indent=1)
        os.replace(tmp, path)
    return status(config)


# -- the check ------------------------------------------------------------------------

def _noted_share(user_state) -> Tuple[int, int]:
    from potato.ai.exposure import exposures
    checked = noted = 0
    for iid in list(getattr(user_state, "instance_id_to_behavioral_data", {}) or {}):
        for record in exposures(user_state, iid, "code_fit"):
            checked += 1
            noted += 1 if record.get("noted") else 0
    return checked, noted


def _saved_coding(user_state, instance_id: str, code: str, start: int, end: int) -> bool:
    try:
        spans = user_state.get_span_annotations(instance_id) or {}
    except Exception:  # noqa: BLE001
        return False
    return any(getattr(span, "get_name", lambda: None)() == code
               and span.get_start() == start and span.get_end() == end for span in spans)


def check(config: Dict[str, Any], user_state, user_id: str, instance_id: str, code: str,
          start: int, end: int, assist) -> Dict[str, Any]:
    """``{note: false}``, or ``{note: true, message, code, token}``."""
    from potato.ai.decision_calibration import calibrate_distribution
    from potato.ai.exposure import exposures, log_exposure
    from potato.assist_holdout import assigned_arm, surface_on
    s = settings(config)
    if not s["enabled"] or assist is None:
        return {"note": False, "reason": "off"}
    if not surface_on(config, user_id, instance_id, "code_fit"):
        return {"note": False, "reason": "not in this arm"}
    gate = status(config)
    if not gate["ready"]:
        return {"note": False, "reason": gate["reason"]}
    definition = definitions(config).get(code)
    if not definition:
        return {"note": False, "reason": "no definition long enough"}
    try:
        start, end = int(start), int(end)
    except (TypeError, ValueError):
        return {"note": False, "reason": "bad offsets"}
    # Only a coding the coder has saved: offsets and a code the page merely
    # sends would let anyone ask the model about any stretch of text.
    if not _saved_coding(user_state, instance_id, code, start, end):
        return {"note": False, "reason": "no saved coding"}
    excerpt = _item_text(instance_id)[max(0, start):max(0, end)].strip()
    if not excerpt:
        return {"note": False, "reason": "empty excerpt"}
    records = exposures(user_state, instance_id, "code_fit")
    if any(r.get("code") == code and r.get("start") == start and r.get("end") == end
           for r in records):
        return {"note": False, "reason": "already checked"}
    if len(records) >= MAX_CHECKS_PER_ITEM:
        return {"note": False, "reason": "item check cap"}
    try:
        [answer] = assist.endpoint().decide(excerpt, [question(code, definition)])
    except Exception as exc:  # noqa: BLE001
        logger.info("code fit: no model answer: %s", exc)
        return {"note": False, "reason": "model error"}
    raw = float(answer.probabilities.get("yes", 0.0))
    entry = (load(config) or {}).get("questions", {}).get(QUESTION_ID) or {}
    p = calibrate_distribution({"yes": raw, "no": 1 - raw}, entry)["yes"]
    checked, noted = _noted_share(user_state)
    low = p < float(s["threshold"])
    # The share of notes counting this check: with max_rate 1.0 nothing is
    # ever held back, and the first misfit a coder makes is always shown.
    capped = low and noted / (checked + 1) >= float(s["max_rate"])
    note = bool(low and not capped)
    token = secrets.token_hex(8)
    log_exposure(user_state, instance_id, code, "code_fit", "after_answer",
                 shown=[code] if note else [], arm=assigned_arm(config, user_id, instance_id),
                 model=assist.model_version, calibration=str((load(config) or {}).get("fitted_at")),
                 code=code, start=start, end=end, p_fit=round(p, 4), noted=note,
                 capped=bool(capped) or None, token=token if note else None)
    if not note:
        return {"note": False, "reason": "capped" if capped else "fits", "record": True}
    return {"note": True, "record": True, "code": code, "token": token,
            "message": MESSAGE.format(code=code)}


CHOICES = ("keep", "recode", "revise")


def record_choice(user_state, instance_id: str, token: str, choice: str) -> bool:
    from potato.ai.exposure import exposures
    if choice not in CHOICES:
        raise ValueError(f"choice must be one of {', '.join(CHOICES)}")
    for record in exposures(user_state, instance_id, "code_fit"):
        if record.get("token") == token:
            record["choice"] = choice
            return True
    return False
