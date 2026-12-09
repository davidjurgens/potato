"""
Where to look in long documents (AI assistance wave 3, idea 14).

For a long item, the decision model reads each paragraph on its own and
answers the scheme's question about it. The paragraphs whose answer is most
decisive (lowest entropy) are where the evidence probably is, and the page
marks the ``top`` of them in a strip beside the text, and a meter shows how much of the document the
annotator has scrolled through::

    decision_assist:
      where_to_look:
        enabled: true
        schemes: [stance]
        top: 3
        min_paragraphs: 4

It marks places, not answers (rule R4 of plans/ai-assistance-ideas.md), and it
ranks rather than thresholds: the marked paragraphs are the model's top
``top`` whatever their probabilities, so it needs no calibration. That is also
its weakness: an unmarked paragraph may hold the evidence. The meter and an
arm without the strip (``assist_experiment``, surface ``where_to_look``) are
how a study checks whether annotators stop reading unmarked text.

Paragraphs are split on blank lines in the item's text. Items with fewer than
``min_paragraphs`` get no strip. The usual exclusions apply (quality-control
items, hold-out pairs, items blind for the labeling engine, arms without the
surface). Every strip shown is recorded (``where_to_look``, before the answer)
with the marked paragraph numbers and, once the annotator saves, the share of
the document they scrolled through.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "schemes": [], "top": 3, "min_paragraphs": 4}
SNIPPET_CHARS = 60
MAX_PARAGRAPHS = 200
CACHE_SIZE = 512
QUESTION = ("Does this passage contain evidence that helps answer the following question? "
            "{question}")

_cache: "OrderedDict[tuple, List[int]]" = OrderedDict()
_cache_lock = threading.Lock()


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("where_to_look") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("where_to_look")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.where_to_look must be a mapping")
    for key, low in (("top", 1), ("min_paragraphs", 2)):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, int) or value < low:
            raise ValueError(f"decision_assist.where_to_look.{key} must be a whole number of "
                             f"at least {low}")
    if not raw.get("enabled"):
        return
    schemes = raw.get("schemes")
    known = {s.get("name") for s in config.get("annotation_schemes") or [] if isinstance(s, dict)}
    if not isinstance(schemes, list) or not schemes:
        raise ValueError("decision_assist.where_to_look.schemes must list the schemes whose "
                         "question the paragraphs are scored against")
    for name in schemes:
        if name not in known:
            raise ValueError(f"decision_assist.where_to_look.schemes names '{name}', which is "
                             f"not an annotation scheme")


def paragraphs(text: str) -> List[str]:
    """The item's paragraphs: blocks separated by a blank line."""
    parts = [p.strip() for p in re.split(r"\n\s*\n", str(text or ""))]
    return [p for p in parts if p][:MAX_PARAGRAPHS]


def snippet(paragraph: str, end: bool = False) -> str:
    """The paragraph's opening (or closing) words, whitespace collapsed, for
    the page to find the paragraph in the rendered text."""
    flat = re.sub(r"\s+", " ", paragraph).strip()
    return flat[-SNIPPET_CHARS:] if end else flat[:SNIPPET_CHARS]


def _question(config: Dict[str, Any], scheme_name: str):
    from potato.ai.decision_endpoint import DecisionQuestion
    scheme = next((s for s in config.get("annotation_schemes") or []
                   if isinstance(s, dict) and s.get("name") == scheme_name), {})
    asked = str(scheme.get("description") or scheme_name)
    return DecisionQuestion(id=f"where_to_look:{scheme_name}", kind="noul",
                            text=QUESTION.format(question=asked))


def decisiveness(probabilities: Dict[str, float]) -> float:
    """1 - normalized entropy: 1 when one option has all the probability,
    0 when it is spread evenly."""
    import math
    values = [max(float(v), 0.0) for v in probabilities.values()]
    total = sum(values)
    if len(values) < 2 or total <= 0:
        return 0.0
    entropy = -sum((v / total) * math.log(v / total) for v in values if v > 0)
    return 1.0 - entropy / math.log(len(values))


