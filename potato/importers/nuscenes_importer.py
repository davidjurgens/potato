"""
nuScenes scenes as point-cloud sequences, in world coordinates.

Reads the dataset's JSON tables directly, without the devkit. A nuScenes
folder holds a version folder of tables and the sensor files::

    v1.0-mini/scene.json sample.json sample_data.json ego_pose.json
              calibrated_sensor.json sensor.json sample_annotation.json
              instance.json category.json attribute.json visibility.json
    samples/LIDAR_TOP/*.pcd.bin     samples/CAM_FRONT/*.jpg  ...

Each scene becomes one item:

* ``point_cloud`` lists the LIDAR_TOP keyframes in order, with one **ego
  pose** per frame: the lidar's pose in the global frame (the ego pose after
  the lidar's own calibration), so the viewer shows the scene in global
  coordinates (``potato/media/poses.py``).
* every ``sample_annotation`` becomes a keyframe of its instance's track.
  nuScenes boxes are already in global coordinates, which with those poses is
  exactly the frame the viewer stores, so they are taken as they are: centre,
  ``[width, length, height]`` reordered to Potato's ``[length, width,
  height]``, and the ``[w, x, y, z]`` rotation as ``[x, y, z, w]``.
* the cameras (all six unless ``cameras`` names some) become a calibration
  with one picture per frame and, per frame, the transform from that frame's
  lidar to the camera. A camera fires some tens of milliseconds off the lidar
  sweep, and the vehicle moves in between, so each frame's transform goes
  through the global frame at the camera's own ego pose, as the devkit's
  projection does.

Options (``potato import --nuscenes-*``): ``version`` (the tables' folder,
found when omitted), ``scenes`` (comma-separated names), ``cameras``
(comma-separated channels, or ``none``), ``labels`` (``category`` for the full
category names, the default, or ``detection`` for the ten detection-benchmark
classes; other categories are then left out).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from ._common import apply_url_prefix
from .base import BaseAnnotationImporter, ImportedImage, ImportResult

logger = logging.getLogger(__name__)

LIDAR = "LIDAR_TOP"
CAMERAS = ("CAM_FRONT", "CAM_FRONT_RIGHT", "CAM_BACK_RIGHT", "CAM_BACK", "CAM_BACK_LEFT",
           "CAM_FRONT_LEFT")
TABLES = ("scene", "sample", "sample_data", "ego_pose", "calibrated_sensor", "sensor",
          "sample_annotation", "instance", "category")

#: The detection benchmark's classes (the devkit's general-to-detection map).
DETECTION_CLASSES = {
    "movable_object.barrier": "barrier",
    "vehicle.bicycle": "bicycle",
    "vehicle.bus.bendy": "bus", "vehicle.bus.rigid": "bus",
    "vehicle.car": "car",
    "vehicle.construction": "construction_vehicle",
    "vehicle.motorcycle": "motorcycle",
    "human.pedestrian.adult": "pedestrian", "human.pedestrian.child": "pedestrian",
    "human.pedestrian.construction_worker": "pedestrian",
    "human.pedestrian.police_officer": "pedestrian",
    "movable_object.trafficcone": "traffic_cone",
    "vehicle.trailer": "trailer",
    "vehicle.truck": "truck",
}

ATTRIBUTES = [
    {"name": "state", "type": "text", "per_keyframe": True},
    {"name": "visibility", "type": "select", "per_keyframe": True,
     "options": ["v0-40", "v40-60", "v60-80", "v80-100", "unknown"], "default": "unknown"},
]


def version_dir(base: Path, version: Optional[str] = None) -> Optional[Path]:
    """The folder holding scene.json: the named version, else the first."""
    if version:
        cand = base / version
        return cand if (cand / "scene.json").is_file() else None
    if (base / "scene.json").is_file():
        return base
    for cand in sorted(p for p in base.iterdir() if p.is_dir()):
        if (cand / "scene.json").is_file():
            return cand
    return None


def _pose(record: Dict[str, Any]) -> List[List[float]]:
    from potato.media.poses import parse_pose
    return parse_pose({"translation": record["translation"], "rotation": record["rotation"]})


def _matmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


class NuScenesImporter(BaseAnnotationImporter):
    format_name = "nuscenes"
    description = "nuScenes scenes (JSON tables + samples/) as lidar sequences with ego poses"
    file_extensions = [".json"]

    def detect(self, data: Any) -> bool:
        return isinstance(data, dict) and "nuscenes_root" in data

    def parse_directory(self, root: str, options: Optional[dict] = None) -> ImportResult:
        base = Path(root)
        tables = version_dir(base, (options or {}).get("version"))
        if tables is None:
            raise ValueError(f"No nuScenes tables (scene.json) under {root}. Point --input "
                             "at the folder holding v1.0-mini/ (or v1.0-trainval/) and "
                             "samples/.")
        return self.parse({"nuscenes_root": base, "tables": tables}, options)

    def parse(self, data: Any, options: Optional[dict] = None) -> ImportResult:
        if not self.detect(data):
            raise ValueError("Not a nuScenes dataset. Point --input at its folder.")
        options = options or {}
        base: Path = data["nuscenes_root"]
        tdir: Path = data["tables"]
        t: Dict[str, Dict[str, dict]] = {}
        for name in TABLES:
            path = tdir / f"{name}.json"
            if not path.is_file():
                raise ValueError(f"{tdir} has no {name}.json; a nuScenes version folder "
                                 f"holds {', '.join(n + '.json' for n in TABLES)}.")
            t[name] = {r["token"]: r for r in json.loads(path.read_text(encoding="utf-8"))}
        for optional in ("attribute", "visibility"):
            path = tdir / f"{optional}.json"
            t[optional] = ({r["token"]: r for r in json.loads(path.read_text(encoding="utf-8"))}
                           if path.is_file() else {})

        channel_of = {tok: s["channel"] for tok, s in t["sensor"].items()}
        cal_channel = {tok: channel_of.get(c["sensor_token"]) for tok, c in
                       t["calibrated_sensor"].items()}
        # Key-frame sample_data per (sample, channel).
        by_sample: Dict[tuple, dict] = {}
        for sd in t["sample_data"].values():
            if not sd.get("is_key_frame"):
                continue
            ch = cal_channel.get(sd["calibrated_sensor_token"])
            if ch:
                by_sample[(sd["sample_token"], ch)] = sd
        anns_by_sample: Dict[str, List[dict]] = {}
        for ann in t["sample_annotation"].values():
            anns_by_sample.setdefault(ann["sample_token"], []).append(ann)

        wanted_scenes = {s.strip() for s in str(options.get("scenes") or "").split(",")
                         if s.strip()}
        cams_opt = str(options.get("cameras") or "").strip()
        cameras = () if cams_opt.lower() == "none" else (
            tuple(c.strip() for c in cams_opt.split(",") if c.strip()) or CAMERAS)
        mode = str(options.get("labels") or "category")
        if mode not in ("category", "detection"):
            raise ValueError("labels must be category or detection")

        result = ImportResult()
        labels: Dict[str, dict] = {}
        counts = {"left_out": 0, "tracks": 0, "frames": 0, "no_lidar": 0}
        for scene in sorted(t["scene"].values(), key=lambda s: s["name"]):
            if wanted_scenes and scene["name"] not in wanted_scenes:
                continue
            item = self._scene(base, t, scene, by_sample, anns_by_sample, cameras, mode,
                               counts, result.warnings, options)
            if item is None:
                continue
            for obj in item.objects:
                labels.setdefault(obj["label"], {"name": obj["label"]})
            result.images.append(item)
        if not result.images:
            raise ValueError("No scene could be imported"
                             + (f" (asked for {', '.join(sorted(wanted_scenes))})"
                                if wanted_scenes else "")
                             + (": " + "; ".join(result.warnings[:3]) if result.warnings else ""))
        if counts["left_out"]:
            result.warnings.append(
                f"Left out {counts['left_out']} box(es) whose category is not one of the "
                f"ten detection classes (--nuscenes-labels detection).")
        result.labels = [labels[n] for n in sorted(labels)]
        result.tools = ["cuboid_3d"]
        result.project = {
            "annotation_type": "spatial_annotation",
            "source_field": "point_cloud",
            "text_key": "notes",
            "media_root": str(base.resolve()),
            "noun": "scene",
            "scheme": {"calibration_field": "calibration",
                       "attributes": [dict(a) for a in ATTRIBUTES]},
        }
        result.summarize(num_tracks=counts["tracks"], num_frames=counts["frames"])
        return result

    def _scene(self, base, t, scene, by_sample, anns_by_sample, cameras, mode, counts,
               warnings, options) -> Optional[ImportedImage]:
        from potato.media.poses import invert
        samples = []
        token = scene.get("first_sample_token")
        seen = set()
        while token and token not in seen:
            seen.add(token)
            sample = t["sample"].get(token)
            if sample is None:
                break
            samples.append(sample)
            token = sample.get("next") or None
        frames, poses, objects = [], [], []
        frame_images: Dict[str, List[str]] = {c: [] for c in cameras}
        # Per frame and camera: the camera's ego pose at its own exposure.
        cam_ego: Dict[str, List[Optional[dict]]] = {c: [] for c in cameras}
        cam_cal: Dict[str, dict] = {}
        lidar_cal = None
        tracks = set()
        from .openlabel_importer import _safe_path
        bad_images = 0
        for sample in samples:
            lidar = by_sample.get((sample["token"], LIDAR))
            if lidar is None:
                counts["no_lidar"] += 1
                continue
            if not _safe_path(lidar["filename"]):
                # Checked as the tables wrote it, before any URL prefix.
                warnings.append(f"Scene {scene['name']}: {lidar['filename']!r} leaves the "
                                f"dataset folder (an absolute path or ..); skipped.")
                return None
            frame = len(frames)
            frames.append(apply_url_prefix(lidar["filename"], options))
            cs = t["calibrated_sensor"][lidar["calibrated_sensor_token"]]
            lidar_cal = cs
            ego = t["ego_pose"][lidar["ego_pose_token"]]
            # lidar -> ego -> global
            pose = _matmul(_pose(ego), _pose(cs))
            poses.append([[round(v, 9) for v in row] for row in pose])
            for cam in cameras:
                sd = by_sample.get((sample["token"], cam))
                if sd is not None and not _safe_path(sd["filename"]):
                    bad_images += 1        # this picture only; the scene stays
                    sd = None
                frame_images[cam].append(apply_url_prefix(sd["filename"], options) if sd else "")
                cam_ego[cam].append(t["ego_pose"].get(sd["ego_pose_token"]) if sd else None)
                if sd is not None and cam not in cam_cal:
                    cam_cal[cam] = dict(t["calibrated_sensor"][sd["calibrated_sensor_token"]],
                                        width=sd.get("width"), height=sd.get("height"))
            for ann in anns_by_sample.get(sample["token"], []):
                instance = t["instance"].get(ann["instance_token"]) or {}
                category = (t["category"].get(instance.get("category_token")) or {}).get(
                    "name", "unknown")
                label = category if mode == "category" else DETECTION_CLASSES.get(category)
                if label is None:
                    counts["left_out"] += 1
                    continue
                w, l, h = (float(v) for v in ann["size"])
                qw, qx, qy, qz = (float(v) for v in ann["rotation"])
                attrs = [t["attribute"].get(a, {}).get("name") for a in
                         ann.get("attribute_tokens") or []]
                visibility = (t["visibility"].get(ann.get("visibility_token")) or {}).get(
                    "level", "unknown")
                objects.append({
                    "type": "cuboid_3d", "label": label, "frame": frame,
                    "track_id": ann["instance_token"],
                    "coordinates": {"center": [float(v) for v in ann["translation"]],
                                    "size": [l, w, h], "rotation": [qx, qy, qz, qw]},
                    "attributes": {"state": ", ".join(a for a in attrs if a),
                                   "visibility": visibility}})
                tracks.add(ann["instance_token"])
        if not frames:
            warnings.append(f"Scene {scene['name']}: no LIDAR_TOP key frames; skipped.")
            return None
        if bad_images:
            warnings.append(f"Scene {scene['name']}: {bad_images} camera picture(s) name a "
                            f"path outside the dataset folder and are left out.")
        counts["tracks"] += len(tracks)
        counts["frames"] += len(frames)
        extra: Dict[str, Any] = {
            "point_cloud": {"frames": frames, "poses": poses},
            "notes": (f"nuScenes {scene['name']}: {scene.get('description', '')} "
                      f"({len(frames)} frames, {len(tracks)} tracks)").strip()}
        if cam_cal and lidar_cal is not None:
            cams = []
            for cam in cameras:
                cal = cam_cal.get(cam)
                if not cal or not cal.get("camera_intrinsic"):
                    continue
                # A camera fires some tens of milliseconds off the lidar sweep,
                # and the vehicle moves in between: lidar -> global at the
                # sweep's ego pose, then global -> ego at the camera's own,
                # then ego -> camera. Assuming one ego pose put a point 10 m
                # ahead and 10 m aside tens of pixels off at city speed.
                cam_inv = invert(_pose(cal))
                rts = []
                for frame, ego in enumerate(cam_ego[cam]):
                    if ego is None:
                        rts.append(None)
                        continue
                    rts.append(_matmul(cam_inv, _matmul(invert(_pose(ego)), poses[frame])))
                first = next((r for r in rts if r is not None), None)
                if first is None:
                    continue
                rts = [r if r is not None else first for r in rts]
                cams.append({"name": cam, "intrinsics": cal["camera_intrinsic"],
                             "extrinsics": [row for row in first[:3]],
                             "frame_extrinsics": [[row for row in r[:3]] for r in rts],
                             "width": cal.get("width"), "height": cal.get("height"),
                             "image": frame_images[cam]})
            if cams:
                extra["calibration"] = {"cameras": cams}
        objects.sort(key=lambda o: (o["frame"], o["track_id"]))
        return ImportedImage(instance_id=scene["name"], file_name=f"{scene['name']}",
                             width=0, height=0, objects=objects, extra=extra)
