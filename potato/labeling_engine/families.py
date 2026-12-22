"""
What "the machine got it right" means, per kind of annotation.

The contracts are written once, against a family's ``correct(pred, human)``
and ``class_of(pred)``. A family turns two values of one annotation type into
a loss in [0, 1] and calls the prediction correct when the loss is at most the
contract's ``tolerance``:

========== ====================================================== ==========
family     loss                                                   tolerance
========== ====================================================== ==========
trace      share of commonly marked steps labeled differently     0
spatial    1 - mean 3D IoU over matched objects                   0.5
segments   1 - mean temporal IoU (temporal_grounding, tiered)     0.5
nominal    0 if the same label, else 1                            0
ordinal    |a - b| / (number of scale points - 1)                 0
continuous |a - b| / (max - min)                                  0.05
multilabel 1 - Jaccard overlap of the label sets                  0
span       1 - exact-match span F1 (same start, end, label and    0
           display field; both empty counts as agreeing)
geometry   1 - mean IoU over matched shapes, unmatched counting 0 0.5
           (``annotation_values.distance``, the IAA definition)
temporal   the same, over time segments                           0.5
========== ====================================================== ==========

Geometry and temporal reuse the agreement code the IAA report uses, so a
machine is judged against a person exactly as two people are judged against
each other. Types with no family here (free text, and the
pairwise and composite types) are reported as unsupported rather than
guessed at.
"""

from __future__ import annotations

import json
import math
import numbers
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from potato.server_utils.annotation_values import (
    distance, geometry_objects, selected_labels, temporal_segments)

from .schemes import SchemeSpec, normalize_label

ALL = "*"

#: Keys a prediction has used for its confidence (as model_review reads them).
CONFIDENCE_KEYS = ("confidence", "score", "probability", "prob")


def _conf(value: Any) -> Optional[float]:
    """A confidence in [0, 1] as a float, or None (NaN, a bool, text, or a
    number outside 0-1 is not a confidence)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    # numbers.Real, not (int, float): a Hugging Face pipeline's score is a
    # numpy float32, and was dropped.
    if not isinstance(value, numbers.Real):
        return None
    value = float(value)
    return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None


def _conf_of(node: Any) -> Optional[float]:
    if isinstance(node, dict):
        for key in CONFIDENCE_KEYS:
            c = _conf(node.get(key))
            if c is not None:
                return c
    return None


@dataclass
class Predicted:
    """A model's answer for one item and scheme, read into the family's value.

    ``value`` is what ``loss`` and ``correct`` compare, exactly as a person's
    answer is compared (``human_value``). ``confidence`` is the item's score:
    the chosen label's probability, or the lowest object score.
    ``object_confidences`` gives each object's score, in the order of
    ``value``, for geometry, time and 3D families (None where an object has
    none). ``class_probs`` is the label distribution when the model gave one.
    """
    value: Any
    confidence: Optional[float] = None
    object_confidences: List[Optional[float]] = field(default_factory=list)
    class_probs: Dict[str, float] = field(default_factory=dict)
    #: Why ``value`` is None, when the family can say which part failed.
    problem: Optional[str] = None


class Family:
    kind = ""
    default_tolerance = 0.0
    per_class_ok = True

    def __init__(self, scheme: SchemeSpec, tolerance: Optional[float] = None):
        self.scheme = scheme
        self.tolerance = self.default_tolerance if tolerance is None else float(tolerance)

    def human_value(self, stored: Any) -> Any:
        """A person's answer, from the user state's stored value for the scheme."""
        raise NotImplementedError

    def loss(self, pred: Any, human: Any) -> float:
        raise NotImplementedError

    def correct(self, pred: Any, human: Any) -> bool:
        if pred is None or human is None:
            return False
        return self.loss(pred, human) <= self.tolerance + 1e-12

    def coerce(self, value: Any) -> Tuple[Any, Optional[str]]:
        """A machine answer as a valid value for the scheme, or ``(None, why)``.

        The runner applies it to every source. An answer that is not a
        value the scheme can hold (a label not in the list, a stale class
        name in a precomputed column) is never accepted, whatever the
        contract says about the rest: the contract only sees it if a person
        happens to label that item."""
        return value, None

    def class_of(self, pred: Any) -> str:
        """The class a per-class contract groups this prediction under."""
        return ALL

    def to_page(self, value: Any) -> Any:
        """A machine answer in the shape the annotation page prefills for a
        verify request, or None when the page cannot show it (the request is
        then recorded blind: the person never saw the answer)."""
        return None

    def classes(self) -> List[str]:
        return [ALL]

    def from_payload(self, payload: Any) -> Predicted:
        """A model's prediction payload (an item's ``predictions`` entry, an
        engine or training output) as a :class:`Predicted`. The value goes
        through ``human_value``, the reader a person's answer goes through,
        so model and person are compared on equal terms."""
        value = self.human_value(payload) if payload is not None else None
        return Predicted(value, _conf_of(payload))

    def _objects(self, payload: Any) -> Predicted:
        """For the object families: each object's own score, in value order,
        and the item's confidence as the lowest of them."""
        value = self.human_value(payload) if payload is not None else None
        raw = payload.get("objects", payload.get("segments", payload.get("annotations", payload))) \
            if isinstance(payload, dict) else payload
        if isinstance(raw, str):
            from potato.server_utils.annotation_values import _parse_blob
            raw = _parse_blob(raw)
        raw = raw if isinstance(raw, list) else []
        confs = [_conf_of(o) for o in raw]
        n = len(value) if isinstance(value, list) else 0
        confs = confs[:n] + [None] * max(0, n - len(confs)) if len(confs) == n else [None] * n
        known = [c for c in confs if c is not None]
        return Predicted(value, min(known) if known else _conf_of(payload), confs)


