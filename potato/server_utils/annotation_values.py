"""
One way to read a stored annotation value, whatever its schema.

Potato's subsystems each grew their own idea of what an annotation "is".
Categorical schemas store ``{label: value}``; spans store objects; image
annotation stores a single JSON string under one ``_data`` key. That last shape
is why vision is siloed: every subsystem that reasons about labels sees one key
whose name is identical for every annotator and every item, so comparing two
annotators' work looks like comparing ``{"_data"}`` with ``{"_data"}``.

Adjudication did exactly that and scored every image item 1.0 agreement — two
annotators who agreed on nothing were reported as agreeing perfectly, so no
image item could ever be routed for review.

Rather than teach six subsystems about geometry, they consume this:

    is_comparable(scheme)              -> can two annotators be compared at all?
    comparable_value(scheme, stored)   -> a value the caller can compare
    distance(scheme, a, b)             -> 0.0 identical .. 1.0 unrelated
    display_summary(scheme, stored)    -> "3 boxes, 1 mask (car, road)"
    geometry_objects(scheme, stored)   -> canonical objects, or []

Geometry goes through ``cv_utils.normalize_annotation_object`` and
``iaa.geometry``, so this module cannot drift from what the exporters read.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)


#: Annotation types whose stored value is a geometry blob under a ``_data`` key.
GEOMETRY_TYPES = {"image_annotation"}

#: Annotation types whose ``_data`` blob is a timeline of labelled segments.
#: Audio and video serialize an identical ``{"segments": [{start_time, end_time,
#: label}]}`` payload through the same ``annotation-data-input`` convention as
#: image annotation, so they share this module's gathering and distance paths
#: and differ only in the similarity function.
TEMPORAL_TYPES = {"audio_annotation", "video_annotation", "episode_annotation"}

#: Temporal schemas whose blob is a **dict of layers** rather than a bare
#: ``{"segments": [...]}``. An episode carries phases, a reward curve, an
#: outcome and instructions in one value; only the phases are a segmentation,
#: and the others are scored by their own machinery (the reward curve through
#: the continuous path, the outcome as a nominal label). Reading the whole blob
#: as segments would silently score zero segments for every episode.
LAYERED_TEMPORAL_KEYS = {"episode_annotation": "phases"}

#: Types with no defined notion of agreement between two annotators. Free text
#: is excluded deliberately: two people never type the same sentence, and
#: pretending otherwise produces a confidently wrong number.
INCOMPARABLE_TYPES = {
    "pure_display", "video", "text", "textbox", "text_edit",
}


#: Types that show something and store nothing. A required one could never be
#: answered, so the item never completed and Next refused it for good:
#: `require_fully_annotated` stamped `required` onto them, and a config could
#: set it by hand. Neither is required now.
ANSWERLESS_TYPES = frozenset({"pure_display", "video"})


def required_label_set(scheme: Any) -> set:
    """The labels `label_requirement.required_label` names, as strings.

    A config may write one label or a list, and YAML reads `required_label: 5`
    on a likert as an int. Calling set() on that int raised TypeError, so every
    Next and reload on the item returned 500. Labels are stored as strings, so
    each one is compared as a string.
    """
    lr = scheme.get("label_requirement") if isinstance(scheme, dict) else None
    wanted = lr.get("required_label") if isinstance(lr, dict) else None
    if wanted is None or wanted == "" or wanted is False:
        return set()
    if isinstance(wanted, (list, tuple, set, frozenset)):
        return {str(w) for w in wanted if w is not None and w != ""}
    if isinstance(wanted, (str, int, float)):
        return {str(wanted)}
    return set()


def _region_caption_answered(blob: dict) -> bool:
    # A region is drawn by the widget's own sync; the caption is the answer.
    return any(isinstance(c, dict) and isinstance(c.get("caption"), str)
               and c["caption"].strip() for c in blob.get("captions") or [])


def _rollout_answered(blob: dict) -> bool:
    # A confidence or a note alone does not answer; "No breaks" on a stream
    # (`clean`) and a tie winner do.
    pref = blob.get("preference") or {}
    counter = blob.get("counterfactual") or {}
    return (_holds_content(blob.get("violations")) or _holds_content(blob.get("clean"))
            or _holds_content(pref.get("winner") if isinstance(pref, dict) else None)
            or _holds_content(pref.get("rubric") if isinstance(pref, dict) else None)
            or _holds_content(counter.get("verdict") if isinstance(counter, dict) else None))


def _graph_answered(blob: dict) -> bool:
    # A node or edge label, or an added edge that is finished: labelled, or
    # in a scheme with no edge labels.
    from potato.server_utils.schemas.graph_annotation import answered
    return answered(blob)


def _video_answered(blob: dict) -> bool:
    # `video_metadata` is always present, and deleting every keyframe of a
    # track leaves the track entry with its id and label.
    if any(_holds_content(blob.get(k)) for k in
           ("segments", "frame_annotations", "keyframes", "tracking", "relations")):
        return True
    tracks = blob.get("tracks") or {}
    items = tracks.values() if isinstance(tracks, dict) else tracks
    return any(isinstance(t, dict) and _holds_content(t.get("keyframes")) for t in items)


#: How to judge a `_data` blob that carries metadata even when the annotator
#: has added nothing, by annotation type: the keys that hold the answer, or a
#: function of the parsed blob. Other types are judged on the whole value.
#: Shapes are the ones the widgets write (static/*.js serialize()).
ANSWER_KEYS: dict = {
    # {annotations: {tier: []}, time_slots: {}, media_duration: 12.3}
    "tiered_annotation": ("annotations",),
    # {volume, shape, spacing, labels, masks: {}, shapes: [], skeleton?}
    "volume_annotation": ("masks", "shapes", "skeleton"),
    # {regions: {}, absent: [], verdicts: {}, spans?, coverage?}; spans alone
    # leave every expression unanswered in the widget too.
    "grounding_eval": ("regions", "absent", "verdicts"),
    # {display_field, sample_hz, trace: [], final: null}
    "affect_grid": ("trace", "final"),
    "region_caption": _region_caption_answered,
    # {decision: accepted | edited | no_gene, transcripts: [...]}
    "gene_model": lambda blob: blob.get("decision") in ("accepted", "edited", "no_gene"),
    # {latex, ascii_math}; "" is written for an empty field.
    "math_input": lambda blob: bool(str(blob.get("latex") or "").strip()),
    "graph_annotation": _graph_answered,
    # {segments: [{id, start_ms, end_ms, label}], next_id}: a labelled segment.
    # A labelled region, or an alignment the page could not read.
    "sequence_alignment": lambda blob: bool(blob.get("unreadable")) or any(
        isinstance(r, dict) and str(r.get("label") or "").strip() for r in blob.get("regions") or []),
    # A labelled selection of notes, or a score the page could not read.
    "music_score": lambda blob: bool(blob.get("unreadable")) or any(
        isinstance(a, dict) and str(a.get("label") or "").strip() and a.get("elements")
        for a in blob.get("annotations") or []),
    # Or a recording the page could not replay (`unreadable`).
    "web_replay": lambda blob: bool(blob.get("unreadable")) or any(
        isinstance(s, dict) and str(s.get("label") or "").strip() for s in blob.get("segments") or []),
    # A labelled branch, or a tree the page could not show (`unreadable`).
    "phylo_tree": lambda blob: bool(blob.get("branches")) or bool(blob.get("unreadable")),
    "rollout_evaluation": _rollout_answered,
    "video_annotation": _video_answered,
}

#: Types whose stored values are text a person typed, which is never read as
#: JSON: an answer of "[]" in a text box is an answer.
FREE_TEXT_TYPES = frozenset({"text"})

#: Types that store "" for "no answer" and write an empty structure only when
#: the annotator acts, so "[]" is an answer of its own: speech_transcript after
#: clearing every flag on an item that arrived with some
#: (schemas/speech_transcript.py), multi_document_event after emptying a
#: document that had memberships (static/multi-document-event.js).
#: annotation.js validateRequiredFields keeps the same list.
EMPTY_IS_ANSWER_TYPES = frozenset({"speech_transcript", "multi_document_event"})


def _holds_content(node: Any) -> bool:
    """Whether a parsed JSON value holds anything an annotator put there.

    A number or a boolean is content (a score of 0, an answer of false); null
    and blank strings are not; a list or object holds content when any member
    does.
    """
    if node is None:
        return False
    if isinstance(node, bool) or isinstance(node, (int, float)):
        return True
    if isinstance(node, str):
        return bool(node.strip())
    if isinstance(node, dict):
        return any(_holds_content(v) for v in node.values())
    if isinstance(node, (list, tuple)):
        return any(_holds_content(v) for v in node)
    return True


def value_has_answer(value: Any, annotation_type: str = "", label_name: str = "") -> bool:
    """Whether a stored label value answers its question.

    Widgets that keep their state as JSON write an empty structure once the
    annotator clears them ("[]", {"segments": []}, a tier map of empty lists).
    The server stores any non-empty string, so a required image, tier or
    timeline question counted as answered after the annotator drew a shape and
    deleted it. A value that starts with "[" or "{" and parses as JSON is an
    answer only when it holds content (`_holds_content`), judged on the type's
    ANSWER_KEYS when it has them. Anything else keeps the old test: truthy, and
    not blank. Typed text ("text" schemes, `free_response`) is never parsed.
    """
    if value is None or value is False:
        return False
    if not isinstance(value, str):
        return bool(value)
    stripped = value.strip()
    if not stripped:
        return False
    if (annotation_type in FREE_TEXT_TYPES or annotation_type in EMPTY_IS_ANSWER_TYPES
            or label_name == "free_response" or stripped[0] not in "[{"):
        return True
    try:
        parsed = json.loads(stripped)
    except (ValueError, TypeError):
        return True
    # The rules describe the widget's `_data` blob; another label of the same
    # scheme (affect_grid's point) is judged on its whole value.
    rule = ANSWER_KEYS.get(annotation_type) if label_name == "_data" else None
    if rule and isinstance(parsed, dict):
        if callable(rule):
            return bool(rule(parsed))
        return any(_holds_content(parsed.get(k)) for k in rule)
    return _holds_content(parsed)


#: Values that mean "this option was not chosen" rather than being an answer.
FALSEY = (False, None, "", "false", "False", 0, "0")


def _annotation_type(scheme: Any) -> str:
    if isinstance(scheme, dict):
        return (scheme.get("annotation_type") or "").strip().lower()
    return (getattr(scheme, "annotation_type", "") or "").strip().lower()


def group_by_schema(label_data: Dict[Any, Any]) -> Dict[str, Dict[str, Any]]:
    """
    Regroup a user state's flat label container into ``{schema: {name: value}}``.

    ``UserState.instance_id_to_label_to_value[iid]`` is **flat**, keyed by
    :class:`Label` objects — ``{Label(schema, name): value}`` — not nested by
    schema. Callers that assume nesting silently get nothing back, because a
    string key never hashes to a Label key and ``dict.get`` returns ``None``
    without ever invoking ``Label.__eq__``.

    That is not hypothetical: ``iaa.dispatcher._gather_labels`` did exactly this
    and so the overlap-IAA report returned NaN for every schema of every kind,
    for as long as the report has existed. Adjudication had grown its own
    correct copy of this loop; this is that copy, promoted so there is one.

    String keys are passed through unchanged so callers that already hold a
    grouped mapping (or a mysql-backed state) stay working.
    """
    grouped: Dict[str, Dict[str, Any]] = {}
    for key, value in (label_data or {}).items():
        if hasattr(key, "get_schema"):
            grouped.setdefault(key.get_schema(), {})[key.get_name()] = value
        elif isinstance(key, str):
            # Already grouped, or a legacy flat mapping keyed by schema name.
            if isinstance(value, dict):
                grouped.setdefault(key, {}).update(value)
            else:
                grouped[key] = value
        else:
            grouped[str(key)] = value
    return grouped



def user_values(ustate, instance_id: str, schemes=None) -> Dict[str, Dict[str, Any]]:
    """
    One annotator's answers on one item as ``{schema: {name: value}}``, with
    each pairwise answer in data order.

    Use this, not ``group_by_schema(ustate.get_label_annotations(iid))``, in
    anything that compares annotators or writes answers out. A pairwise page
    with ``randomize_order`` stores the position the annotator saw, so two
    annotators who preferred the same response can store "A" and "B"; the
    recorded order turns both back into the data's letter. ``schemes``
    defaults to the loaded config's.
    """
    from potato.server_utils.presentation_order import source_oriented

    grouped = group_by_schema(ustate.get_label_annotations(instance_id) or {})
    getter = getattr(ustate, "get_presentation_order", None)
    try:
        orders = getter(instance_id) if callable(getter) else {}
    except Exception:
        orders = {}
    if not orders:
        return grouped
    if schemes is None:
        from potato.server_utils.config_module import config
        schemes = config.get("annotation_schemes") or []
    return source_oriented(schemes, grouped, orders)


def span_answers(ustate, instance_id: str, scheme_names: Sequence[str],
                 only_question: bool = False) -> Dict[str, list]:
    """
    One annotator's spans on one item for each named span scheme, as
    ``{schema: [span, ...]}``, for merging into :func:`user_values`.

    Spans live in their own store, not with the labels, so a reader that
    only takes ``user_values`` sees no span answers at all.

    A scheme with no spans is ``[]`` ("nothing to mark") only when the
    annotator said so: they ticked the scheme's "Nothing to mark here" box,
    or the scheme is the only question on the page (``only_question``) and
    the item has a save on record, which with no spans means they deleted
    the ones they had marked. A plain move past the item with nothing marked
    stores nothing, so it is absent too, as is a scheme on a page with other
    questions: saving one of them says nothing about the spans, and reading
    it as "no spans" charged a model that marked one with an error.
    """
    if not scheme_names:
        return {}
    wanted = set(scheme_names)
    try:
        spans = ustate.get_span_annotations(instance_id) or {}
    except Exception:
        spans = {}
    out: Dict[str, list] = {}
    for span in spans:
        schema = span.get("schema") if isinstance(span, dict) else getattr(span, "schema", None)
        if schema in wanted:
            out.setdefault(schema, []).append(span)
    getter = getattr(ustate, "get_nothing_schemas", None)
    try:
        nothing = set(getter(instance_id)) if callable(getter) else set()
    except Exception:
        nothing = set()
    for name in wanted & nothing:
        out.setdefault(name, [])
    if only_question and len(wanted) == 1 and not out:
        has_annotated = getattr(ustate, "has_annotated", None)
        try:
            if callable(has_annotated) and has_annotated(instance_id):
                out[next(iter(wanted))] = []
        except Exception:
            pass
    return out


def selected_labels(schema_values: Any) -> List[str]:
    """
    The label names a user actually chose for one schema.

    Potato stores one entry per rendered option, so "chosen" means the option's
    value is not one of :data:`FALSEY`. Radio stores ``{"positive": True}`` and
    likert stores ``{"2": "2"}`` — in both the *name* carries the answer, which
    is why this returns names rather than values.
    """
    if isinstance(schema_values, dict):
        # A value echoing its own name is a selection even when the name is
        # "0": a likert scale that starts at 0 stores {"0": "0"}, and the old
        # FALSEY test dropped that answer and left the annotator unanswered.
        return [str(name) for name, value in schema_values.items()
                if value not in FALSEY or str(value) == str(name)]
    if schema_values in FALSEY:
        return []
    return [str(schema_values)]


def is_comparable(scheme: Any) -> bool:
    """
    True when two annotators' values for this schema can be compared.

    A schema that is not comparable must be **omitted** from an agreement
    report, never scored. Absent is honest; 1.0 is not.
    """
    atype = _annotation_type(scheme)
    if not atype:
        return False
    if atype in INCOMPARABLE_TYPES:
        return False
    return True


def supports_geometry(scheme: Any) -> bool:
    """True when this schema's value is spatial geometry."""
    return _annotation_type(scheme) in GEOMETRY_TYPES


