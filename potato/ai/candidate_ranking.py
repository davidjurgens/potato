"""
Candidate ranking for coreference, entity linking and ontology terms (AI
assistance wave 2, idea 9).

Three tasks ask the annotator to pick one of many candidates: the antecedent
of a mention, the knowledge-base entry a mention names, the ontology term that
fits. The decision model scores every candidate in one pass (a choice over the
candidates, with the item text and the marked mention as its input), and the
page uses the order:

* entity linking and the ontology picker list the search results in the
  model's order instead of the search's;
* coreference puts numbered chips (1, 2, 3) on the three most likely
  antecedents once the annotator selects a mention to start a chain.

The annotator still searches and picks; every candidate stays available::

    decision_assist:
      candidate_ranking:
        enabled: true
        kinds: [coreference, entity, ontology]
        chips: 3

**Position bias.** A model reading a list can favour its first or last
options. Every ranking asks twice, once in the order given and once reversed,
and averages the two, the way potato/position_bias.py checks judges.

**What the page may ask.** The route checks the lists it is sent against
what the server knows: a coreference mention and its candidates must be the
annotator's saved spans, earlier in the text, and their text is taken from the
item; an entity-linking mention must be a saved span; ontology terms must be
terms of the scheme's ontology file. A list whose texts are exactly a scheme's
labels is refused, which catches the obvious case and not a reworded one; the
exposure record is what protects an analysis. Entity-linking candidates come from a remote knowledge base the
server does not keep, so their texts are taken as sent.

It ranks and never thresholds, so it needs no calibration. Candidates beyond
the model's per-question limit (``max_candidates``, 52 for OpenJev) keep their
search order after the ranked ones. The usual exclusions apply, and each
ranking shown is recorded (``candidate_ranking``, before the answer) with the
candidates' ids in the order shown.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

KINDS = ("coreference", "entity", "ontology")
DEFAULTS = {"enabled": False, "kinds": list(KINDS), "chips": 3, "max_candidates": 52}
MAX_STATE_CHARS = 6000
#: Longest candidate id and text read from a request.
MAX_ID_CHARS = 200
MAX_TEXT_CHARS = 500
#: Each ranking is two model calls (both orders): at most one per
#: ``MIN_INTERVAL`` seconds per annotator, and ``MAX_PER_ITEM`` per item.
MIN_INTERVAL = 0.5
MAX_PER_ITEM = 100
_calls_lock = threading.Lock()
_last_call: Dict[str, float] = {}
_per_item: "OrderedDict[Tuple[str, str], int]" = OrderedDict()
_PER_ITEM_KEYS = 50000


def _allowed(user_id: str, instance_id: str) -> bool:
    """Whether this annotator may have another ranking now (and count it)."""
    import time
    now = time.monotonic()
    key = (str(user_id), str(instance_id))
    with _calls_lock:
        if now - _last_call.get(str(user_id), 0.0) < MIN_INTERVAL:
            return False
        if _per_item.get(key, 0) >= MAX_PER_ITEM:
            return False
        _last_call[str(user_id)] = now
        _per_item[key] = _per_item.get(key, 0) + 1
        _per_item.move_to_end(key)
        while len(_per_item) > _PER_ITEM_KEYS:
            _per_item.popitem(last=False)
    return True
QUESTIONS = {
    "coreference": "Which earlier mention does the marked mention [[{anchor}]] refer to?",
    "entity": "Which entry does the marked mention [[{anchor}]] refer to?",
    "ontology": "Which term best describes {target}?",
}
CACHE_SIZE = 512

_cache: "OrderedDict[tuple, List[str]]" = OrderedDict()
_cache_lock = threading.Lock()


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = ((config or {}).get("decision_assist") or {}).get("candidate_ranking") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = ((config or {}).get("decision_assist") or {}).get("candidate_ranking")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("decision_assist.candidate_ranking must be a mapping")
    kinds = raw.get("kinds", DEFAULTS["kinds"])
    if not isinstance(kinds, list) or not kinds or set(kinds) - set(KINDS):
        raise ValueError(f"decision_assist.candidate_ranking.kinds must list some of "
                         f"{', '.join(KINDS)}")
    for key, low in (("chips", 1), ("max_candidates", 2)):
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, int) or value < low:
            raise ValueError(f"decision_assist.candidate_ranking.{key} must be a whole number "
                             f"of at least {low}")


def marked_text(text: str, start: Optional[int], end: Optional[int]) -> str:
    """The item text with the mention at [start, end) wrapped in [[ ]]."""
    text = str(text or "")
    try:
        start, end = int(start), int(end)
    except (TypeError, ValueError):
        return text[:MAX_STATE_CHARS]
    if not 0 <= start < end <= len(text):
        return text[:MAX_STATE_CHARS]
    marked = f"{text[:start]}[[{text[start:end]}]]{text[end:]}"
    # Keep the mention inside the window the model reads.
    half = MAX_STATE_CHARS // 2
    lo = max(0, start - half)
    return marked[lo:lo + MAX_STATE_CHARS]


def _options(candidates: List[Dict[str, Any]]) -> Dict[str, str]:
    """``{option label: candidate id}``, labels made unique."""
    out: Dict[str, str] = {}
    for c in candidates:
        label = " ".join(str(c.get("text") or c.get("id")).split())[:200] or str(c["id"])
        if label in out:
            label = f"{label} ({c['id']})"
        out[label] = str(c["id"])
    return out


def rank(config: Dict[str, Any], assist, instance_id: str, kind: str, anchor: str,
         candidates: List[Dict[str, Any]], start=None, end=None,
         text: Optional[str] = None) -> List[str]:
    """Candidate ids, most likely first. Candidates past ``max_candidates``
    follow in the order given."""
    from potato.ai.decision_endpoint import DecisionQuestion
    s = settings(config)
    limit = min(int(s["max_candidates"]),
                int(getattr(assist.endpoint(), "max_options", None) or s["max_candidates"]))
    head, tail = candidates[:limit], candidates[limit:]
    options = _options(head)
    if len(options) < 2:
        return [str(c["id"]) for c in candidates]
    item_text = text if text is not None else assist._text(instance_id)
    state = marked_text(item_text, start, end)
    key = (str(instance_id), kind, anchor, start, end, tuple(options), assist.model_version)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return list(_cache[key])
    asked = anchor.strip() or "this text"
    wording = QUESTIONS[kind].format(anchor=anchor, target=f"[[{asked}]]" if anchor else asked)
    labels = list(options)
    totals = {label: 0.0 for label in labels}
    for order in (labels, labels[::-1]):
        question = DecisionQuestion(id=f"candidates:{kind}", kind="choice", text=wording,
                                    options=list(order))
        [answer] = assist.endpoint().decide(state, [question])
        for label in labels:
            totals[label] += float(answer.probabilities.get(label, 0.0)) / 2
    ranked = sorted(labels, key=lambda label: (-totals[label], labels.index(label)))
    result = [options[label] for label in ranked] + [str(c["id"]) for c in tail]
    with _cache_lock:
        _cache[key] = result
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return list(result)


def _offsets(value: Dict[str, Any]) -> Optional[Tuple[int, int]]:
    try:
        start, end = int(value.get("start")), int(value.get("end"))
    except (TypeError, ValueError, AttributeError):
        return None
    return (start, end) if 0 <= start < end else None


def _saved_spans(user_state, instance_id: str) -> set:
    try:
        spans = user_state.get_span_annotations(instance_id) or {}
    except Exception:  # noqa: BLE001
        return set()
    return {(span.get_start(), span.get_end()) for span in spans
            if hasattr(span, "get_start")}


def _names_labels(candidates: List[Dict[str, Any]], labels: set) -> bool:
    """Whether two candidates name different scheme labels, exactly or as a
    whole-word phrase inside their text ("negative review"): ranking those
    against the item would ask the model for the item's label."""
    # Words of any script (one per character where there are no spaces):
    # \w+ split Hindi labels at their vowel signs and read a Chinese
    # candidate as one word, so a label inside it was never found.
    from potato.server_utils.iaa.captions import word_list as tokens
    found = set()
    for c in candidates:
        text = " " + " ".join(tokens(str(c.get("text") or ""))) + " "
        hits = {label for label in labels
                if label and " " + " ".join(tokens(label)) + " " in text}
        if len(hits) == 1:
            found |= hits
        elif len(hits) > 1:
            return True
    return len(found) >= 2