class Nominal(Family):
    kind = "nominal"

    def human_value(self, stored):
        chosen = [x for x in selected_labels(stored) if x != "free_response"]
        if not chosen:
            return None
        return normalize_label(chosen[0], self.scheme.labels) or chosen[0]

    def loss(self, pred, human):
        return 0.0 if str(pred) == str(human) else 1.0

    def coerce(self, value):
        if not self.scheme.labels:
            return value, None
        label = normalize_label(value, self.scheme.labels)
        if label is None:
            return None, f"{value!r} is not one of {list(self.scheme.labels)}"
        return label, None

    def class_of(self, pred):
        return str(pred)

    def classes(self):
        return list(self.scheme.labels)

    def to_page(self, value):
        return value

    def from_payload(self, payload):
        """A label (``"positive"``, or a number: 3.0 reads as "3"), a one-item
        list of one, ``{"label"|"value"|"name": ..., "confidence"}`` (nested
        or with ``labels: [one]``), a list of ``{"label", "confidence"}`` (a
        distribution: the most probable label is the answer), or a
        ``{label: probability}`` map. A payload that names no single label
        reads as None, which the report counts as a wrong answer."""
        labels = list(self.scheme.labels)

        def scalar(x):
            if isinstance(x, bool) or x is None:
                return None
            if isinstance(x, float) and x.is_integer():
                x = int(x)
            if isinstance(x, (str, int, float)):
                text = str(x)
                if labels and normalize_label(text, labels) is None and isinstance(x, str):
                    try:     # "3.0" as text, for a scale whose labels are "1".."5"
                        f = float(x)
                        if f.is_integer():
                            text = str(int(f))
                    except ValueError:
                        pass
                return (normalize_label(text, labels) or text) if labels else text
            return None

        if isinstance(payload, list):
            if len(payload) == 1 and not isinstance(payload[0], dict):
                return Predicted(scalar(payload[0]))
            if payload and all(isinstance(e, dict) for e in payload):
                probs = {}
                for e in payload:
                    name = scalar(e.get("label", e.get("name")))
                    c = _conf_of(e)
                    if name is not None and c is not None:
                        probs[name] = c
                if probs:
                    best = max(probs, key=lambda k: probs[k])
                    return Predicted(best, probs[best], [], probs)
                if len(payload) == 1:
                    return self.from_payload(payload[0])
            return Predicted(None)
        if isinstance(payload, dict):
            named = next((k for k in ("label", "value", "name") if k in payload), None)
            if named is not None:
                inner = payload[named]
                if isinstance(inner, (dict, list)):
                    found = self.from_payload(inner)
                    if found.confidence is None:
                        found.confidence = _conf_of(payload)
                    return found
                return Predicted(scalar(inner), _conf_of(payload))
            if "labels" in payload:
                found = self.from_payload(payload["labels"])
                if found.confidence is None:
                    found.confidence = _conf_of(payload)
                return found
            # {label: probability}: the keys that are the scheme's labels
            # (a "score" or "confidence" beside them is not a candidate).
            # The most probable label is the answer, its probability the
            # confidence; with no label key it does not read as an answer.
            probs = {k: _conf(v) for k, v in payload.items() if k not in CONFIDENCE_KEYS}
            if probs and all(v is not None for v in probs.values()):
                top = max(probs, key=lambda k: probs[k])
                label = normalize_label(top, labels) if labels else str(top)
                named = {normalize_label(k, labels) or k: v for k, v in probs.items()} \
                    if labels else dict(probs)
                if label is None:
                    # The model's most probable answer is not one of the
                    # labels: it does not read as an answer, rather than
                    # being credited with its runner-up.
                    return Predicted(None, None, [], named)
                return Predicted(label, probs[top], [], named)
            value = self.human_value(payload)
            return Predicted(value, _conf_of(payload))
        return Predicted(scalar(payload))