def supports_temporal(scheme: Any) -> bool:
    """True when this schema's value is a timeline of labelled segments."""
    return _annotation_type(scheme) in TEMPORAL_TYPES


def segment_records(blob: Any) -> List[dict]:
    """The raw segment dicts in one stored timeline value, whatever widget
    wrote it, each with a ``label``:

    - ``{"segments": [...]}``: audio and video;
    - ``{"events": {index: {start, end}}}``: temporal_grounding, one segment
      per event, labelled by its event index so two people's segments for the
      same event are compared with each other;
    - ``{"annotations": {tier: [{start_time, end_time, ...}]}}``:
      tiered_annotation, labelled by the annotation's value or its tier.

    Reading only ``segments`` left the other two empty, so the agreement
    report said nobody had labelled anything and the engine read every human
    answer as no segments.
    """
    if not isinstance(blob, dict):
        return []
    out: List[dict] = []
    for seg in blob.get("segments") or []:
        if isinstance(seg, dict):
            out.append(seg)
    events = blob.get("events")
    if isinstance(events, dict):
        for idx, seg in events.items():
            if isinstance(seg, dict):
                out.append({**seg, "label": seg.get("label", str(idx))})
    tiers = blob.get("annotations")
    if isinstance(tiers, dict):
        for tier, anns in tiers.items():
            for seg in anns or []:
                if isinstance(seg, dict):
                    out.append({**seg, "label": seg.get("label") or seg.get("value")
                                or seg.get("tier") or tier})
    return out