def _scheme_labels(config: Dict[str, Any]) -> set:
    """The option names of every choice-like scheme in the study."""
    out = set()
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") not in (
                "radio", "select", "multiselect", "triage"):
            continue
        for label in scheme.get("labels") or []:
            name = label.get("name") if isinstance(label, dict) else label
            if name is not None:
                out.add(" ".join(str(name).lower().split()))
    return out


def verify(config: Dict[str, Any], user_state, instance_id: str, kind: str, anchor: str,
           candidates: List[Dict[str, Any]], start, end, scheme_name: str = "",
           text: Optional[str] = None):
    """``(anchor, candidates, start, end)`` with what the server knows put in
    place of what the page sent, or a string saying why the request is refused.

    The page's lists are free-form, so without this the ranking route would
    answer any question with any options: the item text as the anchor and a
    scheme's labels as the candidates gives the model's label for the item.
    """
    clean = [c for c in candidates if isinstance(c, dict) and str(c.get("id") or "")]
    if any(len(str(c["id"])) > MAX_ID_CHARS or len(str(c.get("text") or "")) > MAX_TEXT_CHARS
           for c in clean):
        return "a candidate is too long"
    if _names_labels(clean, _scheme_labels(config)):
        return "the candidates are a scheme's labels"
    if kind in ("coreference", "entity"):
        saved = _saved_spans(user_state, instance_id)
        span = _offsets({"start": start, "end": end})
        if span is None or span not in saved:
            return "the mention is not a saved span"
        item_text = text if text is not None else _item_text(instance_id)
        anchor = item_text[span[0]:span[1]]
        start, end = span
        if kind == "coreference":
            checked = []
            for c in clean:
                found = _offsets(c)
                if found is None or found not in saved or found[0] >= span[0]:
                    return "a candidate is not a saved earlier span"
                checked.append({"id": str(c["id"]), "text": item_text[found[0]:found[1]]})
            clean = checked
    elif kind == "ontology":
        scheme = next((x for x in config.get("annotation_schemes") or []
                       if isinstance(x, dict) and x.get("name") == scheme_name), None)
        source_cfg = (scheme or {}).get("label_source") or {}
        if not source_cfg:
            return "the scheme has no ontology"
        if source_cfg.get("service", "file") == "file":
            from potato.ontology.source import source_for_scheme
            source = source_for_scheme(scheme, config)
            checked = []
            for c in clean:
                term = source.get_term(str(c["id"]))
                if term is None:
                    return "a candidate is not a term of the scheme's ontology"
                label = term.get("label") or str(c["id"])
                checked.append({"id": str(c["id"]),
                                "text": f"{label}: {term['definition']}"
                                if term.get("definition") else label})
            clean = checked
        anchor = ""
        start = end = None
    return anchor, clean, start, end


