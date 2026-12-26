"""
Rationale and misclick check (AI assistance wave 2, idea 8).

A study that pairs a free-text "why?" box with a choice scheme can ask the
decision model to read the explanation the annotator is writing, as they write
it. A note appears beside the box only when the explanation contradicts the
chosen label: the calibrated model, given the explanation as its whole input,
is at least ``model_threshold`` sure of some other label and gives the chosen
one under ``label_threshold``. It never suggests a label when there is no
contradiction. The same check runs when the label changes, which catches a
click one row away from what the explanation says::

    decision_assist:
      rationale_check:
        enabled: true
        pairs:
          - {text: why, label: sentiment}
        model_threshold: 0.8
        label_threshold: 0.1
        min_chars: 20

Rules:

* The model reads the annotator's own words, not the item, so its answer says
  nothing about the item's label that the annotator did not write. It is
  still assistance, so the usual exclusions apply: no check on quality-control
  items, hold-out pairs, items blind for the labeling engine, or pairs whose
  arm does not include ``rationale_check``.
* The explanation goes to the decision model, so the model must run on this
  server (``assist_router.locality`` is ``local``): the server refuses to
  start otherwise.
* Off for a pair until the label scheme's calibration passes the gate. The
  calibration was fitted on items, not on explanations; it is the closest
  fitted thing there is, and the threshold is set high for that reason.
* It checks only against the annotator's saved answer, never a label the page
  merely sends, so it cannot be used to ask the model about labels before
  answering.
* It reads only the explanation the annotator has saved in the text scheme,
  never text the page merely sends: otherwise posting the item's own text as
  the "explanation" would ask the model for the item's label. The page asks
  again after each save, so the note follows the autosave. Each (item, saved
  label) gets at most ``MAX_CHECKS`` model calls.
* The first check for each (item, saved label) gets an exposure record
  (``rationale_check``) whatever it finds; when a note is shown, the record
  gains the label the explanation reads closer to and both probabilities. The
  explanation itself is saved as the annotation; it is not copied into the
  record.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

LABEL_TYPES = ("radio", "select", "likert")
TEXT_TYPES = ("text", "textbox")
DEFAULTS = {"enabled": False, "pairs": [], "model_threshold": 0.8, "label_threshold": 0.1,
            "min_chars": 20}
#: Shortest gap between two checks for one annotator, in seconds. The page
#: debounces at about 600 ms; this only stops a script asking in a loop.
MIN_INTERVAL = 0.25
#: Model calls per (item, saved label); an annotator revising an explanation
#: needs a few, not hundreds.
MAX_CHECKS = 12
MAX_CHARS = 4000
MESSAGE = "Your explanation reads closer to {label}."

_last_call: Dict[str, float] = {}
_last_lock = threading.Lock()


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("rationale_check") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def _schemes(config: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {s.get("name"): s for s in (config.get("annotation_schemes") or [])
            if isinstance(s, dict)}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("rationale_check")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.rationale_check must be a mapping")
    for key in ("model_threshold", "label_threshold"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f"decision_assist.rationale_check.{key} must be a number from 0 to 1")
    s = settings(config)
    if s["label_threshold"] >= s["model_threshold"]:
        raise ValueError("decision_assist.rationale_check.label_threshold must be below "
                         "model_threshold")
    chars = raw.get("min_chars", DEFAULTS["min_chars"])
    if isinstance(chars, bool) or not isinstance(chars, int) or chars < 1:
        raise ValueError("decision_assist.rationale_check.min_chars must be a whole number of "
                         "at least 1")
    pairs = raw.get("pairs")
    if not s["enabled"]:
        return
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("decision_assist.rationale_check.pairs must list at least one "
                         "{text: <textbox scheme>, label: <choice scheme>}")
    known = _schemes(config)
    for pair in pairs:
        if not isinstance(pair, dict) or set(pair) != {"text", "label"}:
            raise ValueError("each decision_assist.rationale_check.pairs entry must be "
                             "{text: <textbox scheme>, label: <choice scheme>}")
        text, label = known.get(pair["text"]), known.get(pair["label"])
        if text is None or text.get("annotation_type") not in TEXT_TYPES:
            raise ValueError(f"decision_assist.rationale_check: '{pair['text']}' must be a "
                             f"text scheme")
        if label is None or label.get("annotation_type") not in LABEL_TYPES:
            raise ValueError(f"decision_assist.rationale_check: '{pair['label']}' must be a "
                             f"{', '.join(LABEL_TYPES)} scheme")
    source = ((config.get("decision_assist") or {}).get("source") or {})
    from potato.ai.assist_router import locality
    from potato.ai.decision_assist import source_ai_config
    if locality(source.get("endpoint_type"), source_ai_config(source)) != "local":
        raise ValueError("decision_assist.rationale_check sends what annotators write to the "
                         "decision model, so the model must run on this server; "
                         "decision_assist.source is remote")


def pair_for(config: Dict[str, Any], text_scheme: str) -> Optional[Dict[str, str]]:
    for pair in settings(config)["pairs"] or []:
        if isinstance(pair, dict) and pair.get("text") == text_scheme:
            return pair
    return None


def page_pairs(config: Dict[str, Any], assist) -> List[Dict[str, str]]:
    """Pairs whose label scheme's calibration passes the gate (for the page)."""
    s = settings(config)
    if not s["enabled"] or assist is None:
        return []
    return [p for p in s["pairs"] or [] if isinstance(p, dict) and assist.ready(p["label"])]