class Ordinal(Nominal):
    kind = "ordinal"

    def loss(self, pred, human):
        labels = self.scheme.labels
        try:
            a, b = labels.index(str(pred)), labels.index(str(human))
        except ValueError:
            return 1.0
        return abs(a - b) / max(1, len(labels) - 1)


class Continuous(Family):
    kind = "continuous"
    default_tolerance = 0.05
    per_class_ok = False

    def _range(self):
        # Both spellings the number scheme honours (schemas/number.py):
        # reading only min_value/max_value scored a 0-1000 `number` on 0-100,
        # so 500 against 510 was a loss of 0.1, not 0.01.
        raw = self.scheme.raw
        lo = raw.get("min_value", raw.get("min", 0))
        hi = raw.get("max_value", raw.get("max", 100))
        try:
            lo, hi = float(lo), float(hi)
        except (TypeError, ValueError):
            lo, hi = 0.0, 100.0
        return lo, max(hi, lo + 1e-9)

    def human_value(self, stored):
        values = stored.values() if isinstance(stored, dict) else [stored]
        for v in values:
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
        return None

    def loss(self, pred, human):
        lo, hi = self._range()
        try:
            return min(1.0, abs(float(pred) - float(human)) / (hi - lo))
        except (TypeError, ValueError):
            return 1.0

    def to_page(self, value):
        return value

    def from_payload(self, payload):
        if isinstance(payload, dict) and "value" in payload:
            try:
                return Predicted(float(payload["value"]), _conf_of(payload))
            except (TypeError, ValueError):
                return Predicted(None, _conf_of(payload))
        if isinstance(payload, bool):
            return Predicted(None)
        return Predicted(self.human_value(payload), _conf_of(payload))

    def coerce(self, value):
        if isinstance(value, bool):
            return None, f"{value!r} is not a number"
        try:
            return float(value), None
        except (TypeError, ValueError):
            return None, f"{value!r} is not a number"


class MultiLabel(Family):
    kind = "multilabel"
    per_class_ok = False

    def human_value(self, stored):
        chosen = [x for x in selected_labels(stored) if x != "free_response"]
        return sorted(chosen) if chosen else []

    def loss(self, pred, human):
        a, b = set(pred or []), set(human or [])
        if not a and not b:
            return 0.0
        return 1.0 - len(a & b) / len(a | b)

    def to_page(self, value):
        return list(value or [])

    def from_payload(self, payload):
        """A list of labels, a list of ``{"label", "confidence"}`` (each one
        predicted), ``{"labels": [...]}``, or a person's stored shape."""
        labels = list(self.scheme.labels)
        raw = payload.get("labels") if isinstance(payload, dict) and "labels" in payload else payload
        if isinstance(raw, dict) and raw and all(_conf(v) is not None for v in raw.values()) \
                and not all(isinstance(v, str) for v in raw.values()):
            # {label: probability}: the labels at 0.5 or more are predicted;
            # a "confidence" or "score" beside them is not a label.
            probs = {(normalize_label(k, labels) if labels else None) or str(k): _conf(v)
                     for k, v in raw.items() if k not in CONFIDENCE_KEYS}
            chosen = sorted(k for k, v in probs.items() if v >= 0.5)
            return Predicted(chosen, min((probs[k] for k in chosen), default=None), [], probs)
        if isinstance(raw, list) and all(isinstance(x, (str, dict)) for x in raw):
            names, probs = [], {}
            for x in raw:
                name = x if isinstance(x, str) else x.get("label", x.get("name"))
                if name is None:
                    continue
                name = (normalize_label(name, labels) if labels else None) or str(name)
                names.append(name)
                c = _conf_of(x)
                if c is not None:
                    probs[name] = c
            return Predicted(sorted(set(names)), min(probs.values()) if probs else _conf_of(payload),
                             [], probs)
        return super().from_payload(payload)

    def coerce(self, value):
        if not isinstance(value, (list, tuple, set)):
            return None, f"{value!r} is not a list of labels"
        if not self.scheme.labels:
            return sorted(str(v) for v in value), None
        out = []
        for v in value:
            label = normalize_label(v, self.scheme.labels)
            if label is None:
                return None, f"{v!r} is not one of {list(self.scheme.labels)}"
            out.append(label)
        return sorted(set(out)), None