def temporal_segments(scheme: Any, stored: Any) -> List[dict]:
    """
    Canonical ``{"start", "end", "label"}`` segments for an audio/video value.

    Both modalities serialize ``{"segments": [{start_time, end_time, label}]}``,
    so one reader covers them. Segments missing a usable time range are dropped
    rather than coerced to zero — a zero-length segment at the origin would
    silently agree with every other malformed segment.
    """
    if not supports_temporal(scheme):
        return []

    layer_key = LAYERED_TEMPORAL_KEYS.get(_annotation_type(scheme))
    blobs = _parse_blob(stored)
    segments: List[dict] = []
    for blob in blobs:
        if not isinstance(blob, dict):
            continue
        raw = blob.get(layer_key) if layer_key else segment_records(blob)
        for seg in raw or []:
            if not isinstance(seg, dict):
                continue
            try:
                # Two spellings, because the timeline schemas grew separately:
                # audio and video write start_time/end_time, the episode
                # timeline writes start/end. Accepting both here beats making
                # one of them wrong on disk for the sake of tidiness.
                start = float(seg["start_time"] if "start_time" in seg
                              else seg["start"])
                end = float(seg["end_time"] if "end_time" in seg
                            else seg["end"])
            except (TypeError, ValueError, KeyError):
                continue
            if end < start:
                start, end = end, start
            segments.append({"start": start, "end": end,
                             "label": seg.get("label")})
    return segments


