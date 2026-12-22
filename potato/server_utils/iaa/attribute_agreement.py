"""
Agreement over per-object attributes.

Two annotators who both drew the same car can still disagree about whether it
is partly occluded, and that disagreement is often where a driving or
detection dataset is least reliable. Every CV tool stores such attributes;
none reports whether the people filling them in agree.

For each attribute, the units are the objects two or more annotators drew in
the same place (matched by `geometry_agreement._matched_clusters`, the same
matching the classification alpha uses), and the values are what each of them
set. Krippendorff's alpha is computed at the level the attribute's type
implies, with raw percent agreement beside it, because a reader who has never
met chance correction needs to see what it corrected.

    select, bool   nominal
    number         interval
    multi          MASI distance over the chosen sets
    text           not scored (free text has no shared value space)

An object whose label the attribute does not apply to, or whose annotator left
the attribute blank, contributes no value for it.

A ``per_keyframe`` attribute on tracks changes along the track, so its units
are object-frames: for each matched cluster, every frame where any member's
value changes (its first keyframe, and each keyframe that sets the
attribute), with each member covering that frame contributing its value
there (``track_attributes``). A keyframe where nothing changed adds no unit,
so an attribute nobody changed is not inflated by keyframes drawn for the
box. The report says ``"unit": "object-frame"``.
"""

from __future__ import annotations

import math
from itertools import combinations
from typing import Any, Dict, List

from potato.server_utils.iaa.alpha import krippendorff_alpha

LEVELS = {"select": "nominal", "bool": "nominal", "number": "interval", "multi": "masi"}


def _value(definition: Dict[str, Any], raw: Any):
    """A hashable value at the right level, or None when there is none."""
    if raw is None or raw == "" or raw == []:
        return None
    kind = definition["type"]
    if kind == "multi":
        values = raw if isinstance(raw, list) else [raw]
        return frozenset(str(v) for v in values) or None
    if kind == "number":
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None
    if kind == "bool":
        if isinstance(raw, str):
            return raw.strip().lower() in ("true", "1", "yes")
        return bool(raw)
    return str(raw)


def _applies(definition: Dict[str, Any], label: Any) -> bool:
    labels = definition.get("labels")
    return labels is None or label in labels


def attribute_agreement(rows: Dict[str, Dict[str, List[dict]]],
                        definitions: List[Dict[str, Any]],
                        threshold: float = 0.5,
                        to_canonical=None, similarity=None,
                        attribute_steps=None) -> Dict[str, Dict[str, Any]]:
    """Per-attribute agreement over the objects annotators matched.

    Args:
        rows: ``{instance_id: {annotator: [client-shaped objects]}}``, the
            shape `_gather_blobs` produces for an image scheme.
        definitions: normalized attribute definitions
            (`schemas.object_attributes.normalize_attributes`).
        threshold: geometric similarity two shapes need to count as the same
            object.
        to_canonical: client object -> canonical object, or None to skip it.
            Image shapes by default; `spatial_canonical` for point clouds,
            `track_canonical` for video tracks.
        similarity: canonical a, b -> [0, 1]. `geometry.similarity` by
            default, which covers image shapes and 3D objects.
        attribute_steps: client object -> ``[(frame, attributes from then
            on)]``, for scoring ``per_keyframe`` attributes per frame. Without
            it (image shapes) every attribute is one value per object.

    Returns:
        ``{attribute name: {"level", "alpha", "percent_agreement",
        "n_objects", "n_annotators", ["note"]}}``. ``note`` says why alpha is
        undefined when it is, which the /admin/iaa table prints in its place.
    """
    from potato.server_utils.iaa import geometry_agreement as ga

    to_canonical = to_canonical or ga.canonical_object
    scored = [d for d in definitions if d.get("type") in LEVELS]
    long_format: Dict[str, List[tuple]] = {d["name"]: [] for d in scored}

    for instance_id, per_user in rows.items():
        canonical: Dict[str, List[dict]] = {}
        for annotator, objects in (per_user or {}).items():
            converted = []
            for obj in objects or []:
                shape = to_canonical(obj) if isinstance(obj, dict) else None
                if shape is None:
                    continue
                shape = dict(shape)
                # Carried on the canonical copy so a matched cluster still
                # knows what each annotator set; geometry ignores both keys.
                shape["_attributes"] = obj.get("attributes") or {}
                shape["_label"] = obj.get("label")
                if attribute_steps is not None:
                    shape["_steps"] = attribute_steps(obj)
                converted.append(shape)
            canonical[annotator] = converted

        for index, cluster in enumerate(ga._matched_clusters(canonical, threshold, similarity)):
            if len(cluster) < 2:
                continue
            unit = f"{instance_id}#{index}"
            for definition in scored:
                if definition.get("per_keyframe") and attribute_steps is not None:
                    long_format[definition["name"]].extend(
                        _per_frame_values(definition, cluster, unit))
                    continue
                values = []
                for annotator, shape in cluster.items():
                    if not _applies(definition, shape["_label"]):
                        continue
                    value = _value(definition, shape["_attributes"].get(definition["name"]))
                    if value is not None:
                        values.append((annotator, unit, value))
                if len(values) >= 2:
                    long_format[definition["name"]].extend(values)

    report: Dict[str, Dict[str, Any]] = {}
    for definition in definitions:
        name = definition["name"]
        if definition.get("type") not in LEVELS:
            report[name] = {"level": "not scored",
                            "note": ("a parent shape is a reference to another annotator's "
                                     "own shape, which is not scored"
                                     if definition.get("type") == "shape"
                                     else "free-text attributes are not scored")}
            continue
        rows_for = long_format[name]
        level = LEVELS[definition["type"]]
        units: Dict[str, List[Any]] = {}
        for _annotator, unit, value in rows_for:
            units.setdefault(unit, []).append(value)
        pairs = [(a, b) for values in units.values() for a, b in combinations(values, 2)]
        # alpha first: the /admin/iaa table captions the first measure with the
        # group's counts, and alpha is the number the row is for.
        entry: Dict[str, Any] = {
            "alpha": krippendorff_alpha(rows_for, level) if rows_for else float("nan"),
            "percent_agreement": (sum(1 for a, b in pairs if a == b) / len(pairs)
                                  if pairs else float("nan")),
            "n_objects": len(units),
            "n_annotators": len({a for a, _u, _v in rows_for}),
            "level": level,
        }
        if definition.get("per_keyframe") and attribute_steps is not None:
            entry["unit"] = "object-frame"
        if math.isnan(entry["alpha"]):
            if not rows_for:
                entry["note"] = (
                    "no object was matched across annotators with this attribute set "
                    "by two or more of them")
            elif len({v for _a, _u, v in rows_for}) < 2:
                entry["note"] = (
                    "every annotator gave the same value on every matched object, so "
                    "there is no variation for alpha to correct against. Perfect "
                    "agreement, not a failed computation.")
            else:
                entry["note"] = "too few matched objects for alpha to be defined"
        report[name] = entry
    return report


