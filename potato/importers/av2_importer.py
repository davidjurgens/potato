"""
Argoverse 2 sensor-dataset logs as point-cloud sequences, in city coordinates.

An Argoverse 2 log folder holds Feather (Arrow) tables and the sensor files::

    <log id>/annotations.feather             3D cuboids per sweep (ego frame)
             city_SE3_egovehicle.feather     the vehicle's pose over time
             calibration/egovehicle_SE3_sensor.feather   camera mounts
             calibration/intrinsics.feather  camera models
             sensors/lidar/<ns>.feather      sweeps (x, y, z, intensity; ego frame)
             sensors/cameras/<camera>/<ns>.jpg

The tables are read with pyarrow; the av2 package is not needed. Each log
becomes one item:

* ``point_cloud`` lists the sweeps in time order (every ``stride``-th), read
  in place, with one **ego pose** per sweep: the vehicle in the city frame at
  the sweep's timestamp (interpolated between the pose table's rows), so the
  log is shown and annotated in city coordinates.
* every row of ``annotations.feather`` becomes a keyframe of its
  ``track_uuid``'s track, moved from the vehicle frame at its timestamp into
  the city frame: centre, ``[length, width, height]``, and the ``[w, x, y,
  z]`` rotation as ``[x, y, z, w]``. Its ``category`` is the label.
* the cameras (the seven ring cameras unless ``cameras`` names some, or
  ``none``) become a calibration: each sweep's nearest picture within
  ``max_skew`` seconds, the intrinsics, and per sweep the transform from the
  sweep's vehicle frame to the camera at the picture's own timestamp, through
  the city frame, since the vehicle moves between the two.
"""

from __future__ import annotations

import bisect
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from ._common import apply_url_prefix
from .base import BaseAnnotationImporter, ImportedImage, ImportResult

logger = logging.getLogger(__name__)

RING_CAMERAS = ("ring_front_center", "ring_front_left", "ring_front_right",
                "ring_rear_left", "ring_rear_right", "ring_side_left", "ring_side_right")


def is_log(path: Path) -> bool:
    return (path / "city_SE3_egovehicle.feather").is_file() and \
        (path / "sensors" / "lidar").is_dir()


def find_logs(root: Path) -> List[Path]:
    """The log folders at *root*: itself, its children, or a split's
    (``train/<log>``)."""
    if is_log(root):
        return [root]
    out = []
    for child in sorted(p for p in root.iterdir() if p.is_dir()):
        if is_log(child):
            out.append(child)
        else:
            out.extend(sorted(g for g in child.iterdir() if g.is_dir() and is_log(g)))
    return out


def _table(path: Path) -> Dict[str, list]:
    import pyarrow.feather as feather
    return feather.read_table(str(path)).to_pydict()


def _rows(table: Dict[str, list]) -> List[Dict[str, Any]]:
    keys = list(table)
    return [dict(zip(keys, vals)) for vals in zip(*(table[k] for k in keys))]