def reward_curve(scheme: Any, stored: Any) -> List[dict]:
    """
    The dense reward samples of an episode annotation, as ``{"t", "value"}``.

    Separate from :func:`temporal_segments` because a curve is not a
    segmentation: it has no labels, it does not partition the timeline, and
    temporal IoU is meaningless on it. It is scored by resampling both
    annotators onto a common grid and running the continuous measures — see
    :mod:`potato.server_utils.iaa.episodes`.
    """
    if _annotation_type(scheme) != "episode_annotation":
        return []
    out: List[dict] = []
    for blob in _parse_blob(stored):
        for point in (blob.get("reward") or []) if isinstance(blob, dict) else []:
            if not isinstance(point, dict):
                continue
            try:
                out.append({"t": float(point["t"]),
                            "value": float(point["value"])})
            except (TypeError, ValueError, KeyError):
                continue
    return sorted(out, key=lambda p: p["t"])


def episode_outcome(scheme: Any, stored: Any) -> Optional[str]:
    """
    The per-episode outcome label, or None when the annotator did not say.

    None rather than "" so that "not answered" and "answered as empty" stay
    distinguishable — an unanswered outcome must be excluded from the nominal
    agreement rather than counted as a category everyone agreed on.
    """
    if _annotation_type(scheme) != "episode_annotation":
        return None
    for blob in _parse_blob(stored):
        if not isinstance(blob, dict):
            continue
        outcome = blob.get("outcome")
        if isinstance(outcome, dict) and outcome.get("result"):
            return str(outcome["result"])
    return None