def _per_frame_values(definition, cluster, unit):
    """(annotator, unit@frame, value) for a per-keyframe attribute."""
    from potato.server_utils.track_attributes import value_at

    name = definition["name"]
    frames = set()
    for shape in cluster.values():
        previous = object()
        for frame, values in shape.get("_steps") or []:
            if values.get(name) != previous:      # this attribute changes here
                frames.add(frame)
                previous = values.get(name)
    out = []
    for frame in sorted(frames):
        values = []
        for annotator, shape in cluster.items():
            if not _applies(definition, shape["_label"]):
                continue
            if not (shape.get("start", frame) <= frame <= shape.get("end", frame)):
                continue
            value = _value(definition, value_at(shape.get("_steps") or [], definition["name"], frame))
            if value is not None:
                values.append((annotator, f"{unit}@{frame}", value))
        if len(values) >= 2:
            out.extend(values)
    return out


def video_track_steps(track: dict):
    from potato.server_utils.track_attributes import steps
    return steps(track)


def spatial_track_steps(obj: dict):
    """A point-cloud track's keyframes each carry their full attributes."""
    if obj.get("type") != "track3d":
        return []
    return [(frame, dict(kf.get("attributes") or {})) for frame, kf in obj.get("keyframes") or []]


# ---------------------------------------------------------------------------
# Point clouds and video tracks
# ---------------------------------------------------------------------------

def spatial_objects_with_attributes(stored: Any) -> List[dict]:
    """The client objects in a stored ``spatial_annotation`` value."""
    from potato.server_utils.annotation_values import _parse_blob
    return [o for o in _parse_blob(stored) if isinstance(o, dict)]


def spatial_canonical(obj: dict):
    from potato.export.spatial_utils import normalize_spatial_object
    return normalize_spatial_object(obj)


def spatial_tracks_with_attributes(stored: Any) -> List[dict]:
    """The objects of a stored point-cloud value, one per track on a sequence.

    A single cloud's objects come back as they are. On a sequence (objects
    with `frame` and `track_id`) each track is one object, since a track's
    attributes are one value across its keyframes.
    """
    from potato.export import spatial_sequences as ss
    from potato.server_utils.iaa.structured import _is_sequence

    objects = spatial_objects_with_attributes(stored)
    if not _is_sequence(objects):
        return objects
    first: Dict[str, dict] = {}
    for obj in objects:
        if obj.get("track_id") not in (None, ""):
            first.setdefault(str(obj["track_id"]), obj)
    return [{"type": "track3d", "track_id": tid, "label": first[tid].get("label"),
             "attributes": first[tid].get("attributes") or {}, "keyframes": keyframes}
            for tid, keyframes in ss.tracks(objects).items()]