def _item_text(instance_id: str) -> str:
    from potato.item_state_management import get_item_state_manager
    item = get_item_state_manager().get_item(str(instance_id))
    return str(item.get_text() or "") if item is not None else ""


def ranking(config: Dict[str, Any], user_state, user_id: str, instance_id: str, kind: str,
            anchor: str, candidates: List[Dict[str, Any]], assist, start=None,
            end=None, scheme_name: str = "") -> Dict[str, Any]:
    """``{order: [ids]}`` for the page; ``order`` is empty when off."""
    from potato.ai.exposure import exposures, log_exposure
    from potato.assist_holdout import assigned_arm, surface_on
    s = settings(config)
    if not s["enabled"] or assist is None or kind not in s["kinds"]:
        return {"order": []}
    if not surface_on(config, user_id, instance_id, "candidate_ranking"):
        return {"order": []}
    checked = verify(config, user_state, instance_id, kind, str(anchor or ""), candidates,
                     start, end, scheme_name, text=assist._text(instance_id))
    if isinstance(checked, str):
        return {"order": [], "reason": checked}
    anchor, clean, start, end = checked
    if len(clean) < 2:
        return {"order": []}
    if not _allowed(user_id, instance_id):
        return {"order": [], "reason": "throttled"}
    order = rank(config, assist, instance_id, kind, str(anchor or ""), clean, start, end)
    top = order[:int(s["chips"])]
    seen = any(r.get("kind") == kind and r.get("anchor_chars") == len(anchor or "")
               and r.get("top") == top for r in exposures(user_state, instance_id,
                                                          "candidate_ranking"))
    if not seen:
        log_exposure(user_state, instance_id, kind, "candidate_ranking", "before_answer",
                     shown=top, arm=assigned_arm(config, user_id, instance_id),
                     model=assist.model_version, kind=kind, top=top,
                     candidates=len(clean), anchor_chars=len(anchor or ""))
    return {"order": order, "chips": int(s["chips"]), "record": not seen}