def rollout_value(scheme: Any, stored: Any) -> Optional[Dict[str, Any]]:
    """
    The parsed layers of a ``rollout_evaluation`` value, or None.

    Returns the whole blob rather than one layer, because the four layers are
    scored by four different measures and splitting them here would mean four
    parses of the same string. ``violations`` and ``clean`` are normalised to
    lists so the agreement code can assume their shape; a value that is neither
    a dict nor parseable JSON is None, not ``{}`` — "this annotator recorded
    nothing" and "this annotator recorded an empty answer" lead to different
    denominators, and only the second is an answer.
    """
    if _annotation_type(scheme) != "rollout_evaluation":
        return None
    for blob in _parse_blob(stored):
        if not isinstance(blob, dict):
            continue
        return {
            "violations": [v for v in (blob.get("violations") or [])
                           if isinstance(v, dict)],
            "clean": [str(s) for s in (blob.get("clean") or [])],
            "preference": (blob.get("preference")
                           if isinstance(blob.get("preference"), dict) else {}),
            "counterfactual": (
                blob.get("counterfactual")
                if isinstance(blob.get("counterfactual"), dict) else {}),
        }
    return None


def _parse_blob(stored: Any) -> List[dict]:
    """
    Pull the annotation list out of a stored image-annotation value.

    Accepts the ``{"_data": "<json>"}`` mapping the label store holds, a raw
    JSON string, or an already-parsed list, because different call sites reach
    this with the value at different stages of unwrapping.
    """
    value = stored
    if isinstance(value, dict):
        # The label store keys by Label objects; by the time it reaches here it
        # is usually {"_data": "<json>"}.
        if "_data" in value:
            value = value["_data"]
        else:
            for key, item in value.items():
                if getattr(key, "name", None) == "_data" or key == "_data":
                    value = item
                    break

    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return []

    if isinstance(value, list):
        return [obj for obj in value if isinstance(obj, dict)]
    if isinstance(value, dict):
        return [value]
    return []


def geometry_objects(scheme: Any, stored: Any,
                     img_w: float = 0, img_h: float = 0) -> List[dict]:
    """
    Canonical absolute-pixel objects for a stored geometry value.

    Falls back to the stored (normalized) objects when image dimensions are
    unknown; IoU between two annotators is scale-invariant, so comparisons stay
    valid as long as both sides are in the same space.
    """
    raw = _parse_blob(stored)
    if not raw:
        return []

    if img_w and img_h:
        try:
            from potato.export.cv_utils import normalize_annotation_object

            out = []
            for obj in raw:
                canonical = normalize_annotation_object(obj, img_w, img_h)
                if canonical:
                    out.append(_with_attributes(canonical, obj))
            return out
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not normalize geometry, using stored form: %s", exc)

    return [_with_attributes(_as_canonical(obj), obj) for obj in raw]