def _throttled(user_id: str) -> bool:
    now = time.monotonic()
    with _last_lock:
        last = _last_call.get(user_id, 0.0)
        if now - last < MIN_INTERVAL:
            return True
        _last_call[user_id] = now
    return False


def saved_text(user_state, instance_id: str, text_scheme: str) -> Optional[str]:
    """The explanation saved in ``text_scheme`` for the item, stripped; None
    when there is none."""
    try:
        labels = user_state.get_label_annotations(instance_id) or {}
    except Exception:  # noqa: BLE001
        return None
    for label, value in labels.items():
        if getattr(label, "get_schema", lambda: None)() == text_scheme and isinstance(value, str):
            if value.strip():
                return value.strip()
    return None


#: An explanation made mostly of runs of ``COPY_NGRAM`` words taken from the
#: item (``COPY_SHARE`` of its words), or one that reproduces
#: ``ITEM_SHARE`` of the item, is the item rather than an explanation: the
#: model would be labelling the item. Quoting a phrase stays under both.
#: Paraphrase gets past this; the per-label cap bounds what that can learn.
COPY_NGRAM = 6
COPY_SHARE = 0.75
ITEM_SHARE = 0.5


def _words(text: str) -> List[str]:
    """Words of any script, one per character in Chinese, Japanese and Thai.
    ``\\w+`` read a Chinese explanation as a single word, so it never
    reached COPY_NGRAM words and a copied item passed."""
    from potato.server_utils.iaa.captions import word_list
    return word_list(text or "")


def copies_item(rationale: str, item_text: Optional[str]) -> bool:
    """Whether most of the explanation's words lie in runs copied from the item."""
    words, source = _words(rationale), _words(item_text or "")
    n = COPY_NGRAM
    if len(words) < n or len(source) < n:
        return False
    grams = {tuple(source[i:i + n]) for i in range(len(source) - n + 1)}
    mine = {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}
    covered = [False] * len(words)
    for i in range(len(words) - n + 1):
        if tuple(words[i:i + n]) in grams:
            for j in range(i, i + n):
                covered[j] = True
    reproduced = [False] * len(source)
    for i in range(len(source) - n + 1):
        if tuple(source[i:i + n]) in mine:
            for j in range(i, i + n):
                reproduced[j] = True
    return (sum(covered) / len(words) >= COPY_SHARE
            or sum(reproduced) / len(source) >= ITEM_SHARE)


def _item_text(instance_id: str) -> Optional[str]:
    try:
        from potato.item_state_management import get_item_state_manager
        item = get_item_state_manager().get_item(str(instance_id))
        return item.get_text() if item is not None else None
    except Exception:  # noqa: BLE001 - no item store (tests, CLI)
        return None