def spatial_track_canonical(obj: dict):
    if obj.get("type") == "track3d":
        frames = [f for f, _ in obj["keyframes"]]
        return {"type": "track3d", "keyframes": obj["keyframes"],
                "start": min(frames), "end": max(frames)}
    return spatial_canonical(obj)


def spatial_track_similarity(a: dict, b: dict) -> float:
    """Temporal IoU of two 3D tracks times their mean 3D similarity.

    The 3D counterpart of `track_similarity`: compared at every keyframe
    either track has, interpolating the other, over the frames both span.
    """
    from potato.export.spatial_sequences import object_at
    from potato.server_utils.iaa import geometry

    if a.get("type") != "track3d" or b.get("type") != "track3d":
        if a.get("type") == "track3d" or b.get("type") == "track3d":
            return 0.0
        return geometry.similarity(a, b)
    overlap = min(a["end"], b["end"]) - max(a["start"], b["start"]) + 1
    if overlap <= 0:
        return 0.0
    temporal = overlap / (max(a["end"], b["end"]) - min(a["start"], b["start"]) + 1)
    sims = []
    for frame in sorted({f for f, _ in a["keyframes"]} | {f for f, _ in b["keyframes"]}):
        oa, ob = object_at(a["keyframes"], frame), object_at(b["keyframes"], frame)
        if oa and ob:
            sims.append(geometry.similarity(oa, ob))
    return temporal * sum(sims) / len(sims) if sims else 0.0


def track_objects(stored: Any) -> List[dict]:
    """The tracks in a stored ``video_annotation`` value, one dict each."""
    import json
    raw = stored.get("_data") if isinstance(stored, dict) and "_data" in stored else stored
    if isinstance(raw, dict) and "tracks" not in raw:
        raw = next((v for v in raw.values() if isinstance(v, str) and "tracks" in v), raw)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    tracks = raw.get("tracks") if isinstance(raw, dict) else None
    if isinstance(tracks, dict):
        tracks = list(tracks.values())
    return [t for t in tracks or [] if isinstance(t, dict)]


def track_canonical(track: dict):
    """A track as {type, frames: {frame: normalized box or None}, start, end}."""
    keyframes = track.get("keyframes") or {}
    frames = {}
    for key, kf in keyframes.items():
        try:
            frame = int(kf.get("frame", key)) if isinstance(kf, dict) else int(key)
        except (TypeError, ValueError):
            continue
        frames[frame] = (kf.get("bboxNorm") if isinstance(kf, dict) else None)
    if not frames:
        return None
    return {"type": "track", "frames": frames, "start": min(frames), "end": max(frames)}


def _box_at(frames: Dict[int, Any], frame: int):
    """Linearly interpolated normalized box at ``frame``, or None."""
    known = sorted(f for f, b in frames.items() if isinstance(b, dict))
    if not known or frame < known[0] or frame > known[-1]:
        return None
    if frame in frames and isinstance(frames[frame], dict):
        return frames[frame]
    before = max(f for f in known if f <= frame)
    after = min(f for f in known if f >= frame)
    a, b = frames[before], frames[after]
    t = (frame - before) / (after - before) if after != before else 0.0
    out = {k: a[k] + (b[k] - a[k]) * t for k in ("x", "y", "width", "height")}
    if isinstance(a.get("angle"), (int, float)) or isinstance(b.get("angle"), (int, float)):
        # The short way round, as the page interpolates it (tracking-interpolation.js).
        a0, a1 = float(a.get("angle") or 0.0), float(b.get("angle") or 0.0)
        # In (-180, 180], as the page turns it: exactly opposite goes clockwise.
        turn = (a1 - a0) % 360.0
        turn = turn - 360.0 if turn > 180.0 else turn
        out["angle"] = (a0 + turn * t) % 360.0
        out["aspect"] = a.get("aspect") or b.get("aspect")
    return out


def _turned_corners(box: dict, aspect: float):
    """A normalized video box's corners, x scaled by the picture's aspect so
    its angle (a turn in pixels) is a true rotation."""
    from potato.export.cv_utils import rotated_box_corners
    cx = (box["x"] + box["width"] / 2) * aspect
    cy = box["y"] + box["height"] / 2
    return rotated_box_corners(cx, cy, box["width"] * aspect, box["height"],
                               float(box.get("angle") or 0.0))