def _with_attributes(canonical: dict, obj: Any) -> dict:
    """Keep a shape's per-object attributes on its canonical form.

    The distance functions ignore the key; agreement over attributes reads it.
    Without it, every shape reaching the IAA report had lost its attributes on
    the way, and attribute agreement counted no values on real data.
    """
    attributes = obj.get("attributes") if isinstance(obj, dict) else None
    if isinstance(attributes, dict) and attributes:
        canonical["attributes"] = dict(attributes)
    return canonical


def _as_canonical(obj: dict) -> dict:
    """
    Shape a stored object like a canonical one, without rescaling.

    Only what the distance functions read: type, label, bbox, points, rle.
    """
    obj_type = obj.get("type")
    coords = obj.get("coordinates")
    canonical = {"type": obj_type, "label": obj.get("label")}

    if obj_type == "mask":
        canonical["rle"] = obj.get("rle") or {}
        return canonical

    if obj_type in ("keypoint_set", "cuboid_2d", "freeform"):
        # The generic branches below give a keypoint set no bbox (so OKS has
        # zero area and drops the visibility flags) and a cuboid's
        # {front, back} or a freeform's fabric path no geometry at all: each
        # scored 0 against an identical copy. cv_utils already reads all
        # three client shapes; a 1x1 "image" keeps them normalized.
        from potato.export.cv_utils import normalize_annotation_object

        full = normalize_annotation_object(obj, 1.0, 1.0)
        if full:
            for key in ("bbox", "points", "visibility", "front", "back"):
                if full.get(key) is not None:
                    canonical[key] = full[key]
        return canonical

    if obj_type == "rotated_bbox" and isinstance(coords, dict):
        # Its corners, as a polygon, built in pixel proportions (not straight
        # in normalized space, which would shear it on a non-square image).
        from potato.export.cv_utils import (polygon_to_bbox,
                                            rotated_box_normalized_corners)

        # An unusable box (bad angle, size or centre) has no corners, and
        # so overlaps nothing.
        canonical["points"] = rotated_box_normalized_corners(coords)
        if canonical["points"]:
            canonical["bbox"] = list(polygon_to_bbox(canonical["points"]))
        return canonical

    if obj_type == "ellipse" and isinstance(coords, dict):
        # Give the distance functions the polygon they expect. Without image
        # dimensions the approximation stays in normalized space, which is fine:
        # IoU is scale-invariant as long as both sides use the same space.
        from potato.export.cv_utils import ellipse_to_polygon

        canonical["points"] = ellipse_to_polygon(
            float(coords.get("cx", 0) or 0), float(coords.get("cy", 0) or 0),
            float(coords.get("rx", 0) or 0), float(coords.get("ry", 0) or 0),
            float(coords.get("angle", 0) or 0),
        )
        return canonical

    if isinstance(coords, dict) and "width" in coords:
        canonical["bbox"] = [coords.get("x", 0), coords.get("y", 0),
                             coords.get("width", 0), coords.get("height", 0)]
    elif isinstance(coords, list):
        canonical["points"] = [[p.get("x", 0), p.get("y", 0)]
                               for p in coords if isinstance(p, dict)]
    elif isinstance(coords, dict) and "x" in coords:
        canonical["points"] = [[coords.get("x", 0), coords.get("y", 0)]]
        canonical["bbox"] = [coords.get("x", 0), coords.get("y", 0), 0, 0]

    return canonical


#: Kinds whose stored dict is ``{sub-answer: the answer}`` rather than
#: ``{label: label}``. A ``constant_sum`` stores
#: ``{"Intervention": "30", "Outcome": "20", "Population": "50"}``: every
#: annotator produces the same three keys whatever they answered, so reading
#: the keys alone made three different distributions compare equal. The
#: comparable value is the (sub-answer, value) set.
_MATRIX_KIND = "matrix"

#: The one kind where order carries the answer, so its atoms compare as a
#: sequence rather than as a set.
_ORDERED_KIND = "ranking"


def _packed_atoms(scheme: Any, stored: Any):
    """Atoms for a type that stores the whole answer under one fixed key.

    ``hierarchical_multiselect`` stores
    ``{"selected_labels": "Annotation,People,Crowdworkers"}`` and ``ranking``
    stores ``{"rank_order": "..."}``. Reading the *keys* returns the literal
    string "selected_labels" for every annotator on every item. The IAA
    dispatcher already unpacks these; this is the same table, so the two
    readers cannot drift.

    Returns None when the scheme is not one of them.
    """
    try:
        from potato.server_utils.iaa.dispatcher import packed_answer
    except Exception:  # pragma: no cover - iaa is always importable in-tree
        return None
    try:
        return packed_answer(scheme if isinstance(scheme, dict) else {}, stored)
    except Exception:
        return None


