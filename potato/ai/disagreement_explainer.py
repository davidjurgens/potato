"""
Disagreement explainer for adjudicators (AI assistance wave 3, idea 15).

On an item annotators disagree about, the adjudication page shows what the
study's decision model makes of it:

* its distribution over the scheme's labels;
* the sentences whose removal moves that distribution most (occlusion: the
  model answers once per sentence left out, in one batch), each with the label
  it pulls toward;
* a tag. **Likely guideline gap**: the calibrated model is confident and
  people split, so the guidelines probably leave the case open. **Genuinely
  ambiguous**: the model is unsure as well, so keep the disagreement as a soft
  label rather than forcing one answer (Plank 2022, human label variation).

::

    decision_assist:
      disagreement_explainer:
        enabled: true
        confident: 0.8      # model top probability for "likely guideline gap"
        unsure: 0.6         # below this, "genuinely ambiguous"
        top: 3              # sentences shown
        max_sentences: 40

Only adjudicators see it, and only after the labels exist, so no annotator's
answer is anchored by it. The tags need a calibration that passes the
``decision_assist`` gate; without one the distribution and sentences are shown
with a note that the model is uncalibrated, and no tag. When the study shows
item text only as an image (``text_as_image``), the sentences are left out.
"""

from __future__ import annotations

import logging
import math
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "confident": 0.8, "unsure": 0.6, "top": 3, "max_sentences": 40}
TAGS = {"gap": "likely guideline gap", "ambiguous": "genuinely ambiguous"}
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|\n{2,}")
CACHE_SIZE = 256

_cache: "OrderedDict[tuple, Dict[str, Any]]" = OrderedDict()
_cache_lock = threading.Lock()


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("disagreement_explainer") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("disagreement_explainer")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.disagreement_explainer must be a mapping")
    for key in ("confident", "unsure"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 1:
            raise ValueError(f"decision_assist.disagreement_explainer.{key} must be a number "
                             f"from 0 to 1")
    s = settings(config)
    if s["unsure"] > s["confident"]:
        raise ValueError("decision_assist.disagreement_explainer.unsure must not be above "
                         "confident")
    for key in ("top", "max_sentences"):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"decision_assist.disagreement_explainer.{key} must be a whole "
                             f"number of at least 1")


def sentences(text: str) -> List[str]:
    """The item's sentences: split after . ! ? before a capital, and on blank lines."""
    parts = [p.strip() for p in SENTENCE.split(str(text or ""))]
    return [p for p in parts if p]


def total_variation(p: Dict[str, float], q: Dict[str, float]) -> float:
    keys = set(p) | set(q)
    return 0.5 * sum(abs(float(p.get(k, 0.0)) - float(q.get(k, 0.0))) for k in keys)


def tag(distribution: Dict[str, float], human_labels: List[str], confident: float,
        unsure: float) -> Optional[str]:
    """``gap``, ``ambiguous`` or None (people agree, or the model sits between)."""
    if len(set(human_labels)) < 2 or not distribution:
        return None
    top = max(distribution.values())
    if top >= confident:
        return "gap"
    if top < unsure:
        return "ambiguous"
    return None


def occlusion(assist, scheme: Dict[str, Any], text: str, base: Dict[str, float],
              max_sentences: int) -> List[Dict[str, Any]]:
    """For each sentence, how far leaving it out moves the distribution and
    toward which label the sentence pulls (the label that loses most without
    it), largest first."""
    from potato.ai.decision_assist import answer_distribution
    parts = sentences(text)[:max_sentences]
    if len(parts) < 2:
        return []
    variants = [" ".join(parts[:i] + parts[i + 1:]) for i in range(len(parts))]
    questions = assist.questions(scheme["name"])
    batches = assist.endpoint().decide_batch(variants, questions)
    out = []
    for i, answers in enumerate(batches):
        without = answer_distribution({a.id: a for a in answers}, scheme)
        drop = {k: float(base.get(k, 0.0)) - float(without.get(k, 0.0)) for k in base}
        supports = max(drop, key=drop.get) if drop else None
        out.append({"index": i, "sentence": parts[i],
                    "shift": round(total_variation(base, without), 4),
                    "supports": supports if supports and drop[supports] > 0 else None})
    out.sort(key=lambda r: (-r["shift"], r["index"]))
    return out


def explain(config: Dict[str, Any], assist, instance_id: str, scheme_name: str,
            human_labels: List[str], hide_text: bool = False) -> Dict[str, Any]:
    """The explainer's view of one disputed item, for the adjudication page."""
    from potato.ai.decision_assist import answer_distribution
    s = settings(config)
    if not s["enabled"] or assist is None:
        return {"enabled": False}
    scheme = assist.scheme(scheme_name)
    questions = assist.questions(scheme_name) if scheme else []
    if not scheme or len(questions) != 1 or questions[0].kind not in ("choice", "score"):
        return {"enabled": True, "error": f"the decision model cannot explain scheme "
                                          f"'{scheme_name}' (one-of-N schemes only)"}
    key = (str(instance_id), scheme_name, assist.model_version, assist.calibration_hash,
           hide_text)
    with _cache_lock:
        cached = _cache.get(key)
    if cached is None:
        text = assist._text(instance_id)
        base = answer_distribution(assist.predict(instance_id, scheme_name), scheme)
        ranked = [] if hide_text else occlusion(assist, scheme, text, base,
                                                int(s["max_sentences"]))
        cached = {"distribution": {k: round(v, 4) for k, v in base.items()},
                  "sentences": [r for r in ranked if r["shift"] > 0][:int(s["top"])]}
        with _cache_lock:
            _cache[key] = cached
            while len(_cache) > CACHE_SIZE:
                _cache.popitem(last=False)
    calibrated = assist.ready(scheme_name)
    result = {"enabled": True, "scheme": scheme_name, "model": assist.model_version,
              "calibrated": calibrated, **cached}
    if calibrated:
        found = tag(cached["distribution"], human_labels, float(s["confident"]),
                    float(s["unsure"]))
        result["tag"] = found
        result["tag_label"] = TAGS.get(found) if found else None
    else:
        result["tag"] = None
        result["note"] = ("The model is not calibrated for this scheme yet, so its "
                          "probabilities are not tagged.")
    if hide_text:
        result["note"] = (result.get("note", "") + " Sentences are not shown: the study "
                          "shows item text only as an image.").strip()
    return result


def entropy_bits(distribution: Dict[str, float]) -> float:
    return -sum(p * math.log2(p) for p in distribution.values() if p > 0)
