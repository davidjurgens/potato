"""
Automatic checks on point-cloud sequence annotations.

Each check looks for a mistake that is easy to make in a long sequence and
hard to see one frame at a time. A finding is a question for the annotator,
not a verdict: a trailer really can change length, and an object can be
empty in a sparse sweep.

* ``size_drift``: a track's box changes size between keyframes by more than
  ``size_tolerance`` (10%) in length, width or height. Most tracked objects
  are rigid, so a size that varies usually means one keyframe was drawn
  loosely.
* ``heading_flip``: consecutive keyframes of a track, at most
  ``flip_max_frames`` (10) frames apart, differ in heading by more than
  ``flip_degrees`` (150). The usual cause is a box drawn facing backwards on
  one keyframe, which interpolation then spins through; over a longer gap it
  can be a real U-turn.
* ``jump``: a track's centre moves further (in 3D) between consecutive
  keyframes than ``max_step_m`` (5 m) times the frames between them.
* ``fragment``: a track ends and a track of the same label starts within
  ``fragment_frames`` (5) frames, within ``fragment_distance_m`` (2 m) of
  where the first one was heading: probably one object split into two
  tracks.
* ``empty_box``: a keyframe's box holds fewer than ``min_points`` (1) points
  of that frame's cloud (0 turns the check off). It needs the clouds, so it
  runs only when ``points_of`` is given, and reads them one frame at a time.
  A frame with no pose in a sequence that has poses is skipped.

Boxes are compared in the coordinates they are stored in, which with ego
poses is the world frame (``potato/media/poses.py``). Without poses they are
in the moving sensor's frame, so a vehicle's own motion can make a parked
object look like it jumps or splits. Fragment distances are on the ground
plane (x, y). At most :data:`MAX_OBJECTS` boxes are checked.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Sequence

DEFAULTS = {"size_tolerance": 0.10, "flip_degrees": 150.0, "flip_max_frames": 10,
            "max_step_m": 5.0, "fragment_frames": 5, "fragment_distance_m": 2.0,
            "min_points": 1}
#: The most boxes one check reads. The empty-box check counts every point of a
#: keyframe's cloud for each box on it, so the work grows with both.
MAX_OBJECTS = 2000


def _settings(settings: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The defaults, with each given setting used only when it is a number."""
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        value = (settings or {}).get(key)
        try:
            number = type(default)(value) if value is not None else default
        except (TypeError, ValueError, OverflowError):
            number = default
        if isinstance(number, float) and not math.isfinite(number):
            number = default
        out[key] = number
    return out

CHECKS = ("size_drift", "heading_flip", "jump", "fragment", "empty_box")


def _yaw(q: Sequence[float]) -> float:
    x, y, z, w = q
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def _flag(check: str, track: str, frame: int, message: str, params: Dict[str, Any],
          **extra) -> Dict[str, Any]:
    """A finding. ``message`` is English, for the API and logs; ``params``
    fill the page's translated template for ``check`` (``pc_check_<check>``)."""
    return dict({"check": check, "track_id": track, "frame": frame, "message": message,
                 "params": params}, **extra)


def points_in_box(points, box: Dict[str, Any]) -> int:
    """How many of *points* (an ``(N, 3+)`` array) lie inside the oriented
    *box* ``{center, size, rotation}``."""
    import numpy as np
    from potato.media.poses import quat_to_matrix as quaternion_to_matrix
    if points is None or len(points) == 0:
        return 0
    r = np.array(quaternion_to_matrix(box["rotation"]), dtype=float)
    local = (np.asarray(points, dtype=float)[:, :3] - np.asarray(box["center"], dtype=float)) @ r
    half = np.asarray(box["size"], dtype=float) / 2.0
    return int(np.count_nonzero(np.all(np.abs(local) <= half + 1e-9, axis=1)))


