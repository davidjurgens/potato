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

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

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
    if not isinstance(value, (int, float)):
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


#: The type lists live with the agreement measures, so the report and the
#: engine cannot disagree about which family a type belongs to.
from potato.server_utils.iaa.structured import (  # noqa: E402
    SEGMENT_TYPES, SPATIAL_TYPES, TRACE_TYPES)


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