def contradiction(probabilities: Dict[str, float], label: str, model_threshold: float,
                  label_threshold: float) -> Optional[Tuple[str, float, float]]:
    """(closer label, its p, the chosen label's p) when the explanation
    contradicts ``label``; None otherwise."""
    if not probabilities or label not in probabilities:
        return None
    top = max(probabilities, key=probabilities.get)
    if top == label:
        return None
    p_top, p_label = float(probabilities[top]), float(probabilities.get(label, 0.0))
    if p_top >= model_threshold and p_label < label_threshold:
        return top, p_top, p_label
    return None


def check(config: Dict[str, Any], user_state, user_id: str, instance_id: str,
          text_scheme: str, label: str, rationale: str, assist) -> Dict[str, Any]:
    """``{note: false}`` or ``{note: true, message, closer_to}``.

    ``reason`` is for the server log; the route drops it.
    """
    from potato.ai.exposure import exposures, log_exposure
    from potato.assist_holdout import assigned_arm, surface_on
    s = settings(config)
    if not s["enabled"] or assist is None:
        return {"note": False, "reason": "off"}
    pair = pair_for(config, text_scheme)
    if pair is None:
        return {"note": False, "reason": "no such pair"}
    if not surface_on(config, user_id, instance_id, "rationale_check"):
        return {"note": False, "reason": "not in this arm"}
    if not assist.ready(pair["label"]):
        return {"note": False, "reason": "calibration gate"}
    text = (rationale or "").strip()
    if len(text) < int(s["min_chars"]):
        return {"note": False, "reason": "too short"}
    questions = assist.questions(pair["label"])
    if len(questions) != 1 or questions[0].kind not in ("choice", "score"):
        return {"note": False, "reason": "not a single question"}
    label = str(label or "").strip()
    if label not in questions[0].options:
        return {"note": False, "reason": "no label chosen"}
    # Only against the annotator's saved answer: a label the page merely
    # sends would let the box ask the model about labels nobody chose,
    # before answering.
    from potato.ai.second_look import saved_answer
    scheme = assist.scheme(pair["label"]) if hasattr(assist, "scheme") else None
    if scheme is None or saved_answer(user_state, instance_id, scheme) != label:
        return {"note": False, "reason": "label not saved"}
    if saved_text(user_state, instance_id, text_scheme) != text:
        return {"note": False, "reason": "explanation not saved"}
    if copies_item(text, _item_text(instance_id)):
        return {"note": False, "reason": "explanation copies the item"}
    record = next((r for r in exposures(user_state, instance_id, "rationale_check")
                   if r.get("label") == label), None)
    if record is not None and int(record.get("checks", 0)) >= MAX_CHECKS:
        return {"note": False, "reason": "check limit"}
    if _throttled(str(user_id)):
        return {"note": False, "reason": "throttled"}
    try:
        answers = assist.endpoint().decide(text[:MAX_CHARS], questions)
    except Exception as exc:  # noqa: BLE001 - no note rather than an error
        logger.info("rationale check: no model answer: %s", exc)
        return {"note": False, "reason": "model error"}
    probabilities = answers[0].probabilities if answers else {}
    hit = contradiction(probabilities, label, float(s["model_threshold"]),
                        float(s["label_threshold"]))
    # One record per (item, saved label), written at the first check whatever
    # it finds, and marked when a note is first shown for that label. It
    # counts the checks, which the cap above reads.
    if record is None:
        record = log_exposure(user_state, instance_id, pair["label"], "rationale_check",
                              "after_answer", shown=[],
                              arm=assigned_arm(config, user_id, instance_id),
                              model=assist.model_version, calibration=assist.calibration_hash,
                              scheme=pair["label"], text_scheme=text_scheme, label=label,
                              noted=False, rationale_chars=len(text), checks=0)
    record["checks"] = int(record.get("checks", 0)) + 1
    changed = True
    if hit is None:
        return {"note": False, "reason": "agrees", "record": changed}
    closer, p_closer, p_label = hit
    if not record.get("noted"):
        record.update({"noted": True, "closer_to": closer, "closer_p": round(p_closer, 4),
                       "label_p": round(p_label, 4), "rationale_chars": len(text)})
        changed = True
    return {"note": True, "closer_to": closer, "record": changed,
            "message": MESSAGE.format(label=closer)}