class Geometry(Family):
    kind = "geometry"
    default_tolerance = 0.5
    per_class_ok = False

    def human_value(self, stored):
        objs = geometry_objects(self.scheme.raw, stored)
        return objs

    def from_payload(self, payload):
        """Objects in the canonical shape engine sources and exports use
        (``{"type", "label", "bbox"|"points"|"rle"}``, which ``loss`` compares
        directly), or a person's stored shape, read by ``human_value``."""
        raw = payload.get("objects", payload) if isinstance(payload, dict) else payload
        if isinstance(raw, list) and raw and all(isinstance(o, dict) for o in raw) and any(
                any(isinstance(o.get(k), (list, dict)) for k in ("bbox", "points", "rle")) for o in raw):
            value, confs = [], []
            for o in raw:
                if not any(k in o for k in ("bbox", "points", "rle")):
                    continue
                obj = {k: o[k] for k in ("type", "label", "bbox", "points", "rle") if k in o}
                box = obj.get("bbox")
                if isinstance(box, dict):
                    # {x, y, width, height} (or w/h): the list the IoU code reads.
                    try:
                        obj["bbox"] = [float(box["x"]), float(box["y"]),
                                       float(box.get("width", box.get("w"))),
                                       float(box.get("height", box.get("h")))]
                    except (KeyError, TypeError, ValueError):
                        continue
                elif box is not None and not (isinstance(box, list) and len(box) == 4 and all(
                        isinstance(v, (int, float)) and not isinstance(v, bool) for v in box)):
                    continue        # not a box the IoU code can read: left out
                box = obj.get("bbox")
                if box is not None and not (all(math.isfinite(v) for v in box)
                                            and box[2] > 0 and box[3] > 0):
                    continue        # no area, or not finite: not a box
                value.append(obj)
                confs.append(_conf_of(o))
            known = [c for c in confs if c is not None]
            return Predicted(value, min(known) if known else None, confs)
        return self._objects(payload)

    def loss(self, pred, human):
        d = distance(self.scheme.raw, pred or [], human or [])
        return 1.0 if d is None else float(d)

    def to_page(self, value):
        """Image regions as the canvas's client objects. Machine boxes are
        normalized [x, y, w, h], so a 1x1 "image" keeps them normalized.
        The page read the server shape ({"bbox": [...]}) as nothing, showed
        no box under "a model's answer is filled in", and Next stored []."""
        if self.scheme.annotation_type != "image_annotation":
            return None
        from potato.export.cv_utils import to_client_object
        # The label's own colour: an empty one drew the box as a solid black
        # rectangle over the image.
        colors = {(l.get("name") if isinstance(l, dict) else str(l)):
                  (l.get("color") if isinstance(l, dict) else None) or ""
                  for l in (self.scheme.raw.get("labels") or [])}
        out = []
        for obj in value or []:
            if not isinstance(obj, dict):
                continue
            label = str(obj.get("label") or "")
            o = to_client_object(obj.get("type") or "bbox", label, colors.get(label, ""),
                                 img_w=1.0, img_h=1.0, bbox=obj.get("bbox"),
                                 points=obj.get("points"), rle=obj.get("rle"),
                                 provenance={"source": "model"})
            if o:
                out.append(o)
        return out