def check_sequence(objects: Sequence[Dict[str, Any]], *, n_frames: Optional[int] = None,
                   poses: Optional[list] = None,
                   points_of: Optional[Callable[[int], Any]] = None,
                   settings: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Findings for a stored sequence answer, in frame order.

    ``points_of(frame)`` returns that frame's points in the sensor frame (an
    ``(N, 3+)`` array) or None when the cloud cannot be read; with ``poses``
    the boxes are moved into each frame's sensor coordinates first."""
    from potato.export.spatial_sequences import tracks as group_tracks
    from potato.media.poses import to_sensor
    s = _settings(settings)
    boxes = [o for o in objects or [] if isinstance(o, dict) and o.get("type") == "cuboid_3d"]
    if len(boxes) > MAX_OBJECTS:
        raise ValueError(f"{len(boxes)} boxes is more than the {MAX_OBJECTS} one check reads")
    by_track = group_tracks(boxes)
    if n_frames is not None:
        by_track = {t: [(f, o) for f, o in ks if 0 <= f < n_frames]
                    for t, ks in by_track.items()}
    out: List[Dict[str, Any]] = []
    flip = math.radians(float(s["flip_degrees"]))
    for tid, keys in by_track.items():
        keys = [(f, o) for f, o in keys if o.get("center") is not None and o.get("size")]
        if not keys:
            continue
        # Size drift: the spread of each dimension over the keyframes.
        for axis, name in enumerate(("length", "width", "height")):
            vals = [float(o["size"][axis]) for _f, o in keys]
            lo, hi = min(vals), max(vals)
            if lo > 0 and hi / lo - 1 > float(s["size_tolerance"]):
                # The keyframe furthest from the track's usual (median) size.
                median = sorted(vals)[len(vals) // 2]
                odd = max(range(len(vals)), key=lambda i: abs(vals[i] - median))
                frame = keys[odd][0]
                pct = f"{100 * (hi / lo - 1):.0f}"
                out.append(_flag("size_drift", tid, frame,
                                 f"{name} varies {lo:.2f}-{hi:.2f} m ({pct}%) across "
                                 "keyframes",
                                 {"dimension": name, "lo": f"{lo:.2f}", "hi": f"{hi:.2f}",
                                  "pct": pct}))
        for (f0, a), (f1, b) in zip(keys, keys[1:]):
            d = abs(_yaw(a["rotation"]) - _yaw(b["rotation"])) % (2 * math.pi)
            d = min(d, 2 * math.pi - d)
            if d > flip and f1 - f0 <= int(s["flip_max_frames"]):
                deg = f"{math.degrees(d):.0f}"
                out.append(_flag("heading_flip", tid, f1,
                                 f"heading turns {deg} degrees since frame {f0 + 1}",
                                 {"degrees": deg, "since": f0 + 1}))
            step = math.dist(a["center"][:3], b["center"][:3]) / max(1, f1 - f0)
            if step > float(s["max_step_m"]):
                out.append(_flag("jump", tid, f1,
                                 f"moves {step:.1f} m a frame since frame {f0 + 1}",
                                 {"metres": f"{step:.1f}", "since": f0 + 1}))
    if points_of is not None and int(s["min_points"]) > 0:
        # Frame by frame, so one cloud is held at a time however many boxes.
        by_frame: Dict[int, List] = {}
        for tid, keys in by_track.items():
            for f, o in keys:
                if o.get("center") is not None and o.get("size"):
                    by_frame.setdefault(f, []).append((tid, o))
        for f in sorted(by_frame):
            if poses and f >= len(poses):
                continue        # no pose: the world box and the sensor cloud differ
            try:
                pts = points_of(f)
            except (ValueError, TypeError, OSError):
                continue        # a cloud that cannot be read
            if pts is None:
                continue
            for tid, o in by_frame[f]:
                box = to_sensor(dict(o), poses[f]) if poses else o
                try:
                    n = points_in_box(pts, box)
                except (ValueError, TypeError, IndexError):
                    break       # not an N x 3 cloud: nothing on this frame can be counted
                if n < int(s["min_points"]):
                    out.append(_flag("empty_box", tid, f,
                                     f"the box holds {n} point(s) of frame {f + 1}'s cloud",
                                     {"n": n}, points=n))
            pts = None
    # Fragments: a track that ends where a same-label track starts.
    ends = []
    for tid, keys in by_track.items():
        if keys:
            ends.append((tid, keys))
    for tid_a, ka in ends:
        fa, a = ka[-1]
        vel = [0.0, 0.0, 0.0]
        if len(ka) > 1:
            fp, p = ka[-2]
            vel = [(x - y) / max(1, fa - fp) for x, y in zip(a["center"], p["center"])]
        for tid_b, kb in ends:
            if tid_b == tid_a or kb[0][1].get("label") != a.get("label"):
                continue
            fb, b = kb[0]
            gap = fb - fa
            if not 1 <= gap <= int(s["fragment_frames"]):
                continue
            expected = [c + v * gap for c, v in zip(a["center"], vel)]
            dist = math.dist(expected[:2], b["center"][:2])
            if dist <= float(s["fragment_distance_m"]):
                out.append(_flag("fragment", tid_b, fb,
                                 f"starts {gap} frame(s) after track {tid_a} ends, "
                                 f"{dist:.1f} m from where it was heading: the same object?",
                                 {"gap": gap, "other": tid_a, "metres": f"{dist:.1f}"},
                                 other_track=tid_a))
    out.sort(key=lambda f: (f["frame"], f["check"], str(f["track_id"])))
    return out


def cloud_reader(config: Dict[str, Any], frames: Sequence[str]) -> Callable[[int], Any]:
    """``points_of(frame)`` for an item's frames: each cloud read in full from
    the media directory, through the media route's path guard, with its
    origin added back. A frame that is a URL, outside the media directory or
    unreadable gives None."""
    import numpy as np
    from potato.media.paths import resolve_media_path
    from potato.media.pointcloud import PointCloudError, read_point_cloud

    def points_of(frame: int):
        # Not cached: the checks ask for each frame once, in order.
        pts = None
        if 0 <= frame < len(frames) and "://" not in str(frames[frame]):
            _media_dir, resolved = resolve_media_path(config, str(frames[frame]),
                                                      context="Annotation checks")
            if resolved:
                try:
                    cloud = read_point_cloud(str(resolved), max_points=0)
                    pts = np.frombuffer(cloud.positions, dtype=np.float32).reshape(-1, 3)
                    pts = pts.astype(float) + np.asarray(cloud.origin or (0.0, 0.0, 0.0))
                except (PointCloudError, OSError, ValueError):
                    pts = None
        return pts
    return points_of