def paragraph_scores(config: Dict[str, Any], assist, scheme_name: str,
                     parts: List[str]) -> List[float]:
    """How much each paragraph, read alone, settles the scheme's question.

    For a scheme the model answers as one question (radio, select, likert,
    slider, triage), the model answers that question about each paragraph and
    the score is how decisive the answer is. A paragraph that points clearly
    at any answer, including a neutral one, is where to look. Asking "does
    this hold evidence?" as a yes-or-no question was tried first and tracked
    first-person wording rather than evidence. Other schemes fall back to it.
    """
    questions = assist.questions(scheme_name) if hasattr(assist, "questions") else []
    if len(questions) == 1 and questions[0].kind in ("choice", "score"):
        batches = assist.endpoint().decide_batch(parts, questions)
        return [decisiveness(b[0].probabilities) if b else 0.0 for b in batches]
    batches = assist.endpoint().decide_batch(parts, [_question(config, scheme_name)])
    return [float(b[0].probabilities.get("yes", 0.0)) if b else 0.0 for b in batches]


def rank(config: Dict[str, Any], assist, instance_id: str, scheme_name: str,
         text: Optional[str] = None) -> List[int]:
    """Paragraph indices, most likely to hold evidence first ([] when the
    item is too short). Cached per item, scheme and model."""
    key = (str(instance_id), scheme_name, assist.model_version)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return list(_cache[key])
    parts = paragraphs(text if text is not None else assist._text(instance_id))
    if len(parts) < int(settings(config)["min_paragraphs"]):
        order: List[int] = []
    else:
        scores = paragraph_scores(config, assist, scheme_name, parts)
        order = sorted(range(len(parts)), key=lambda i: (-scores[i], i))
    with _cache_lock:
        _cache[key] = order
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return list(order)


def strip(config: Dict[str, Any], user_state, user_id: str, instance_id: str, scheme_name: str,
          assist) -> Dict[str, Any]:
    """``{marks: [{index, snippet}], paragraphs: n}`` for the page, recorded
    the first time it is shown. ``marks`` is empty when nothing is shown."""
    from potato.ai.exposure import exposures, log_exposure
    from potato.assist_holdout import assigned_arm, surface_on
    s = settings(config)
    if not s["enabled"] or assist is None or scheme_name not in (s["schemes"] or []):
        return {"marks": []}
    if not surface_on(config, user_id, instance_id, "where_to_look"):
        return {"marks": []}
    text = assist._text(instance_id)
    parts = paragraphs(text)
    order = rank(config, assist, instance_id, scheme_name, text)
    marked = sorted(order[:int(s["top"])])
    if not marked:
        return {"marks": []}
    already = [r for r in exposures(user_state, instance_id, "where_to_look")
               if r.get("scheme") == scheme_name]
    if not already:
        log_exposure(user_state, instance_id, scheme_name, "where_to_look", "before_answer",
                     shown=marked, arm=assigned_arm(config, user_id, instance_id),
                     model=assist.model_version, scheme=scheme_name, marked=marked,
                     paragraphs=len(parts))
    return {"marks": [{"index": i, "snippet": snippet(parts[i]), "end": snippet(parts[i], end=True)}
                      for i in marked],
            "paragraphs": len(parts), "record": not already}


def record_coverage(user_state, instance_id: str, scheme_name: str, coverage: float) -> bool:
    """Keep the largest share of the document scrolled through on the record."""
    from potato.ai.exposure import exposures
    try:
        value = max(0.0, min(1.0, float(coverage)))
    except (TypeError, ValueError):
        return False
    for record in exposures(user_state, instance_id, "where_to_look"):
        if record.get("scheme") == scheme_name:
            record["coverage"] = round(max(value, float(record.get("coverage") or 0.0)), 3)
            return True
    return False