class Temporal(Geometry):
    kind = "temporal"

    def to_page(self, value):
        return None

    def human_value(self, stored):
        return temporal_segments(self.scheme.raw, stored)

    def from_payload(self, payload):
        """Segments as ``{"start", "end", "label"}`` in seconds (the canonical
        shape), or a person's stored ``{"segments": [...]}``."""
        raw = payload.get("segments", payload) if isinstance(payload, dict) else payload
        if isinstance(raw, list) and raw and all(
                isinstance(o, dict) and ("start" in o or "start_time" in o)
                and ("end" in o or "end_time" in o) for o in raw):
            value, confs = [], []
            for o in raw:
                try:
                    start = float(o.get("start", o.get("start_time")))
                    end = float(o.get("end", o.get("end_time")))
                except (TypeError, ValueError):
                    continue
                if end >= start:
                    value.append({"start": start, "end": end, "label": o.get("label")})
                    confs.append(_conf_of(o))
            known = [c for c in confs if c is not None]
            return Predicted(value, min(known) if known else None, confs)
        return self._objects(payload)


class Trace(Family):
    """Step-level judgments on an agent trace or chain of thought.

    A value is ``{step index: label}`` (a process reward of 1/-1/0, or a
    per-step verdict). The loss is the share of steps both sides marked on
    which they differ; a step only one side marked is not compared, and a pair
    with no step in common has loss 1 (nothing was agreed on).
    """
    kind = "trace"
    default_tolerance = 0.0
    per_class_ok = False

    @staticmethod
    def steps_of(value: Any) -> Dict[str, Any]:
        from potato.step_agreement import steps_from_stored
        return steps_from_stored(value)

    def human_value(self, stored):
        steps = self.steps_of(stored)
        return steps or None

    def from_payload(self, payload):
        if isinstance(payload, list) and payload and all(isinstance(x, dict) for x in payload) and \
                all(any(k in x for k in ("step", "step_index", "index")) for x in payload):
            # [{"step": 0, "label": 1}] / [{"step_index": 0, "rating": 1}]
            payload = {str(x.get("step", x.get("step_index", x.get("index")))):
                       next((x[k] for k in ("label", "rating", "reward", "value") if k in x), None)
                       for x in payload}
            payload = {k: v for k, v in payload.items() if v is not None}
        elif isinstance(payload, list) and payload and not all(isinstance(x, dict) for x in payload):
            # A bare list of per-step labels, step 0 first.
            payload = {str(i): v for i, v in enumerate(payload) if v is not None}
        return Predicted(self.steps_of(payload) or None, _conf_of(payload))

    def loss(self, pred, human):
        a, b = self.steps_of(pred), self.steps_of(human)
        shared = set(a) & set(b)
        if not shared:
            return 1.0
        return sum(1 for k in shared if str(a[k]) != str(b[k])) / len(shared)


class Spatial(Geometry):
    """3D objects (cuboids, points, polylines), matched by 3D IoU."""
    kind = "spatial"

    def human_value(self, stored):
        from potato.server_utils.iaa.structured import spatial_objects
        return spatial_objects(stored)

    def loss(self, pred, human):
        from potato.server_utils.iaa.structured import spatial_distance
        return spatial_distance(pred, human)


class Segments(Temporal):
    """Time segments for temporal_grounding and tiered_annotation, read and
    matched as the agreement report does (``iaa/structured.py``)."""
    kind = "segments"

    def human_value(self, stored):
        from potato.server_utils.iaa.structured import segment_list
        return segment_list(stored)

    def loss(self, pred, human):
        from potato.server_utils.iaa.structured import segment_distance
        return segment_distance(pred, human)


#: Annotation types whose answers are text spans in the span store (read by
#: ``annotation_values.span_answers``). The other types the agreement report
#: counts as spans (error_span, extractive_qa, tree_annotation) keep their
#: answers in a blob of their own, so they have no family yet.
SPAN_TYPES = ("span",)

_SPAN_LISTS = ("spans", "entities", "annotations")
_SPAN_START = ("start", "start_char", "char_start", "begin")
_SPAN_END = ("end", "end_char", "char_end")
_SPAN_LABEL = ("label", "name", "entity_group", "entity", "label_", "type")


