"""
Linking per-frame 3D detections into tracks, for point-cloud sequences.

A detector trained on single scans finds boxes frame by frame; an annotator
working on a sequence wants tracks. :func:`track` links them with the
simplest tracker that works on driving data (AB3DMOT's recipe without the
Kalman filter's covariance): each live track predicts where it will be from
its last two positions (constant velocity), each frame's detections are
matched to the predictions by centre distance on the ground plane within the
same label, and a detection nobody claims starts a track. A detection more
than ``max_distance`` from where the track's velocity puts it is not linked,
however many frames the track was missed for: the velocity already carries
the prediction across the gap. A track's second detection has no velocity to
go on, so an object that moves more than ``max_distance`` a frame is not
linked. A track missed on more than ``max_age`` frames in a
row ends, and one seen on fewer than ``min_hits`` frames (or on every frame,
when the sequence is shorter) is dropped as a stray detection.

Matching is done in world coordinates when the sequence has ego poses, so the
vehicle's own motion is not mistaken for the objects'. The result is the
sequence answer the viewer stores: every detection a keyframe of its track,
in the coordinates the item's boxes are stored in.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence


def _assign(cost: List[List[float]], limit: float) -> List[tuple]:
    """Pairs minimising total cost, each under ``limit``."""
    if not cost or not cost[0]:
        return []
    big = limit * 10 + 1.0
    try:
        from scipy.optimize import linear_sum_assignment
        rows, cols = linear_sum_assignment([[c if c <= limit else big for c in r]
                                            for r in cost])
        return [(r, c) for r, c in zip(rows.tolist(), cols.tolist()) if cost[r][c] <= limit]
    except ImportError:
        order = sorted((cost[i][j], i, j) for i in range(len(cost))
                       for j in range(len(cost[0])) if cost[i][j] <= limit)
        used_r, used_c, out = set(), set(), []
        for _c, i, j in order:
            if i not in used_r and j not in used_c:
                used_r.add(i)
                used_c.add(j)
                out.append((i, j))
        return out


def track(detections: Sequence[Sequence[Dict[str, Any]]], poses: Optional[list] = None,
          *, max_distance: float = 2.0, max_age: int = 2, min_hits: int = 2,
          prefix: str = "m") -> List[Dict[str, Any]]:
    """Tracks from per-frame detections.

    ``detections[k]`` holds frame k's boxes in that frame's sensor
    coordinates: ``{label, center, size, rotation, confidence?}``. With
    ``poses`` (sensor-to-world, one per frame) the output boxes are in world
    coordinates, as a sequence with poses stores them; without, in sensor
    coordinates. Returns stored objects: ``{type, label, frame, track_id,
    coordinates, confidence?}``.
    """
    from potato.export.spatial_utils import to_client_spatial_object
    from potato.media.poses import transform_object
    if poses and len(poses) < len(detections):
        raise ValueError("%d frame(s) of detections but %d pose(s)"
                         % (len(detections), len(poses)))
    for k, dets in enumerate(detections):
        for det in dets or []:
            missing = [f for f in ("label", "center", "size") if det.get(f) is None]
            if missing:
                raise ValueError("a detection on frame %d has no %s" % (k, ", ".join(missing)))
    min_hits = min(min_hits, max(1, len(detections)))
    tracks: List[Dict[str, Any]] = []
    for frame, dets in enumerate(detections):
        boxes = []
        for det in dets or []:
            det = dict(det, rotation=list(det.get("rotation") or (0.0, 0.0, 0.0, 1.0)))
            obj = {"center": list(det["center"]), "rotation": tuple(det["rotation"]),
                   "points": None}
            if poses:
                obj = transform_object(obj, poses[frame])
            boxes.append(dict(det, center=list(obj["center"]),
                              rotation=list(obj["rotation"])))
        # Missed on at most max_age frames since it was last seen.
        live = [t for t in tracks if frame - t["last"] - 1 <= max_age]
        predicted = []
        for t in live:
            h = t["history"]
            if len(h) >= 2:
                (f0, c0), (f1, c1) = h[-2], h[-1]
                step = (frame - f1) / max(1, f1 - f0)
                predicted.append([c1[i] + (c1[i] - c0[i]) * step for i in range(3)])
            else:
                predicted.append(h[-1][1])
        cost = [[(math.dist(predicted[i][:2], b["center"][:2])
                  if b["label"] == live[i]["label"] else math.inf)
                 for b in boxes] for i in range(len(live))]
        matched = _assign(cost, max_distance)
        claimed = set()
        for i, j in matched:
            live[i]["boxes"].append((frame, boxes[j]))
            live[i]["history"].append((frame, boxes[j]["center"]))
            live[i]["last"] = frame
            claimed.add(j)
        for j, b in enumerate(boxes):
            if j not in claimed:
                tracks.append({"label": b["label"], "boxes": [(frame, b)],
                               "history": [(frame, b["center"])], "last": frame})
    out: List[Dict[str, Any]] = []
    kept = [t for t in tracks if len(t["boxes"]) >= min_hits]
    for n, t in enumerate(kept):
        tid = f"{prefix}{n + 1}"
        for frame, b in t["boxes"]:
            obj = to_client_spatial_object(
                "cuboid_3d", str(b["label"]), track_id=tid,
                center=[round(float(v), 4) for v in b["center"]],
                size=[round(float(v), 4) for v in b["size"]],
                rotation=[round(float(v), 6) for v in b["rotation"]])
            if obj is None:
                continue
            obj["frame"] = frame
            obj["source"] = "model"
            if b.get("confidence") is not None:
                obj["confidence"] = round(float(b["confidence"]), 4)
            out.append(obj)
    out.sort(key=lambda o: (o["frame"], o["track_id"]))
    return out
