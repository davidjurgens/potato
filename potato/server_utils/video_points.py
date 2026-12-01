"""Points on video frames, read out of a stored ``video_annotation`` value.

A video scheme stores one JSON blob (``{"_data": "<json>"}``). Points live in
three places in it, one per mode that makes them:

``frame_annotations``
    With ``point_marks: true`` in frame or combined mode, one entry per point,
    keyed by the entry's own id: ``{id, frame, time, label, color, x, y}``.
    Without ``point_marks`` the entries are keyed by frame and carry no
    ``x``/``y``; they are frame labels, not points, and are skipped here.

``keyframes``
    With ``point_marks: true`` in keyframe or combined mode, each keyframe
    gains ``x`` and ``y``.

``tracks``
    A point track (``tracking_options.tools`` includes ``point``) has
    keyframes ``{frame, time, type: "point", xNorm, yNorm}``. Between
    keyframes the point moves in a straight line, as on the page
    (tracking-interpolation.js), or holds for ``interpolation: constant``.

Every ``x``/``y`` is a fraction of the video picture, 0 to 1 from its top-left
corner, whatever the annotator's window size. The letterbox bars beside the
picture are not part of it.

The exporter (``potato/export/video_points_exporter.py``), the agreement
report (``potato/server_utils/iaa/video_points.py``) and the prelabel check
(``prelabel_values.py``) all read points through this module.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional, Tuple


def parse_blob(stored: Any) -> Dict[str, Any]:
    """The blob as a dict, from ``{"_data": json}``, a JSON string or a dict."""
    value = stored
    if isinstance(value, dict) and "_data" in value:
        value = value["_data"]
    elif isinstance(value, dict) and not any(
            k in value for k in ("frame_annotations", "keyframes", "tracks", "segments")):
        # The label store keyed by Label objects.
        for key, item in value.items():
            if getattr(key, "name", None) == "_data":
                value = item
                break
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    return value if isinstance(value, dict) else {}


def _unit(value: Any) -> Optional[float]:
    """A finite number in [0, 1], or None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if isinstance(value, bool) or not math.isfinite(number) or not 0.0 <= number <= 1.0:
        return None
    return number


def _frame(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 and not isinstance(value, bool) else None


def _time(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def point_marks(stored: Any) -> List[Dict[str, Any]]:
    """Frame and keyframe points: ``[{kind, id, frame, time, x, y, label}]``.

    Sorted by frame. Entries with no point, or a point off the picture, are
    left out.
    """
    blob = parse_blob(stored)
    out: List[Dict[str, Any]] = []
    frames = blob.get("frame_annotations")
    sources: List[Tuple[str, Any]] = []
    if isinstance(frames, dict):
        sources += [("frame", entry) for entry in frames.values()]
    keyframes = blob.get("keyframes")
    if isinstance(keyframes, list):
        sources += [("keyframe", entry) for entry in keyframes]
    for kind, entry in sources:
        if not isinstance(entry, dict):
            continue
        x, y, frame = _unit(entry.get("x")), _unit(entry.get("y")), _frame(entry.get("frame"))
        if x is None or y is None or frame is None:
            continue
        out.append({"kind": kind, "id": str(entry.get("id") or ""), "frame": frame,
                    "time": _time(entry.get("time")), "x": x, "y": y,
                    "label": "" if entry.get("label") is None else str(entry["label"])})
    out.sort(key=lambda p: (p["frame"], p["kind"], p["id"]))
    return out


def is_point_keyframe(keyframe: Any) -> bool:
    """A tracking keyframe that is a point rather than a box or outline."""
    if not isinstance(keyframe, dict):
        return False
    if keyframe.get("type") == "point":
        return True
    return (keyframe.get("type") in (None, "") and "bbox" not in keyframe
            and "bboxNorm" not in keyframe and "xNorm" in keyframe and "yNorm" in keyframe)


def point_tracks(stored: Any) -> List[Dict[str, Any]]:
    """Point tracks: ``[{id, label, interpolation, keyframes: [(frame, time, x, y)]}]``.

    Only tracks whose keyframes are all points; a box track is not here.
    Keyframes are sorted by frame.
    """
    blob = parse_blob(stored)
    tracks = blob.get("tracks")
    if isinstance(tracks, dict):
        tracks = list(tracks.values())
    out = []
    for track in tracks or []:
        if not isinstance(track, dict):
            continue
        raw = track.get("keyframes") or {}
        if not isinstance(raw, dict) or not raw:
            continue
        if not all(is_point_keyframe(kf) for kf in raw.values()):
            continue
        keyframes = []
        for key, kf in raw.items():
            frame = _frame(kf.get("frame", key))
            x, y = _unit(kf.get("xNorm")), _unit(kf.get("yNorm"))
            if frame is None or x is None or y is None:
                continue
            keyframes.append((frame, _time(kf.get("time")), x, y))
        if not keyframes:
            continue
        keyframes.sort(key=lambda k: k[0])
        out.append({"id": str(track.get("id") or ""),
                    "label": "" if track.get("label") is None else str(track["label"]),
                    "interpolation": track.get("interpolation") or "linear",
                    "keyframes": keyframes})
    return out


def track_point_at(track: Dict[str, Any], frame: int) -> Optional[Tuple[float, float]]:
    """A point track's (x, y) at ``frame``, or None outside its keyframes.

    Linear between keyframes, held for ``interpolation: constant``: what the
    page draws. A track with one keyframe is only at that frame.
    """
    keyframes = track.get("keyframes") or []
    if not keyframes or frame < keyframes[0][0] or frame > keyframes[-1][0]:
        return None
    before = max((k for k in keyframes if k[0] <= frame), key=lambda k: k[0])
    after = min((k for k in keyframes if k[0] >= frame), key=lambda k: k[0])
    if after[0] == before[0] or track.get("interpolation") == "constant":
        return before[2], before[3]
    t = (frame - before[0]) / (after[0] - before[0])
    return (before[2] + (after[2] - before[2]) * t,
            before[3] + (after[3] - before[3]) * t)


def count_point_marks_and_tracks(stored: Any) -> Tuple[int, int]:
    """(point marks, point tracks) in a stored value, for readers that skip them."""
    return len(point_marks(stored)), len(point_tracks(stored))