def _offset(value: Any) -> Optional[int]:
    """A character offset: a whole number (``3``, ``3.0``, ``"3"``), or None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value.lstrip("-").isdigit():
            return None
        return int(value)
    if isinstance(value, numbers.Integral):        # numpy integers too
        return int(value)
    if isinstance(value, numbers.Real):
        value = float(value)
        return int(value) if math.isfinite(value) and value.is_integer() else None
    return None


def _first(node: Dict[str, Any], keys: Tuple[str, ...]) -> Any:
    for k in keys:
        if node.get(k) is not None:
            return node[k]
    return None


def _one_span(node: Any) -> Optional[Dict[str, Any]]:
    """One span as ``{"start", "end", "label"[, "field"][, "parts"]}``, from a
    SpanAnnotation, a stored or predicted span dict, or a ``(start, end,
    label)`` tuple; None when it has no usable offsets or label."""
    if isinstance(node, (list, tuple)) and len(node) == 3:
        node = {"start": node[0], "end": node[1], "label": node[2]}
    elif not isinstance(node, dict):
        if not hasattr(node, "start") or not hasattr(node, "end"):
            return None
        node = {"start": node.start, "end": node.end, "label": getattr(node, "name", None),
                "target_field": getattr(node, "target_field", None),
                "additional_parts": getattr(node, "additional_parts", None)}
    start, end = _offset(_first(node, _SPAN_START)), _offset(_first(node, _SPAN_END))
    label = _first(node, _SPAN_LABEL)
    if start is None or end is None or start < 0 or end <= start or label is None \
            or isinstance(label, (dict, list)) or not str(label).strip():
        return None
    out: Dict[str, Any] = {"start": start, "end": end, "label": str(label).strip()}
    fld = node.get("target_field", node.get("field"))
    if fld:
        out["field"] = str(fld)
    parts = []
    for p in node.get("additional_parts") or []:
        ps = _offset(p.get("start")) if isinstance(p, dict) else None
        pe = _offset(p.get("end")) if isinstance(p, dict) else None
        if ps is None or pe is None or pe <= ps:
            return None
        parts.append([ps, pe])
    if parts:
        out["parts"] = sorted(parts)
    return out


def span_key(span: Dict[str, Any]) -> Tuple:
    """What makes two spans the same span: offsets, label, display field and
    any further parts of a discontinuous span. Attributes are not part of it,
    as they are not part of a stored span's identity."""
    return (span["start"], span["end"], span["label"], span.get("field") or "",
            tuple(tuple(p) for p in span.get("parts") or ()))


def _span_list(raw: Any) -> Optional[List[Any]]:
    """The list of span-like things in a stored answer or a payload."""
    if isinstance(raw, str):
        import json
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if isinstance(raw, dict):
        inner = _first(raw, _SPAN_LISTS)
        if inner is not None:
            return _span_list(inner)
        if _first(raw, _SPAN_START) is not None:
            return [raw]        # one span on its own
        return None
    if isinstance(raw, (list, tuple, set)):
        return list(raw)
    return None


_BIO = re.compile(r"^([BIES])-(.+)$")


def _merge_tagged(pairs: List[Tuple[Dict[str, Any], Optional[float]]], labels: Sequence[str]):
    """Token-level output with ``B-``/``I-`` (or ``E-``/``S-``) tags, as a
    Hugging Face pipeline without ``aggregation_strategy`` writes it, merged
    into entity spans: ``B``/``S`` start one, ``I``/``E`` continue the open
    span of the same type. A merged span's score is its lowest token's. An
    ``O`` token is outside every entity: it closes the open span and is not a
    span itself. Only when every other label is tagged and none is one of
    the scheme's own."""
    tagged = [pc for pc in pairs if pc[0]["label"] != "O"]
    if pairs and not tagged and "O" not in labels:
        return []       # every token outside: the tagger found nothing
    if not tagged or "O" in labels or any(
            not _BIO.match(sp["label"]) or sp["label"] in labels for sp, _c in tagged):
        return pairs
    out: List[List[Any]] = []
    open_span = False
    for sp, conf in sorted(pairs, key=lambda pc: (pc[0]["start"], pc[0]["end"])):
        if sp["label"] == "O":
            open_span = False
            continue
        tag, kind = _BIO.match(sp["label"]).groups()
        prev = out[-1] if out else None
        if tag in "IE" and open_span and prev and prev[0]["label"] == kind \
                and prev[0].get("field") == sp.get("field"):
            prev[0]["end"] = max(prev[0]["end"], sp["end"])
            if conf is not None:
                prev[1] = conf if prev[1] is None else min(prev[1], conf)
        else:
            out.append([{**sp, "label": kind}, conf])
        open_span = tag in "BI"
    return [(sp, c) for sp, c in out]


