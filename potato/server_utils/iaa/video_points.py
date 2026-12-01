"""Agreement on points marked on video frames, as a distance.

Two annotators who both clicked "the blur on the left cheek" will not land on
the same pixel, and a similarity with a cutoff (``geometry.similarity`` for
landmarks falls to 0 at 5% of the picture) scores every pair further apart
than the cutoff the same 0, so it cannot say how far apart they are. This
reports the distance itself, in fractions of the picture, as the grounding
report does for pointing (``iaa/grounding.py``): 0 is the same spot, and there
is no ceiling.

Points are paired one-to-one per item and per pair of annotators:

* **Marks** (frame and keyframe points): two marks can pair when they have the
  same label and lie within ``tolerance_frames`` frames of each other (the
  scheme's ``point_fade_frames``, 5 when unset: the frames a point stays drawn
  on either side of its own). Among those, the pairing with the least total
  distance wins.
* **Point tracks**: two tracks can pair when they have the same label and
  their frame spans overlap. A pair's distance is the mean distance between
  the two points over the shared frames, each interpolated as the page draws
  it.

Points left without a partner are counted (``n_unmatched``), not given a
distance: a missing point is a disagreement about whether something is there,
which a distance cannot express.
"""

from __future__ import annotations

import itertools
import math
from typing import Any, Dict, List, Optional, Sequence

from potato.server_utils.video_points import point_marks, point_tracks, track_point_at

#: Default frame window for pairing marks; the page's default fade.
DEFAULT_TOLERANCE_FRAMES = 5


def _assign(costs: List[List[Optional[float]]]) -> List[tuple]:
    """Least-total-cost one-to-one pairs ``(i, j)``; None marks a forbidden pair."""
    if not costs or not costs[0]:
        return []
    big = 1e9
    matrix = [[big if c is None else c for c in row] for row in costs]
    try:
        from scipy.optimize import linear_sum_assignment
        rows, cols = linear_sum_assignment(matrix)
        pairs = list(zip(rows.tolist(), cols.tolist()))
    except ImportError:  # pragma: no cover - scipy is a dependency
        pairs, used_i, used_j = [], set(), set()
        cells = sorted((matrix[i][j], i, j) for i in range(len(matrix))
                       for j in range(len(matrix[0])))
        for _cost, i, j in cells:
            if i not in used_i and j not in used_j:
                pairs.append((i, j))
                used_i.add(i)
                used_j.add(j)
    return [(i, j) for i, j in pairs if costs[i][j] is not None]


def mark_distances(a: Sequence[dict], b: Sequence[dict], tolerance_frames: int):
    """(distances of paired marks, number left unpaired on either side)."""
    costs = [[(math.hypot(p["x"] - q["x"], p["y"] - q["y"])
               if p["label"] == q["label"] and abs(p["frame"] - q["frame"]) <= tolerance_frames
               else None) for q in b] for p in a]
    pairs = _assign(costs)
    return [costs[i][j] for i, j in pairs], len(a) + len(b) - 2 * len(pairs)


def track_distance(a: dict, b: dict) -> Optional[float]:
    """Mean distance between two point tracks over the frames both span, or None."""
    start = max(a["keyframes"][0][0], b["keyframes"][0][0])
    end = min(a["keyframes"][-1][0], b["keyframes"][-1][0])
    if end < start:
        return None
    total = 0.0
    for frame in range(start, end + 1):
        pa, pb = track_point_at(a, frame), track_point_at(b, frame)
        total += math.hypot(pa[0] - pb[0], pa[1] - pb[1])
    return total / (end - start + 1)


def track_distances(a: Sequence[dict], b: Sequence[dict]):
    """(distances of paired tracks, number left unpaired on either side)."""
    costs = [[(track_distance(p, q) if p["label"] == q["label"] else None) for q in b]
             for p in a]
    pairs = _assign(costs)
    return [costs[i][j] for i, j in pairs], len(a) + len(b) - 2 * len(pairs)


def _median(values: List[float]) -> float:
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def _section(distances: List[float], unmatched: int, **extra) -> Dict[str, Any]:
    section = {
        # Named distances, not agreement: 0 is perfect and there is no upper
        # bound of 1 (presentation.py bands these as lower-is-better).
        "mean_pairwise_distance": (sum(distances) / len(distances)) if distances
        else float("nan"),
        "median_pairwise_distance": _median(distances) if distances else float("nan"),
        "n_pairs_compared": len(distances),
        "n_unmatched": unmatched,
    }
    section.update(extra)
    return section


def video_point_report(rows: Dict[str, Dict[str, Any]],
                       scheme: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Distance agreement over a video scheme's points, or None with no points.

    ``rows`` is ``{item_id: {user_id: stored value}}`` as ``_gather_raw`` gives.
    """
    scheme = scheme or {}
    tolerance = scheme.get("point_fade_frames", DEFAULT_TOLERANCE_FRAMES)
    if isinstance(tolerance, bool) or not isinstance(tolerance, int) or tolerance < 0:
        tolerance = DEFAULT_TOLERANCE_FRAMES

    mark_d: List[float] = []
    track_d: List[float] = []
    mark_unmatched = track_unmatched = 0
    any_marks = any_tracks = False
    for per_user in rows.values():
        marks = {uid: point_marks(v) for uid, v in per_user.items()}
        tracks = {uid: point_tracks(v) for uid, v in per_user.items()}
        any_marks = any_marks or any(marks.values())
        any_tracks = any_tracks or any(tracks.values())
        for ua, ub in itertools.combinations(sorted(per_user), 2):
            if marks[ua] or marks[ub]:
                d, missing = mark_distances(marks[ua], marks[ub], tolerance)
                mark_d += d
                mark_unmatched += missing
            if tracks[ua] or tracks[ub]:
                d, missing = track_distances(tracks[ua], tracks[ub])
                track_d += d
                track_unmatched += missing
    if not (any_marks or any_tracks):
        return None
    report: Dict[str, Any] = {}
    if any_marks:
        report["marks"] = _section(mark_d, mark_unmatched, tolerance_frames=tolerance)
    if any_tracks:
        report["tracks"] = _section(track_d, track_unmatched)
    return report
