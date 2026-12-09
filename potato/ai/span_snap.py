"""
Span boundary snapping (AI assistance wave 3, idea 16).

When an annotator releases a drag over text, an edge that lands within one or
two tokens of a likely span boundary snaps to it. The page marks the span
"snapped", offers Undo, and holding Alt while dragging skips snapping. Only
edges move; the label is never touched::

    span_snapping:
      enabled: true
      schemes: [entities]        # span schemes
      threshold: 0.8             # how likely a boundary must be
      max_tokens: 2              # how far an edge may move, in tokens

**The model** is the newest successful ``hf-token-classification`` training
run for the scheme (see Model Training). It tags every token B, I or O per
label; from those probabilities each token gets the chance that a span starts
on it (any B tag) and that a span ends on it (inside a span, and the next
token is not inside the same span). Token-classifier probabilities are not
calibrated, which is why a snap is always shown and can be undone, and why
snapping should be compared with an arm that does not snap (surface
``span_snapping``): systematic boundary bias shows up as a drop in
exact-match span F1 against adjudication.

Each item's record counts the snaps and the undos.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": False, "schemes": [], "threshold": 0.8, "max_tokens": 2}
TRAINER = "hf-token-classification"
CACHE_SIZE = 256

Token = Tuple[int, int, float, float]        # start, end, p(start here), p(end here)

_cache: "OrderedDict[tuple, List[Token]]" = OrderedDict()
_models: Dict[str, Any] = {}
_lock = threading.Lock()


def settings(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = (config or {}).get("span_snapping") or {}
    return {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}


def validate(config: Dict[str, Any]) -> None:
    raw = (config or {}).get("span_snapping")
    if raw is None:
        return
    if not isinstance(raw, dict):
        raise ValueError("span_snapping must be a mapping")
    t = raw.get("threshold", DEFAULTS["threshold"])
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 < t <= 1:
        raise ValueError("span_snapping.threshold must be a number above 0 and at most 1")
    m = raw.get("max_tokens", DEFAULTS["max_tokens"])
    if isinstance(m, bool) or not isinstance(m, int) or not 1 <= m <= 5:
        raise ValueError("span_snapping.max_tokens must be a whole number from 1 to 5")
    if not raw.get("enabled"):
        return
    known = {s.get("name"): s for s in config.get("annotation_schemes") or []
             if isinstance(s, dict)}
    schemes = raw.get("schemes")
    if not isinstance(schemes, list) or not schemes:
        raise ValueError("span_snapping.schemes must list span schemes")
    for name in schemes:
        if (known.get(name) or {}).get("annotation_type") != "span":
            raise ValueError(f"span_snapping.schemes: '{name}' is not a span scheme")


# -- boundaries -------------------------------------------------------------------------

def boundary_probabilities(offsets: Sequence[Tuple[int, int]],
                           probs: Sequence[Dict[str, float]]) -> List[Token]:
    """Per token: p(a span starts here) and p(a span ends here), from BIO
    tag probabilities (``{"O": p, "B-PER": p, "I-PER": p, ...}``)."""
    out: List[Token] = []
    inside = [sum(v for k, v in p.items() if k[:2] in ("B-", "I-")) for p in probs]
    for n, ((a, b), p) in enumerate(zip(offsets, probs)):
        p_start = sum(v for k, v in p.items() if k.startswith("B-"))
        p_next_i = (sum(v for k, v in probs[n + 1].items() if k.startswith("I-"))
                    if n + 1 < len(probs) else 0.0)
        out.append((int(a), int(b), round(p_start, 4), round(inside[n] * (1 - p_next_i), 4)))
    return out


def _token_at(tokens: List[Token], position: int, edge: str) -> Optional[int]:
    """The token an edge falls in (or the nearest one)."""
    if not tokens:
        return None
    best, distance = None, None
    for n, (a, b, _ps, _pe) in enumerate(tokens):
        if a <= position < b or (edge == "end" and a < position <= b):
            return n
        d = min(abs(position - a), abs(position - b))
        if distance is None or d < distance:
            best, distance = n, d
    return best


def snap(start: int, end: int, tokens: List[Token], threshold: float,
         max_tokens: int) -> Dict[str, Any]:
    """Move each edge to the nearest likely boundary within ``max_tokens``
    tokens; an edge with none nearby stays where it was."""
    result = {"start": int(start), "end": int(end), "snapped": False}
    if not tokens or end <= start:
        return result
    i = _token_at(tokens, start, "start")
    j = _token_at(tokens, end, "end")
    if i is None or j is None:
        return result

    def nearest(center: int, column: int) -> Optional[int]:
        best = None
        for k in range(max(0, center - max_tokens), min(len(tokens), center + max_tokens + 1)):
            if tokens[k][column] >= threshold:
                key = (abs(k - center), -tokens[k][column])
                if best is None or key < best[0]:
                    best = (key, k)
        return best[1] if best else None

    k_start = nearest(i, 2)
    k_end = nearest(j, 3)
    new_start = tokens[k_start][0] if k_start is not None else start
    new_end = tokens[k_end][1] if k_end is not None else end
    if new_end <= new_start:            # snapping must never empty or invert a span
        return result
    result.update(start=new_start, end=new_end,
                  snapped=(new_start, new_end) != (int(start), int(end)))
    return result


# -- the model -----------------------------------------------------------------------------

def _latest_run(config: Dict[str, Any], scheme: str):
    from potato.training import store
    return store.latest_run(config, TRAINER, scheme)


def model_tokens(config: Dict[str, Any], scheme: str, text: str) -> List[Token]:
    """Boundary probabilities for ``text`` from the scheme's newest token
    classifier; [] when there is none."""
    run = _latest_run(config, scheme)
    if run is None or not run.artifact_dir:
        return []
    key = (run.run_id, hash(text))
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    offsets, probs = _predict(run.artifact_dir, text)
    tokens = boundary_probabilities(offsets, probs)
    with _lock:
        _cache[key] = tokens
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return tokens


def _predict(artifact_dir: str, text: str):
    """Token offsets and per-token tag probabilities, as the trainer computes
    them (potato/training/trainers/hf_token_classification.py)."""
    import torch
    from transformers import AutoModelForTokenClassification, AutoTokenizer
    from potato.training.trainers import _hf_common as hf
    from potato.training.trainers.hf_token_classification import HFTokenClassificationTrainer
    with _lock:
        loaded = _models.get(artifact_dir)
    if loaded is None:
        import os
        card = hf.read_card(artifact_dir)
        trainer = HFTokenClassificationTrainer()
        tokenizer = AutoTokenizer.from_pretrained(os.path.join(artifact_dir, hf.MODEL_DIR))
        model = hf.load_pretrained(AutoModelForTokenClassification, artifact_dir, card, "cpu",
                                   **trainer._head_kwargs(card["tags"]))
        loaded = (trainer, tokenizer, model, card)
        with _lock:
            _models[artifact_dir] = loaded
    trainer, tokenizer, model, card = loaded
    params = {"max_length": card.get("max_length", 256), "stride": card.get("stride", 64)}
    tags = card["tags"]
    summed: Dict[Tuple[int, int], List[float]] = {}
    counts: Dict[Tuple[int, int], int] = {}
    for window in trainer._windows(tokenizer, text, params):
        ids = torch.tensor([window["input_ids"]])
        with torch.inference_mode():
            p = torch.softmax(model(input_ids=ids).logits.float()[0], dim=-1).tolist()
        for offset, special, row in zip(window["offsets"], window["special"], p):
            if special or offset[0] == offset[1]:
                continue
            summed[offset] = [a + b for a, b in zip(summed[offset], row)] \
                if offset in summed else list(row)
            counts[offset] = counts.get(offset, 0) + 1
    order = sorted(summed)
    probs = [{tag: summed[o][k] / counts[o] for k, tag in enumerate(tags)} for o in order]
    return order, probs


def suggest(config: Dict[str, Any], user_state, user_id: str, instance_id: str,
            scheme: str, start: int, end: int, text: str,
            tokens_for: Optional[Callable[[str], List[Token]]] = None) -> Dict[str, Any]:
    """The snapped edges for a drawn span, and a record of the snap."""
    from potato.ai.exposure import exposures, log_exposure
    from potato.assist_holdout import assigned_arm, surface_on
    s = settings(config)
    plain = {"start": int(start), "end": int(end), "snapped": False}
    if not s["enabled"] or scheme not in (s["schemes"] or []):
        return plain
    if not surface_on(config, user_id, instance_id, "span_snapping"):
        return plain
    tokens = (tokens_for or (lambda t: model_tokens(config, scheme, t)))(text)
    result = snap(int(start), int(end), tokens, float(s["threshold"]), int(s["max_tokens"]))
    if result["snapped"]:
        record = next((r for r in exposures(user_state, instance_id, "span_snapping")
                       if r.get("scheme") == scheme), None)
        if record is None:
            log_exposure(user_state, instance_id, scheme, "span_snapping", "before_answer",
                         arm=assigned_arm(config, user_id, instance_id), scheme=scheme,
                         snaps=1, undos=0)
        else:
            record["snaps"] = int(record.get("snaps", 0)) + 1
        result["record"] = True
    return result


def record_undo(user_state, instance_id: str, scheme: str) -> bool:
    from potato.ai.exposure import exposures
    for record in exposures(user_state, instance_id, "span_snapping"):
        if record.get("scheme") == scheme:
            record["undos"] = int(record.get("undos", 0)) + 1
            return True
    return False