class Span(Family):
    """Labelled text spans (named entities, highlighted evidence), compared
    as the NER literature does: a span counts only where both sides marked
    the same characters with the same label, on the same display field. The
    loss is one minus the exact span F1 of the pair, so at the default
    tolerance of 0 an item is right when the model marked exactly the spans
    the person did. Both marking nothing counts as agreeing (see
    ``annotation_values.span_answers`` for when a person's "nothing" is read
    as an answer).

    Predictions are read from a list of ``{"start", "end", "label"}``, also
    as ``start_char``/``end_char`` with ``label_`` (spaCy) or
    ``entity_group`` (a Hugging Face pipeline; without aggregation its
    ``B-``/``I-`` tokens are merged into spans), or the same under a
    ``spans`` or ``entities`` key. A span with no field is on the scheme's
    ``target_field``, as the page stores it. A span that cannot be read makes
    the whole prediction unreadable: dropping it would score a model on
    spans it did not give.
    """
    kind = "span"
    default_tolerance = 0.0
    per_class_ok = False

    def _read(self, value: Any, model: bool = False):
        """``([(span, confidence)], None)`` sorted by span, or ``(None, why)``."""
        raw = _span_list(value)
        if raw is None:
            return None, "not a list of spans"
        field_default = self.scheme.raw.get("target_field") or None
        pairs = []
        for i, node in enumerate(raw):
            sp = _one_span(node)
            if sp is None:
                return None, (f"span {i + 1} of {len(raw)} has no usable start, end and label: "
                              f"{json.dumps(node, default=str)[:80]}")
            if field_default and not sp.get("field"):
                # The page stores the scheme's field on every span; a model
                # that gives none means the same text.
                sp["field"] = str(field_default)
            pairs.append((sp, _conf_of(node) if isinstance(node, dict) else None))
        if model:
            pairs = _merge_tagged(pairs, self.scheme.labels)
        return sorted(pairs, key=lambda pc: span_key(pc[0])), None

    def human_value(self, stored):
        pairs, _why = self._read(stored)
        return None if pairs is None else [sp for sp, _c in pairs]

    def from_payload(self, payload):
        if payload is None:
            return Predicted(None)
        pairs, why = self._read(payload, model=True)
        if pairs is None:
            return Predicted(None, problem=why)
        value = [sp for sp, _c in pairs]
        confs = [c for _s, c in pairs]
        known = [c for c in confs if c is not None]
        return Predicted(value, min(known) if known else _conf_of(payload), confs)

    def coerce(self, value):
        # A source may hand over its raw answer (the static source does);
        # reading spans already in this shape returns them unchanged.
        pairs, why = self._read(value, model=True) if value is not None else (None, "no spans")
        if pairs is None:
            return None, why
        value = [sp for sp, _c in pairs]
        if not self.scheme.labels:
            return value, None
        out = []
        for span in value:
            label = normalize_label(span["label"], self.scheme.labels)
            if label is None:
                return None, f"span label {span['label']!r} is not one of the scheme's labels"
            out.append({**span, "label": label})
        # Same order as given: object_confidences line up with it.
        return out, None

    def loss(self, pred, human):
        from collections import Counter
        a = Counter(span_key(s) for s in pred or [])
        b = Counter(span_key(s) for s in human or [])
        total = sum(a.values()) + sum(b.values())
        if not total:
            return 0.0
        return 1.0 - 2.0 * sum((a & b).values()) / total

    def to_page(self, value):
        """The spans in the shape a span scheme's pre-annotation takes, so a
        verify request shows the model's spans highlighted."""
        if self.scheme.annotation_type != "span" or value is None:
            return None
        out = []
        for s in value:
            d = {"start": s["start"], "end": s["end"], "label": s["label"]}
            if s.get("field"):
                d["target_field"] = s["field"]
            if s.get("parts"):
                d["additional_parts"] = [{"start": a, "end": b} for a, b in s["parts"]]
            out.append(d)
        return out


