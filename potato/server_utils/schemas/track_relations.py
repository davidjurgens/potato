"""Relations between two tracked objects in a video (scene graphs).

A video_annotation scheme in tracking mode can declare ``relations``: the
predicates that may hold between two tracks over a stretch of frames, such
as a grasper retracting the gallbladder from frame 120 to 310::

    relations:
      - name: retracts
        subject_labels: [grasper]       # omit for any track
        object_labels: [gallbladder]

The page (static/track-relations.js) stores each relation in the scheme's
answer as ``{id, subject, predicate, object, start_frame, end_frame}``, where
``subject`` and ``object`` are track ids.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional

KEYS = {"name", "subject_labels", "object_labels", "description"}
#: What a stored relation holds, and limits on how many and how far.
RELATION_KEYS = {"id", "subject", "predicate", "object", "start_frame", "end_frame"}
MAX_RELATIONS = 5000
MAX_FRAME = 10_000_000


def normalize_relations(raw: Any, label_names: List[str], where: str) -> List[Dict[str, Any]]:
    """The checked ``relations`` block; raises ValueError naming what to fix."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{where}.relations must be a non-empty list of {{name, ...}}")
    out, seen = [], set()
    for i, entry in enumerate(raw):
        at = f"{where}.relations[{i}]"
        if not isinstance(entry, dict):
            raise ValueError(f"{at} must be a mapping with a name")
        unknown = sorted(set(entry) - KEYS)
        if unknown:
            raise ValueError(f"{at} has unknown key(s) {unknown}; accepted: {sorted(KEYS)}")
        name = str(entry.get("name") or "").strip()
        if not name:
            raise ValueError(f"{at} needs a name")
        if name in seen:
            raise ValueError(f"{at}: relation '{name}' is defined twice")
        seen.add(name)
        rel = {"name": name}
        for side in ("subject_labels", "object_labels"):
            labels = entry.get(side)
            if labels is None:
                continue
            if not isinstance(labels, list) or not labels:
                raise ValueError(f"{at}.{side} must be a non-empty list of label names")
            missing = [str(l) for l in labels if str(l) not in label_names]
            if missing:
                raise ValueError(f"{at}.{side} names {missing}, not among the scheme's labels")
            rel[side] = [str(l) for l in labels]
        if entry.get("description"):
            rel["description"] = str(entry["description"])
        out.append(rel)
    return out


def answer_problem(scheme: Dict[str, Any], value: Any) -> Optional[str]:
    """Why the relations in a saved video answer cannot be stored, or None."""
    try:
        answer = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return None       # not this module's to judge; other checks own the blob
    if not isinstance(answer, dict) or "relations" not in answer:
        return None
    relations = answer["relations"]
    if not isinstance(relations, list):
        return "relations must be a list"
    if len(relations) > MAX_RELATIONS:
        return f"an answer holds at most {MAX_RELATIONS} relations"
    defs = {r.get("name"): r for r in scheme.get("relations") or [] if isinstance(r, dict)}
    tracks = answer.get("tracks") if isinstance(answer.get("tracks"), dict) else {}

    def frame(v):
        return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= MAX_FRAME
    seen = set()
    for n, rel in enumerate(relations, start=1):
        if not isinstance(rel, dict):
            return f"relation {n} must be an object"
        where = f"relation {n} ({rel.get('predicate')!r})"
        extra = sorted(set(rel) - RELATION_KEYS)
        if extra:
            return f"{where} has unknown keys {extra}"
        rel_id = rel.get("id")
        if not isinstance(rel_id, str) or not rel_id or len(rel_id) > 100:
            return f"{where} needs an id"
        if rel_id in seen:
            return f"{where} repeats the id {rel_id!r}"
        seen.add(rel_id)
        definition = defs.get(rel.get("predicate"))
        if definition is None:
            return f"{where}: the predicate is not one of the scheme's relations"
        if not frame(rel.get("start_frame")) or not frame(rel.get("end_frame")) \
                or rel["end_frame"] < rel["start_frame"]:
            return f"{where} needs whole start_frame <= end_frame, at most {MAX_FRAME}"
        for side in ("subject", "object"):
            track_id = rel.get(side)
            if not isinstance(track_id, str) or track_id not in tracks:
                return f"{where}: its {side} is not a track in this answer"
            allowed = definition.get(f"{side}_labels")
            label = (tracks[track_id] or {}).get("label") if isinstance(tracks[track_id], dict) else None
            if allowed and label not in allowed:
                return (f"{where}: its {side} is a {label!r} track; this relation takes "
                        f"{', '.join(allowed)}")
        if rel["subject"] == rel["object"]:
            return f"{where} joins a track to itself"
    return None


def stored_answer(stored: Any) -> Dict[str, Any]:
    """The parsed answer blob from a stored video_annotation value, or {}.

    The value is stored as ``{"_data": "<json>"}`` (or another label key
    holding the JSON string), or as the JSON string itself.
    """
    raw = stored.get("_data") if isinstance(stored, dict) and "_data" in stored else stored
    if isinstance(raw, dict) and "tracks" not in raw and "relations" not in raw:
        raw = next((v for v in raw.values()
                    if isinstance(v, str) and ("tracks" in v or "relations" in v)), raw)
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def track_frame_range(track: Dict[str, Any]) -> Optional[tuple]:
    """(first, last) keyframe of a stored track, or None when it has none."""
    frames = []
    for key, kf in (track.get("keyframes") or {}).items():
        try:
            frames.append(int(kf.get("frame", key)) if isinstance(kf, dict) else int(key))
        except (TypeError, ValueError):
            continue
    return (min(frames), max(frames)) if frames else None


def relations_of(stored: Any) -> List[Dict[str, Any]]:
    """The well-formed relations in a stored answer, with each side's label.

    Each is ``{id, subject, subject_label, predicate, object, object_label,
    start_frame, end_frame}``. A relation naming a track the answer does not
    have is left out.
    """
    answer = stored_answer(stored)
    tracks = answer.get("tracks") if isinstance(answer.get("tracks"), dict) else {}
    out = []
    for rel in answer.get("relations") or []:
        if not isinstance(rel, dict):
            continue
        subject, obj = rel.get("subject"), rel.get("object")
        if not (isinstance(subject, str) and isinstance(obj, str)
                and isinstance(tracks.get(subject), dict) and isinstance(tracks.get(obj), dict)):
            continue
        start, end = rel.get("start_frame"), rel.get("end_frame")
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (start, end)):
            continue
        out.append({"id": rel.get("id"), "subject": subject,
                    "subject_label": tracks[subject].get("label"),
                    "predicate": rel.get("predicate"), "object": obj,
                    "object_label": tracks[obj].get("label"),
                    "start_frame": start, "end_frame": end})
    return out
