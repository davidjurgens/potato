"""
Per-frame ego poses for point-cloud sequences.

A lidar sequence is recorded from a moving vehicle: each frame's points are
in that frame's sensor coordinates. Without the vehicle's pose a parked car
drifts across the screen as the vehicle drives past it, and a track
interpolated between two keyframes cuts the corner the vehicle turned. With a
pose per frame the viewer moves every frame's points into one world frame, so
annotations, and the interpolation between keyframes, are in world
coordinates; exporters that want sensor coordinates (KITTI tracking, camera
projection) move each frame's objects back with the inverse pose.

A pose maps sensor coordinates to world coordinates. Accepted forms, per
frame:

- a 4 x 4 matrix (nested lists, or 16 numbers row by row);
- a 3 x 4 matrix (12 numbers, as in KITTI's ``poses.txt``);
- ``{"translation": [x, y, z], "rotation": [w, x, y, z]}`` (nuScenes
  ``ego_pose``; ``rotation`` is scalar-first);
- ``{"translation": [x, y, z], "quaternion": [x, y, z, w]}`` (scalar-last,
  Potato's own cuboid order).

Poses come from the cloud field (``{"frames": [...], "poses": [...]}``) or
from the item field a scheme's ``pose_field`` names. Pure Python: no numpy.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

Matrix = List[List[float]]


class PoseError(ValueError):
    """A pose that is not one of the accepted forms."""


def _num(v: Any) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        # Text is refused as the viewer refuses it: a pose one side reads
        # and the other ignores puts the boxes in two different places.
        raise PoseError("a pose holds numbers")
    f = float(v)
    if not math.isfinite(f):
        raise PoseError("a pose holds a non-finite number")
    return f


def quat_to_matrix(q: Sequence[float]) -> Matrix:
    """A rotation matrix from a scalar-last unit quaternion (x, y, z, w)."""
    x, y, z, w = (float(v) for v in q)
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n == 0:
        raise PoseError("a rotation quaternion of length 0")
    x, y, z, w = x / n, y / n, z / n, w / n
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def matrix_to_quat(r: Matrix) -> Tuple[float, float, float, float]:
    """A scalar-last unit quaternion from a rotation matrix (Shepperd)."""
    trace = r[0][0] + r[1][1] + r[2][2]
    if trace > 0:
        s = math.sqrt(trace + 1.0) * 2
        w, x = 0.25 * s, (r[2][1] - r[1][2]) / s
        y, z = (r[0][2] - r[2][0]) / s, (r[1][0] - r[0][1]) / s
    elif r[0][0] > r[1][1] and r[0][0] > r[2][2]:
        s = math.sqrt(1.0 + r[0][0] - r[1][1] - r[2][2]) * 2
        w, x = (r[2][1] - r[1][2]) / s, 0.25 * s
        y, z = (r[0][1] + r[1][0]) / s, (r[0][2] + r[2][0]) / s
    elif r[1][1] > r[2][2]:
        s = math.sqrt(1.0 + r[1][1] - r[0][0] - r[2][2]) * 2
        w, x = (r[0][2] - r[2][0]) / s, (r[0][1] + r[1][0]) / s
        y, z = 0.25 * s, (r[1][2] + r[2][1]) / s
    else:
        s = math.sqrt(1.0 + r[2][2] - r[0][0] - r[1][1]) * 2
        w, x = (r[1][0] - r[0][1]) / s, (r[0][2] + r[2][0]) / s
        y, z = (r[1][2] + r[2][1]) / s, 0.25 * s
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    q = (x / n, y / n, z / n, w / n)
    return q if q[3] >= 0 else tuple(-v for v in q)


def parse_pose(value: Any) -> Matrix:
    """One pose as a 4 x 4 sensor-to-world matrix; PoseError when it is none
    of the accepted forms or its rotation part is not a rotation."""
    if isinstance(value, dict):
        t = value.get("translation")
        if not isinstance(t, (list, tuple)) or len(t) != 3:
            raise PoseError("a pose object needs translation: [x, y, z]")
        if value.get("quaternion") is not None and value.get("rotation") is not None:
            raise PoseError("a pose gives both rotation [w, x, y, z] and quaternion "
                            "[x, y, z, w]; give one")
        if value.get("quaternion") is not None:
            q = [_num(v) for v in value["quaternion"]]
        elif value.get("rotation") is not None:
            w, x, y, z = [_num(v) for v in value["rotation"]]
            q = [x, y, z, w]
        else:
            raise PoseError("a pose object needs rotation [w, x, y, z] or "
                            "quaternion [x, y, z, w]")
        if len(q) != 4:
            raise PoseError("a rotation quaternion has four numbers")
        r = quat_to_matrix(q)
        tx, ty, tz = (_num(v) for v in t)
        return [r[0] + [tx], r[1] + [ty], r[2] + [tz], [0.0, 0.0, 0.0, 1.0]]
    if isinstance(value, (list, tuple)):
        flat = [_num(v) for row in value for v in (row if isinstance(row, (list, tuple))
                                                   else [row])]
        if len(flat) == 12:
            flat += [0.0, 0.0, 0.0, 1.0]
        if len(flat) != 16:
            raise PoseError(f"a pose matrix has 12 or 16 numbers, not {len(flat)}")
        m = [flat[0:4], flat[4:8], flat[8:12], flat[12:16]]
        if any(abs(a - b) > 1e-6 for a, b in zip(m[3], (0.0, 0.0, 0.0, 1.0))):
            raise PoseError("a pose matrix's last row must be 0 0 0 1")
        _check_rotation(m)
        return m
    raise PoseError("a pose is a matrix or an object with translation and rotation")


def _check_rotation(m: Matrix) -> None:
    r = [row[:3] for row in m[:3]]
    for i in range(3):
        for j in range(3):
            dot = sum(r[k][i] * r[k][j] for k in range(3))
            if abs(dot - (1.0 if i == j else 0.0)) > 1e-3:
                raise PoseError("a pose's rotation part is not a rotation (it scales "
                                "or shears)")
    det = (r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1])
           - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
           + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0]))
    if det < 0:
        raise PoseError("a pose's rotation part is a reflection (determinant -1), "
                        "which no sensor's motion is")


def frame_poses(cloud_value: Any, item: Optional[Dict[str, Any]] = None,
                pose_field: Optional[str] = None) -> Optional[List[Matrix]]:
    """The sequence's poses, one per frame, or None when it has none.

    Raises PoseError when poses are given but unusable, or there are not as
    many as frames: half a sequence in world coordinates is worse than none."""
    raw = None
    frames = None
    if isinstance(cloud_value, dict):
        raw = cloud_value.get("poses")
        frames = cloud_value.get("frames")
    elif isinstance(cloud_value, (list, tuple)):
        frames = cloud_value
    if raw is None and pose_field and isinstance(item, dict):
        raw = item.get(pose_field)
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        raise PoseError("poses must be a list, one per frame")
    if frames is not None and len(raw) != len(frames):
        raise PoseError(f"{len(raw)} poses for {len(frames)} frames")
    out = []
    for k, pose in enumerate(raw):
        try:
            out.append(parse_pose(pose))
        except (PoseError, TypeError, ValueError) as e:
            raise PoseError(f"frame {k}: {e}") from None
    return out


def invert(m: Matrix) -> Matrix:
    """The inverse of a rigid transform: world to sensor."""
    r = [row[:3] for row in m[:3]]
    rt = [[r[j][i] for j in range(3)] for i in range(3)]
    t = [m[i][3] for i in range(3)]
    nt = [-sum(rt[i][k] * t[k] for k in range(3)) for i in range(3)]
    return [rt[0] + [nt[0]], rt[1] + [nt[1]], rt[2] + [nt[2]], [0.0, 0.0, 0.0, 1.0]]


def apply(m: Matrix, p: Sequence[float]) -> List[float]:
    x, y, z = (float(v) for v in p[:3])
    return [m[i][0] * x + m[i][1] * y + m[i][2] * z + m[i][3] for i in range(3)]


def rotate_quat(m: Matrix, q: Sequence[float]) -> Tuple[float, float, float, float]:
    """The orientation *q* (x, y, z, w) carried through *m*'s rotation."""
    r = quat_to_matrix(q)
    mr = [[sum(m[i][k] * r[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    return matrix_to_quat(mr)


def transform_object(obj: Dict[str, Any], m: Matrix) -> Dict[str, Any]:
    """A canonical spatial object (``normalize_spatial_object``) moved by
    *m*: centre and points transformed, rotation composed. Point indices
    name points of a frame's own cloud and are left as they are."""
    out = dict(obj)
    if obj.get("center") is not None:
        out["center"] = apply(m, obj["center"])
    if obj.get("rotation") is not None:
        out["rotation"] = rotate_quat(m, obj["rotation"])
    if obj.get("points"):
        out["points"] = [apply(m, p) for p in obj["points"]]
    return out


def to_sensor(obj: Dict[str, Any], pose: Matrix) -> Dict[str, Any]:
    """A world-frame object in the sensor frame of the frame *pose* is for."""
    return transform_object(obj, invert(pose))