def span_matches(pred: List[Dict[str, Any]], human: List[Dict[str, Any]],
                 overlap: bool = False) -> int:
    """How many of ``pred``'s spans pair one-to-one with ``human``'s: exactly
    (same key), or with ``overlap`` any shared character, same label and
    field (a maximum matching, as the agreement report's partial F1)."""
    from collections import Counter
    if not overlap:
        return sum((Counter(span_key(s) for s in pred or [])
                    & Counter(span_key(s) for s in human or [])).values())
    from potato.server_utils.iaa.span import _max_matching
    pred, human = list(pred or []), list(human or [])
    if not pred or not human:
        return 0
    ok = [[p["label"] == h["label"] and (p.get("field") or "") == (h.get("field") or "")
           and min(p["end"], h["end"]) > max(p["start"], h["start"]) for h in human]
          for p in pred]
    return _max_matching(ok)


#: The type lists live with the agreement measures, so the report and the
#: engine cannot disagree about which family a type belongs to.
from potato.server_utils.iaa.structured import (  # noqa: E402
    GENE_MODEL_TYPES, SEGMENT_TYPES, SPATIAL_TYPES, TRACE_TYPES)


class GeneModel(Family):
    """Gene structures (``gene_model``). A value is the list of transcripts
    (``potato.genomics.gff.Transcript``); ``[]`` is "no gene here", an
    answer of its own. The loss is 1 - transcript-level F1 against the
    person (gffcompare's levels, ``genomics/gene_structure.py``), so a model
    is correct on an item only when every transcript on each side matches
    one on the other: a missing or an extra isoform is wrong.

    A prediction payload may be an answer object (as a curator's), a list
    of transcripts in that shape, or GFF3/GTF text."""
    kind = "gene_model"
    default_tolerance = 0.0
    per_class_ok = False

    def human_value(self, stored):
        from potato.server_utils.iaa.gene_models import parse
        return parse(stored)

    def from_payload(self, payload):
        value, problem = _gene_payload(payload)
        return Predicted(value, _conf_of(payload) if isinstance(payload, dict) else None,
                         problem=problem)

    def loss(self, pred, human):
        from potato.genomics.gene_structure import loss
        return float(loss(human, pred))


def _gene_payload(payload):
    """A predictor's answer as transcripts, or ``(None, why)``."""
    from potato.genomics.editor import AnswerError, answer_transcripts
    from potato.server_utils.iaa.gene_models import parse, unwrap
    if payload is None:
        return None, None
    if isinstance(payload, str) and "\t" in payload:
        from potato.genomics.gff import GFFError, gene_models, read_gff
        try:
            txs = [t for g in gene_models(read_gff(payload)) for t in g.transcripts
                   if t.start is not None]
        except GFFError as exc:
            return None, f"unreadable GFF: {exc}"
        # GFF text is one item's genes; with no transcript in it, it is not
        # a statement that there is no gene (that is {"decision": "no_gene"}).
        return (txs, None) if txs else (None, "GFF text with no transcript features")
    value = unwrap(payload)
    if isinstance(value, list):
        value = {"decision": "edited", "transcripts": value}
    if isinstance(value, dict) and "decision" not in value and "transcripts" in value:
        value = dict(value, decision="edited")
    try:
        return (answer_transcripts(value), None) if isinstance(value, dict) and \
            value.get("decision") in ("accepted", "edited", "no_gene") else \
            (parse(value), None if parse(value) is not None else "not a gene model answer")
    except AnswerError as exc:
        return None, str(exc)


class Unsupported(Family):
    kind = "unsupported"
    per_class_ok = False

    def human_value(self, stored):
        return None

    def loss(self, pred, human):
        return 1.0


def family_for(scheme: SchemeSpec, tolerance: Optional[float] = None) -> Family:
    from potato.server_utils.iaa.dispatcher import SchemaKind, classify_schema
    atype = scheme.annotation_type
    if atype in TRACE_TYPES:
        return Trace(scheme, tolerance)
    if atype in SPATIAL_TYPES:
        return Spatial(scheme, tolerance)
    if atype in SEGMENT_TYPES:
        return Segments(scheme, tolerance)
    if atype in SPAN_TYPES:
        return Span(scheme, tolerance)
    if atype in GENE_MODEL_TYPES:
        return GeneModel(scheme, tolerance)
    kind = classify_schema(scheme.raw)
    cls = {
        SchemaKind.NOMINAL: Nominal,
        SchemaKind.ORDINAL: Ordinal,
        SchemaKind.CONTINUOUS: Continuous,
        SchemaKind.MULTILABEL: MultiLabel,
        SchemaKind.GEOMETRY: Geometry,
        SchemaKind.TEMPORAL: Temporal,
    }.get(kind, Unsupported)
    return cls(scheme, tolerance)