class Argoverse2Importer(BaseAnnotationImporter):
    format_name = "argoverse2"
    description = "Argoverse 2 sensor logs (Feather tables) as lidar sequences with ego poses"
    file_extensions = [".feather"]

    def detect(self, data: Any) -> bool:
        return isinstance(data, dict) and "av2_logs" in data

    def parse_directory(self, root: str, options: Optional[dict] = None) -> ImportResult:
        logs = find_logs(Path(root))
        if not logs:
            raise ValueError(f"No Argoverse 2 log under {root}: a log folder holds "
                             "city_SE3_egovehicle.feather and sensors/lidar/.")
        return self.parse({"av2_logs": logs, "root": Path(root)}, options)

    def parse(self, data: Any, options: Optional[dict] = None) -> ImportResult:
        if not self.detect(data):
            raise ValueError("Not an Argoverse 2 dataset. Point --input at a log folder.")
        options = options or {}
        # Paths are stored relative to the folder that holds the logs, which is
        # the input's parent when the input is one log.
        root: Path = data["root"].parent if is_log(data["root"]) else data["root"]
        wanted = {s.strip() for s in str(options.get("logs") or "").split(",") if s.strip()}
        cams_opt = str(options.get("cameras") or "").strip()
        cameras = () if cams_opt.lower() == "none" else (
            tuple(c.strip() for c in cams_opt.split(",") if c.strip()) or RING_CAMERAS)
        stride = max(1, int(options.get("stride") or 1))
        max_skew = float(options.get("max_skew") if options.get("max_skew") is not None
                         else 0.05)
        result = ImportResult()
        labels: Dict[str, dict] = {}
        counts = {"tracks": 0, "frames": 0}
        for log in data["av2_logs"]:
            if wanted and log.name not in wanted:
                continue
            item = self._log(root, log, cameras, stride, max_skew, options, counts,
                             result.warnings)
            if item is None:
                continue
            for obj in item.objects:
                labels.setdefault(obj["label"], {"name": obj["label"]})
            result.images.append(item)
        if not result.images:
            raise ValueError("No log could be imported"
                             + (f" (asked for {', '.join(sorted(wanted))})" if wanted else "")
                             + (": " + "; ".join(result.warnings[:3]) if result.warnings else ""))
        result.labels = [labels[n] for n in sorted(labels)]
        result.tools = ["cuboid_3d"]
        result.project = {
            "annotation_type": "spatial_annotation",
            "source_field": "point_cloud",
            "text_key": "notes",
            "media_root": str(root.resolve()),
            "noun": "log",
            "scheme": {"calibration_field": "calibration"},
        }
        result.summarize(num_tracks=counts["tracks"], num_frames=counts["frames"])
        return result

    def _log(self, root: Path, log: Path, cameras, stride, max_skew, options, counts,
             warnings) -> Optional[ImportedImage]:
        from potato.export.spatial_utils import to_client_spatial_object
        from potato.importers.mcap_importer import TransformTree
        from potato.media.poses import transform_object

        tree = TransformTree()
        for r in _rows(_table(log / "city_SE3_egovehicle.feather")):
            tree.add("city", "ego", int(r["timestamp_ns"]) * 1e-9,
                     (r["tx_m"], r["ty_m"], r["tz_m"]), (r["qx"], r["qy"], r["qz"], r["qw"]),
                     False)
        sweeps = sorted((int(p.stem), p) for p in (log / "sensors" / "lidar").glob("*.feather")
                        if p.stem.isdigit())[::stride]
        frames, poses, kept_ts = [], [], []
        no_pose = 0
        for ts, path in sweeps:
            pose = tree.lookup("ego", "city", ts * 1e-9)
            if pose is None:
                no_pose += 1
                continue
            frames.append(apply_url_prefix(path.relative_to(root).as_posix(), options))
            poses.append([[round(v, 9) for v in row] for row in pose])
            kept_ts.append(ts)
        if no_pose:
            warnings.append(f"Log {log.name}: left out {no_pose} sweep(s) with no vehicle "
                            "pose at their time.")
        if not frames:
            warnings.append(f"Log {log.name}: no sweeps; skipped.")
            return None
        frame_of = {ts: k for k, ts in enumerate(kept_ts)}

        objects: List[dict] = []
        tracks = set()
        ann_path = log / "annotations.feather"
        if not ann_path.is_file():
            warnings.append(f"Log {log.name}: no annotations.feather (a test-split log?); "
                            "imported without boxes.")
        else:
            for r in _rows(_table(ann_path)):
                k = frame_of.get(int(r["timestamp_ns"]))
                if k is None:
                    continue        # a sweep left out by the stride, or with no pose
                box = transform_object({"center": [r["tx_m"], r["ty_m"], r["tz_m"]],
                                        "rotation": (r["qx"], r["qy"], r["qz"], r["qw"]),
                                        "points": None}, poses[k])
                obj = to_client_spatial_object(
                    "cuboid_3d", str(r["category"]), track_id=str(r["track_uuid"]),
                    center=[round(float(v), 6) for v in box["center"]],
                    size=[float(r["length_m"]), float(r["width_m"]), float(r["height_m"])],
                    rotation=[round(float(v), 9) for v in box["rotation"]])
                if obj is None:
                    continue
                obj["frame"] = k
                if r.get("num_interior_pts") is not None:
                    obj["attributes"] = {"num_interior_pts": int(r["num_interior_pts"])}
                objects.append(obj)
                tracks.add(obj["track_id"])

        extra: Dict[str, Any] = {
            "point_cloud": {"frames": frames, "poses": poses},
            "notes": f"Argoverse 2 log {log.name} ({len(frames)} sweeps, {len(tracks)} tracks)"}
        cams = self._cameras(root, log, cameras, kept_ts, poses, tree, max_skew, options,
                             warnings)
        if cams:
            extra["calibration"] = {"cameras": cams}
        counts["tracks"] += len(tracks)
        counts["frames"] += len(frames)
        objects.sort(key=lambda o: (o["frame"], o["track_id"]))
        return ImportedImage(instance_id=log.name, file_name=log.name, width=0, height=0,
                             objects=objects, extra=extra)

    def _cameras(self, root, log, cameras, kept_ts, poses, tree, max_skew, options,
                 warnings) -> List[dict]:
        from potato.importers.mcap_importer import _matrix, _mul
        from potato.media.poses import invert
        if not cameras:
            return []
        cal = log / "calibration"
        try:
            mounts = {r["sensor_name"]: r for r in _rows(_table(cal / "egovehicle_SE3_sensor.feather"))}
            intrinsics = {r["sensor_name"]: r for r in _rows(_table(cal / "intrinsics.feather"))}
        except (OSError, KeyError, ValueError) as e:
            warnings.append(f"Log {log.name}: no camera calibration ({e}); pictures left out.")
            return []
        out = []
        for cam in cameras:
            folder = log / "sensors" / "cameras" / cam
            mount, k = mounts.get(cam), intrinsics.get(cam)
            if not folder.is_dir() or mount is None or k is None:
                warnings.append(f"Log {log.name}: camera {cam} has no pictures or no "
                                "calibration; left out.")
                continue
            pics = sorted((int(p.stem), p) for p in folder.glob("*.jpg") if p.stem.isdigit())
            times = [t for t, _ in pics]
            cam_from_ego = invert(_matrix((mount["tx_m"], mount["ty_m"], mount["tz_m"]),
                                          (mount["qx"], mount["qy"], mount["qz"], mount["qw"])))
            images, rts = [], []
            for ts, pose in zip(kept_ts, poses):
                i = bisect.bisect(times, ts)
                near = [j for j in (i - 1, i) if 0 <= j < len(times)]
                j = min(near, key=lambda j: abs(times[j] - ts)) if near else None
                ego_at_pic = (tree.lookup("ego", "city", times[j] * 1e-9)
                              if j is not None and abs(times[j] - ts) * 1e-9 <= max_skew
                              else None)
                if ego_at_pic is None:
                    images.append("")
                    rts.append(None)
                    continue
                images.append(apply_url_prefix(pics[j][1].relative_to(root).as_posix(),
                                               options))
                # sweep's ego -> city -> ego at the picture -> camera
                rts.append(_mul(cam_from_ego, _mul(invert(ego_at_pic), pose)))
            first = next((r for r in rts if r is not None), None)
            if first is None:
                continue
            out.append({"name": cam,
                        "intrinsics": [[float(k["fx_px"]), 0.0, float(k["cx_px"])],
                                       [0.0, float(k["fy_px"]), float(k["cy_px"])],
                                       [0.0, 0.0, 1.0]],
                        # av2-api projects with the pinhole K alone; the
                        # k1-k3 columns are not applied, so neither are they here.
                        "distortion": [0.0, 0.0, 0.0, 0.0, 0.0],
                        "extrinsics": [list(r) for r in first[:3]],
                        "frame_extrinsics": [[list(r) for r in (rt or first)[:3]] for rt in rts],
                        "width": int(k["width_px"]), "height": int(k["height_px"]),
                        "image": images})
        return out