def _schema_kind(scheme: Any):
    try:
        from potato.server_utils.iaa.dispatcher import classify_schema
        kind = classify_schema(scheme if isinstance(scheme, dict) else {})
        # SchemaKind is a str-Enum, but str() on it renders "SchemaKind.MATRIX"
        # from 3.11 on, so read `.value`.
        return str(getattr(kind, "value", kind))
    except Exception:  # pragma: no cover
        return ""


def comparable_value(scheme: Any, stored: Any) -> Any:
    """
    A value two annotators can be compared on.

    Geometry returns its object list, which is NOT hashable on purpose —
    callers must go through :func:`distance` rather than testing equality,
    because two annotators never draw identical pixels and exact comparison
    would report total disagreement.

    Everything else collapses to a hashable value that reflects **what was
    answered**, which depends on how the type stores it:

    ``{label: label}`` (radio, likert, multiselect, ...)
        the set of selected label names — the key is the answer.
    ``{one_fixed_key: whole answer}`` (hierarchical_multiselect, ranking,
    card_sort, conjoint, pairwise)
        the unpacked atoms; a set, except for ``ranking`` where the order is
        the answer.
    ``{sub-answer: value}`` (constant_sum, soft_label, multirate, bws)
        the set of (sub-answer, value) pairs.

    The last two used to return the key set, which is identical for every
    annotator on every item. Adjudication scored those schemes 1.0 whatever
    anyone answered, and because per-item agreement is the mean across
    schemes, real disagreements scored above the routing threshold and never
    reached the adjudicator.
    """
    if supports_geometry(scheme):
        return geometry_objects(scheme, stored)

    if supports_temporal(scheme):
        return temporal_segments(scheme, stored)

    if isinstance(stored, dict):
        packed = _packed_atoms(scheme, stored)
        if packed is not None:
            atoms = [str(a) for a in packed]
            kind = _schema_kind(scheme)
            return tuple(atoms) if kind == _ORDERED_KIND else frozenset(atoms)

        kind = _schema_kind(scheme)
        if kind == _MATRIX_KIND:
            # A zero allocation in constant_sum or soft_label is the same as
            # no allocation. Elsewhere 0 is a rating: multirate row x rated 0
            # is an answer, and dropping it made "rated 0" equal "skipped".
            empty = (_ZERO_IS_EMPTY if _annotation_type(scheme) in _ZERO_MEANS_NONE
                     else _MISSING)
            return frozenset(
                (str(k), str(v)) for k, v in stored.items()
                if not any(v is e or (type(v) is type(e) and v == e) for e in empty)
            )

        if kind == _CONTINUOUS_KIND:
            return _scalar_answer(stored)

        return frozenset(selected_labels(stored))
    if _schema_kind(scheme) == _CONTINUOUS_KIND:
        return _number(stored)
    return stored


#: Values that mean "no answer" for a matrix row.
_MISSING = (None, "", False)
#: ...plus zero, for the types where zero mass is the same as no mass.
_ZERO_IS_EMPTY = (None, "", False, 0, 0.0, "0")
_ZERO_MEANS_NONE = frozenset({"constant_sum", "soft_label"})

_CONTINUOUS_KIND = "continuous"