def _iou(a: dict, b: dict) -> float:
    if (a.get("angle") or 0) % 360 or (b.get("angle") or 0) % 360:
        # Rotated boxes (tracking_options.tools: rotated_bbox), compared as
        # polygons. Scaling x by the aspect keeps the ratio of areas.
        from potato.server_utils.iaa.geometry import iou_polygon
        aspect = float(a.get("aspect") or b.get("aspect") or 1.0)
        return iou_polygon(_turned_corners(a, aspect), _turned_corners(b, aspect))
    ax2, ay2 = a["x"] + a["width"], a["y"] + a["height"]
    bx2, by2 = b["x"] + b["width"], b["y"] + b["height"]
    w = max(0.0, min(ax2, bx2) - max(a["x"], b["x"]))
    h = max(0.0, min(ay2, by2) - max(a["y"], b["y"]))
    inter = w * h
    union = a["width"] * a["height"] + b["width"] * b["height"] - inter
    return inter / union if union > 0 else 0.0


def track_similarity(a: dict, b: dict) -> float:
    """How much two tracks are the same object, in [0, 1].

    The overlap of their frame ranges (temporal IoU) times the mean IoU of
    their normalized boxes at the keyframes either has. A pair with no frame
    where both have a normalized box scores 0: on time alone a car and a
    pedestrian tracked over the same frames would look identical, and their
    attributes would be compared as if they were one object. The report
    counts such tracks instead (`n_tracks_without_normalized_boxes`).
    """
    if not a or not b or a.get("type") != "track" or b.get("type") != "track":
        return 0.0
    overlap = min(a["end"], b["end"]) - max(a["start"], b["start"]) + 1
    if overlap <= 0:
        return 0.0
    span = max(a["end"], b["end"]) - min(a["start"], b["start"]) + 1
    temporal = overlap / span
    ious = []
    for frame in sorted(set(a["frames"]) | set(b["frames"])):
        box_a, box_b = _box_at(a["frames"], frame), _box_at(b["frames"], frame)
        if box_a and box_b:
            ious.append(_iou(box_a, box_b))
    if not ious:
        return 0.0
    return temporal * sum(ious) / len(ious)


def has_normalized_box(track: dict) -> bool:
    """Whether a stored track has a keyframe with a normalized box."""
    canonical = track_canonical(track) if isinstance(track, dict) else None
    return bool(canonical) and any(isinstance(b, dict) for b in canonical["frames"].values())


# ---------------------------------------------------------------------------
# Text spans
# ---------------------------------------------------------------------------

#: Two spans are the same span when their characters overlap by at least this
#: share of the characters either covers (Jaccard). Half, as for shapes: the
#: same claim with or without its final clause is one claim, and two claims
#: that share a few words are not.
SPAN_MATCH = 0.5


def span_object(span: Any) -> dict:
    """A stored span (a SpanAnnotation or its dict) as an object to match."""
    if callable(getattr(span, "to_dict", None)):
        span = span.to_dict()
    if not isinstance(span, dict):
        return {}
    return {"start": span.get("start"), "end": span.get("end"),
            "parts": [(p.get("start"), p.get("end"))
                      for p in span.get("additional_parts") or [] if isinstance(p, dict)],
            "target_field": span.get("target_field") or "",
            "label": span.get("name", span.get("label")),
            "attributes": span.get("attributes") or {}}


def span_canonical(obj: dict):
    """The characters a span covers and its field, or None for an unusable span."""
    try:
        ranges = [(int(obj["start"]), int(obj["end"]))]
        ranges += [(int(s), int(e)) for s, e in obj.get("parts") or []]
    except (KeyError, TypeError, ValueError):
        return None
    chars = frozenset(i for s, e in ranges for i in range(s, e))
    if not chars:
        return None
    return {"field": obj.get("target_field") or "", "chars": chars}


def span_similarity(a: dict, b: dict) -> float:
    """Character Jaccard of two spans in the same field; 0 across fields."""
    if not a or not b or a["field"] != b["field"]:
        return 0.0
    union = len(a["chars"] | b["chars"])
    return len(a["chars"] & b["chars"]) / union if union else 0.0


def span_attribute_report(scheme: Dict[str, Any],
                          rows: Dict[str, Dict[str, List[Any]]]) -> Dict[str, Dict[str, Any]]:
    """Attribute agreement for a span scheme.

    ``rows`` is ``{instance_id: {annotator: [stored spans]}}``, the shape the
    dispatcher's span gathering produces. Spans are matched by character
    overlap within one display field (`span_similarity` at `SPAN_MATCH`).
    """
    from potato.server_utils.schemas.object_attributes import scheme_definitions

    definitions = scheme_definitions(scheme)
    objects = {iid: {uid: [span_object(s) for s in spans or []]
                     for uid, spans in (per_user or {}).items()}
               for iid, per_user in (rows or {}).items()}
    return attribute_agreement(objects, definitions, SPAN_MATCH,
                               to_canonical=span_canonical,
                               similarity=span_similarity)
