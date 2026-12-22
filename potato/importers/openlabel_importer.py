"""
ASAM OpenLABEL 1.0 JSON as point-cloud items with 3D boxes and tracks.

Reads one OpenLABEL file, or a folder of them (as Kognic, Deepen and Potato's
own ``openlabel`` export write them). Each file becomes one item:

* frames: a frame's lidar ``uri`` from ``frame_properties.streams``; with
  more than one frame the item is a sequence. A file with one frame and the
  stream's own ``uri`` is a single cloud.
* poses: when a frame's ``frame_properties.transforms`` holds a transform
  from the cuboids' sensor coordinate system to the system they are written
  in (``transform_src_to_dst.matrix4x4``), that is the frame's ego pose, and
  the boxes stay in world coordinates (``potato/media/poses.py``).
* objects: every frame an object has a ``cuboid`` on is a keyframe of the
  object's track. A cuboid is ``[x, y, z, qx, qy, qz, qw, sx, sy, sz]``
  (quaternion) or ``[x, y, z, rx, ry, rz, sx, sy, sz]`` (Euler angles, applied
  as yaw about z, then pitch about y, then roll about x). ``text``, ``num``
  and ``boolean`` object data become attributes.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

from ._common import apply_url_prefix
from .base import BaseAnnotationImporter, ImportedImage, ImportResult


def euler_to_quat(rx: float, ry: float, rz: float):
    """``(x, y, z, w)`` for R = Rz(rz) Ry(ry) Rx(rx)."""
    cr, sr = math.cos(rx / 2), math.sin(rx / 2)
    cp, sp = math.cos(ry / 2), math.sin(ry / 2)
    cy, sy = math.cos(rz / 2), math.sin(rz / 2)
    return (sr * cp * cy - cr * sp * sy, cr * sp * cy + sr * cp * sy,
            cr * cp * sy - sr * sp * cy, cr * cp * cy + sr * sp * sy)


def cuboid_coordinates(val: Any) -> Optional[Dict[str, Any]]:
    """A cuboid's ``val`` as Potato coordinates, or None when it is not 9 or
    10 finite numbers with a positive size and a rotation of nonzero length."""
    if not isinstance(val, (list, tuple)):
        return None
    try:
        v = [float(x) for x in val]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in v):
        return None
    if len(v) == 10:
        x, y, z, qx, qy, qz, qw, sx, sy, sz = v
        q = (qx, qy, qz, qw)
    elif len(v) == 9:
        x, y, z, rx, ry, rz, sx, sy, sz = v
        q = euler_to_quat(rx, ry, rz)
    else:
        return None
    if min(sx, sy, sz) <= 0:
        return None
    n = math.sqrt(sum(c * c for c in q))
    if n < 1e-9:
        return None
    return {"center": [x, y, z], "size": [sx, sy, sz], "rotation": [c / n for c in q]}


def _safe_path(path: Any) -> bool:
    """A relative path that stays inside the dataset folder (or a URL)."""
    import re
    text = str(path or "")
    if text.startswith(("http://", "https://")):
        return True
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]+:", text):
        return False        # file:, ftp: and other schemes are not paths in the dataset
    from pathlib import PurePosixPath, PureWindowsPath
    if PurePosixPath(text).is_absolute() or PureWindowsPath(text).is_absolute():
        return False
    return ".." not in PurePosixPath(text.replace("\\", "/")).parts


def _attributes(data: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for kind in ("text", "num", "boolean", "vec"):
        for entry in data.get(kind) or []:
            if isinstance(entry, dict) and entry.get("name") is not None:
                out[str(entry["name"])] = entry.get("val")
    return out


class OpenLABELImporter(BaseAnnotationImporter):
    format_name = "openlabel"
    description = "ASAM OpenLABEL 1.0 JSON (3D boxes and tracks on point clouds)"
    file_extensions = [".json"]

    def detect(self, data: Any) -> bool:
        return isinstance(data, dict) and isinstance(data.get("openlabel"), dict)

    def parse_directory(self, root: str, options: Optional[dict] = None) -> ImportResult:
        base = Path(root)
        paths = [base] if base.is_file() else sorted(base.rglob("*.json"))
        result = ImportResult()
        labels: Dict[str, dict] = {}
        n_tracks = n_frames = 0
        who: Dict[int, str] = {}
        for path in paths:
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not self.detect(doc):
                continue
            item = self._item(doc["openlabel"], path.stem, result.warnings, options)
            if item is None:
                continue
            who[id(item)] = str((doc["openlabel"].get("metadata") or {}).get("annotator")
                                or path.stem)
            for obj in item.objects:
                labels.setdefault(obj["label"], {"name": obj["label"]})
            n_tracks += len({o["track_id"] for o in item.objects})
            frames = item.extra["point_cloud"]
            n_frames += len(frames["frames"]) if isinstance(frames, dict) else (
                len(frames) if isinstance(frames, list) else 1)
            result.images.append(item)
        if not result.images:
            raise ValueError(f"No OpenLABEL file (a JSON object with an 'openlabel' key) "
                             f"could be imported from {root}"
                             + (": " + "; ".join(result.warnings[:3]) if result.warnings
                                else "."))
        # One item described by several files (the export writes one per
        # annotator): each becomes its own item, named after its annotator,
        # rather than several items under one id.
        from collections import Counter
        counts = Counter(i.instance_id for i in result.images)
        for item in result.images:
            if counts[item.instance_id] > 1:
                item.instance_id = f"{item.instance_id}__{who.get(id(item), 'file')}"
        repeated = sorted(k for k, n in counts.items() if n > 1)
        if repeated:
            result.warnings.append(
                f"{len(repeated)} item(s) are described by more than one file (one per "
                f"annotator); each file is its own item, named <item>__<annotator>: "
                f"{', '.join(repeated[:5])}{' ...' if len(repeated) > 5 else ''}.")
        self._finish(result, labels, n_tracks, n_frames, base)
        return result

    def parse(self, data: Any, options: Optional[dict] = None) -> ImportResult:
        if not self.detect(data):
            raise ValueError("Not an OpenLABEL document: it has no 'openlabel' object.")
        result = ImportResult()
        item = self._item(data["openlabel"], "item", result.warnings, options)
        if item is None:
            raise ValueError("The OpenLABEL document has no frames with a lidar uri.")
        result.images.append(item)
        labels = {o["label"]: {"name": o["label"]} for o in item.objects}
        self._finish(result, labels, len({o["track_id"] for o in item.objects}), 0, None)
        return result

    def _finish(self, result, labels, n_tracks, n_frames, base):
        result.labels = [labels[n] for n in sorted(labels)]
        result.tools = ["cuboid_3d"]
        result.project = {"annotation_type": "spatial_annotation",
                          "source_field": "point_cloud", "text_key": "notes",
                          "noun": "scene"}
        if base is not None:
            result.project["media_root"] = str((base if base.is_dir() else base.parent).resolve())
        result.summarize(num_tracks=n_tracks, num_frames=n_frames)

    def _item(self, ol: Dict[str, Any], name: str, warnings: List[str],
              options: Optional[dict]) -> Optional[ImportedImage]:
        from potato.media.poses import PoseError, parse_pose
        frames_raw = ol.get("frames") or {}
        try:
            numbers = sorted(int(k) for k in frames_raw)
        except ValueError:
            warnings.append(f"{name}: frame keys are not numbers; skipped.")
            return None
        streams_meta = ol.get("streams") or {}
        lidar_streams = [n for n, v in streams_meta.items()
                         if isinstance(v, dict) and str(v.get("type", "")).lower() == "lidar"]

        def frame_uri(streams: Dict[str, Any]) -> Optional[str]:
            # The lidar stream's file, not whichever stream comes first: a
            # frame that also names a camera picture is not a point cloud.
            usable = {n: v for n, v in streams.items() if isinstance(v, dict) and v.get("uri")}
            for n in lidar_streams:
                if n in usable:
                    return usable[n]["uri"]
            if len(usable) == 1 and not lidar_streams:
                return next(iter(usable.values()))["uri"]
            return None

        cs_meta = ol.get("coordinate_systems") or {}
        sensor_cs = set(lidar_streams) | {n for n in cs_meta
                                          if "lidar" in n.lower() or "velodyne" in n.lower()}
        # The coordinate system the boxes are stored in: the one a lidar
        # transform leads to, when boxes use it, else the commonest. Decided
        # over every box, so the order they are listed in does not matter.
        from collections import Counter
        used: Counter = Counter()
        for k in numbers:
            for entry in ((frames_raw.get(str(k)) or {}).get("objects") or {}).values():
                for cub in ((entry or {}).get("object_data") or {}).get("cuboid") or []:
                    if isinstance(cub, dict) and cub.get("coordinate_system"):
                        used[cub["coordinate_system"]] += 1
        pose_dsts = {t.get("dst") for k in numbers
                     for t in (((frames_raw.get(str(k)) or {}).get("frame_properties") or {})
                               .get("transforms") or {}).values()
                     if isinstance(t, dict) and t.get("src") in sensor_cs}
        box_cs = next((c for c, _n in used.most_common() if c in pose_dsts), None) \
            or (used.most_common(1)[0][0] if used else None)
        # Boxes in the lidar's own system need no pose.
        boxes_in_sensor = box_cs in sensor_cs

        uris, poses = [], []
        unmatched = 0
        for k in numbers:
            props = (frames_raw[str(k)] or {}).get("frame_properties") or {}
            uris.append(frame_uri(props.get("streams") or {}))
            pose = None
            # The pose is the transform from the lidar's coordinate system to
            # the boxes': any other transform in the frame (a camera's, or the
            # inverse) would place every box wrongly without a word.
            for transform in ((props.get("transforms") or {}).values()
                              if not boxes_in_sensor else ()):
                if not isinstance(transform, dict):
                    continue
                if transform.get("dst") != box_cs or transform.get("src") not in sensor_cs:
                    continue
                m = (transform.get("transform_src_to_dst") or {}).get("matrix4x4")
                try:
                    pose = parse_pose(m)
                except (PoseError, TypeError, ValueError):
                    pose = None
                break
            if props.get("transforms") and pose is None and not boxes_in_sensor:
                unmatched += 1
            poses.append(pose)
        # One frame (or none) may name its cloud on the stream instead.
        stream_uri = frame_uri(streams_meta)
        if not numbers and stream_uri:
            numbers, uris, poses = [0], [stream_uri], [None]
        elif len(numbers) == 1 and not uris[0] and stream_uri:
            uris = [stream_uri]
        if not numbers or not all(uris):
            warnings.append(f"{name}: not every frame names its lidar file (a stream of "
                            f"type lidar with a 'uri'); skipped.")
            return None
        bad = [u for u in uris if not _safe_path(u)]
        if bad:
            warnings.append(f"{name}: {bad[0]!r} leaves the dataset folder (an absolute "
                            f"path or ..); skipped.")
            return None
        index_of = {k: i for i, k in enumerate(numbers)}
        sequence = len(numbers) > 1
        if any(p is None for p in poses):
            if any(p is not None for p in poses) or unmatched:
                warnings.append(
                    f"{name}: not every frame has a transform from the lidar's coordinate "
                    f"system ({', '.join(sorted(sensor_cs)) or 'none named'}) to the boxes' "
                    f"({box_cs or 'unnamed'}); the boxes are read in their own "
                    f"coordinates, without poses.")
            poses = []
        objects: List[dict] = []
        dropped = 0
        moved = foreign = 0
        table = ol.get("objects") or {}
        for k in numbers:
            for uid, entry in ((frames_raw.get(str(k)) or {}).get("objects") or {}).items():
                data = (entry or {}).get("object_data") or {}
                cuboids = data.get("cuboid") or []
                if not cuboids:
                    continue
                cub = cuboids[0] if isinstance(cuboids[0], dict) else {}
                coords = cuboid_coordinates(cub.get("val") or [])
                if coords is None:
                    dropped += 1
                    continue
                cs = cub.get("coordinate_system") or box_cs
                if cs != box_cs:
                    if poses and cs in sensor_cs:
                        # Written in the lidar's frame: carried into the boxes'
                        # system with this frame's pose, as the others are.
                        from potato.media.poses import transform_object
                        moved_obj = transform_object(
                            {"center": coords["center"], "rotation": tuple(coords["rotation"]),
                             "points": None}, poses[index_of[k]])
                        coords = dict(coords, center=moved_obj["center"],
                                      rotation=list(moved_obj["rotation"]))
                        moved += 1
                    else:
                        foreign += 1
                        continue
                meta = table.get(uid) or {}
                attrs = _attributes(meta.get("object_data") or {})
                attrs.update(_attributes(data))
                obj = {"type": "cuboid_3d", "label": str(meta.get("type") or "object"),
                       "track_id": str(meta.get("name") or uid), "coordinates": coords}
                if attrs:
                    obj["attributes"] = attrs
                if sequence:
                    obj["frame"] = index_of[k]
                objects.append(obj)
        if dropped:
            warnings.append(f"{name}: left out {dropped} cuboid(s) that are not 9 or 10 "
                            f"finite numbers with a positive size and a usable rotation.")
        if moved:
            warnings.append(f"{name}: {moved} box(es) written in the lidar's coordinate "
                            f"system were moved into '{box_cs}' with their frame's pose.")
        if foreign:
            warnings.append(f"{name}: left out {foreign} box(es) in a coordinate system other "
                            f"than '{box_cs}' that no frame transform leads from.")
        paths = [apply_url_prefix(u, options) for u in uris]
        cloud: Any = paths[0] if not sequence else (
            {"frames": paths, "poses": [[list(r) for r in p] for p in poses]} if poses
            else paths)
        tagged = (ol.get("metadata") or {}).get("tagged_file")
        return ImportedImage(instance_id=str(tagged) if tagged not in (None, "") else name,
                             file_name=name, width=0, height=0, objects=objects,
                             extra={"point_cloud": cloud,
                                    "notes": f"OpenLABEL {name}: {len(numbers)} frame(s)"})