def _number(value: Any) -> Any:
    """``"7"``, ``7`` and ``7.0`` as one comparable value; anything else as is."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


def _scalar_answer(stored: Dict[str, Any]) -> Any:
    """The one number a slider, number or VAS stores as ``{label: value}``.

    The label is the scheme's fixed key ("slider", "number"), identical for
    every annotator, so reading the key set scored a slider at 1 and a slider
    at 10 as perfect agreement. The value is the answer.
    """
    values = [v for k, v in stored.items()
              if str(k) != "free_response" and v is not None and v != ""
              and not isinstance(v, bool)]
    if not values:
        return None
    return _number(values[-1])


def distance(scheme: Any, value_a: Any, value_b: Any,
             match_threshold: float = 0.5) -> Optional[float]:
    """
    Distance in [0, 1] between two annotators' values. ``None`` if undefined.

    For geometry this is ``1 - mean IoU over matched instances``, with unmatched
    instances counted as full disagreement — so an annotator who misses half the
    objects is penalized even if the boxes they did draw are perfect.
    """
    if not is_comparable(scheme):
        return None

    if supports_geometry(scheme):
        return _matched_set_distance(value_a, value_b, match_threshold)

    if supports_temporal(scheme):
        from potato.server_utils.iaa import geometry

        return _matched_set_distance(value_a, value_b, match_threshold,
                                     sim_fn=geometry.temporal_similarity)

    if value_a is None or value_b is None:
        return None
    return 0.0 if value_a == value_b else 1.0


def _matched_set_distance(objects_a: Any, objects_b: Any, threshold: float,
                          sim_fn=None) -> float:
    """
    Distance between two annotators' *sets* of objects on one item.

    Shared by 2D geometry and temporal segments — only the similarity function
    differs. Unmatched objects on either side count as full disagreement, so an
    annotator who misses half the objects scores low even when the ones they did
    mark are perfect.
    """
    from potato.server_utils.iaa import geometry

    a = objects_a if isinstance(objects_a, list) else []
    b = objects_b if isinstance(objects_b, list) else []

    if not a and not b:
        return 0.0  # both annotators say "nothing here", which is agreement
    if not a or not b:
        return 1.0

    matches, unmatched_a, unmatched_b = geometry.match_instances(
        a, b, threshold, sim_fn=sim_fn)

    # Every object on either side contributes: matched ones their similarity,
    # unmatched ones zero.
    total = len(matches) + len(unmatched_a) + len(unmatched_b)
    if total == 0:
        return 0.0

    # A match between different labels agrees on location but not identity.
    score = 0.0
    for i, j, similarity in matches:
        same_label = a[i].get("label") == b[j].get("label")
        score += similarity if same_label else similarity * 0.5

    return max(0.0, min(1.0, 1.0 - score / total))


def display_summary(scheme: Any, stored: Any, max_labels: int = 4) -> str:
    """
    A short human-readable summary of a stored value.

    Adjudication used to render every image annotation as "N annotation(s)",
    so two annotators who drew completely different things looked identical in
    the review queue. Naming the shapes and labels is what makes the card
    scannable.
    """
    if supports_temporal(scheme):
        segments = temporal_segments(scheme, stored)
        if not segments:
            return "no segments"
        total = sum(s["end"] - s["start"] for s in segments)
        labels: List[str] = []
        for seg in segments:
            if seg.get("label") and seg["label"] not in labels:
                labels.append(seg["label"])
        summary = (f"{len(segments)} segment{'' if len(segments) == 1 else 's'}"
                   f", {total:.1f}s")
        if labels:
            shown = labels[:max_labels]
            suffix = (f" +{len(labels) - len(shown)} more"
                      if len(labels) > len(shown) else "")
            summary += f" ({', '.join(shown)}{suffix})"
        return summary

    if not supports_geometry(scheme):
        if isinstance(stored, dict):
            selected = selected_labels(stored)
            return ", ".join(selected) if selected else "no selection"
        return str(stored) if stored is not None else "no annotation"

    objects = _parse_blob(stored)
    if not objects:
        return "no annotations"

    plural = {"bbox": "boxes", "polygon": "polygons", "mask": "masks",
              "landmark": "points", "freeform": "freeform shapes",
              "polyline": "polylines", "ellipse": "ellipses",
              "rotated_bbox": "rotated boxes"}
    singular = {"bbox": "box", "polygon": "polygon", "mask": "mask",
                "landmark": "point", "freeform": "freeform shape",
                "polyline": "polyline", "ellipse": "ellipse",
                "rotated_bbox": "rotated box"}

    counts: Dict[str, int] = {}
    labels: List[str] = []
    for obj in objects:
        obj_type = obj.get("type") or "shape"
        counts[obj_type] = counts.get(obj_type, 0) + 1
        label = obj.get("label")
        if label and label not in labels:
            labels.append(label)

    parts = [
        f"{n} {(singular if n == 1 else plural).get(t, t)}"
        for t, n in sorted(counts.items())
    ]
    summary = ", ".join(parts)

    if labels:
        shown = labels[:max_labels]
        suffix = f" +{len(labels) - len(shown)} more" if len(labels) > len(shown) else ""
        summary += f" ({', '.join(shown)}{suffix})"
    return summary


def resolve_adopted(scheme: Any, adopted: Sequence[dict],
                    annotations_by_user: Dict[str, Any]) -> List[dict]:
    """
    Turn an adjudicator's picks into real annotation objects.

    The adjudication UI records a decision as ``[{annotator, idx}, ...]`` —
    references, not geometry. Stored that way, the adjudicated result is
    unusable: no CV exporter can read it, and the reference breaks if the
    annotator's own work later changes. This resolves the references into the
    client-contract objects the rest of the pipeline expects.
    """
    if not adopted:
        return []

    cache: Dict[str, List[dict]] = {}
    resolved: List[dict] = []

    for pick in adopted:
        if not isinstance(pick, dict):
            continue
        user = pick.get("annotator")
        if user is None:
            continue

        if user not in cache:
            cache[user] = _parse_blob(annotations_by_user.get(user))

        objects = cache[user]
        try:
            index = int(pick.get("idx"))
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(objects):
            obj = dict(objects[index])
            # Keep provenance: who drew it, so a published dataset can say.
            obj.setdefault("_adopted_from", user)
            resolved.append(obj)
        else:
            logger.warning(
                "Adjudication adopted annotation %s from %s, which no longer exists",
                index, user)

    return resolved
