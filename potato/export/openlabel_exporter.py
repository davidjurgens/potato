"""
ASAM OpenLABEL 1.0 export of 3D boxes and tracks.

One JSON file per item (and per annotator when several labelled the same
item), under ``openlabel/``::

    {"openlabel": {
       "metadata": {"schema_version": "1.0.0", ...},
       "coordinate_systems": {"world": {"type": "scene_cs", ...},
                              "lidar": {"type": "sensor_cs", "parent": "world", ...}},
       "streams": {"lidar": {"type": "lidar", ...}},
       "objects": {"0": {"name": "<track id>", "type": "car",
                         "frame_intervals": [{"frame_start": 0, "frame_end": 5}]}},
       "frames": {"0": {"objects": {"0": {"object_data": {"cuboid": [
                          {"name": "shape3D", "coordinate_system": "world",
                           "val": [x, y, z, qx, qy, qz, qw, sx, sy, sz]}]}}},
                        "frame_properties": {"streams": {"lidar": {"uri": "..."}},
                                             "transforms": {"lidar_to_world": {...}}}}},
       "frame_intervals": [{"frame_start": 0, "frame_end": 5}]}}

A sequence is written frame by frame, interpolated between keyframes as the
viewer shows it. With ego poses (``potato/media/poses.py``) the boxes are in
the ``world`` coordinate system and each frame carries its lidar-to-world
transform; without, they are in ``lidar``. Cuboids use the quaternion form
(10 values); sizes are along the box's own x, y and z (length, width,
height). Attributes become ``text``, ``num`` or ``boolean`` object data: the
track's on the object, a per-keyframe attribute on each frame.
"""

from __future__ import annotations

import json
import logging
import math
import os
from typing import Any, Dict, List, Optional, Tuple

from potato.export.option_safety import safe_path_part, safe_user_part

from .base import BaseExporter, ExportContext, ExportResult

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "1.0.0"


def _attr_entries(attributes: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    for name, value in sorted((attributes or {}).items()):
        if value is None or value == "":
            continue
        if isinstance(value, float) and not math.isfinite(value):
            continue        # JSON has no NaN; an unmeasured value is left out
        if isinstance(value, bool):
            out.setdefault("boolean", []).append({"name": name, "val": value})
        elif isinstance(value, (int, float)):
            out.setdefault("num", []).append({"name": name, "val": value})
        else:
            out.setdefault("text", []).append(
                {"name": name, "val": value if isinstance(value, str) else json.dumps(value)})
    return out


def _cuboid(obj: Dict[str, Any], cs: str) -> Optional[Dict[str, Any]]:
    c, size, q = obj.get("center"), obj.get("size"), obj.get("rotation")
    if c is None or size is None:
        return None
    q = list(q or (0.0, 0.0, 0.0, 1.0))
    val = [float(v) for v in list(c) + q + list(size)]
    if not all(math.isfinite(v) for v in val):
        return None     # JSON has no NaN; a box with no position is not a box
    return {"name": "shape3D", "coordinate_system": cs,
            "val": [round(v, 6) for v in val]}


def _varying(objects: List[dict]) -> Dict[str, set]:
    """Per track, the attributes whose value differs between its keyframes.
    Written on the track they would keep only the first keyframe's value."""
    seen: Dict[str, Dict[str, set]] = {}
    present: Dict[str, Dict[str, int]] = {}
    keyframes: Dict[str, int] = {}
    for obj in objects:
        track = str(obj.get("track_id"))
        keyframes[track] = keyframes.get(track, 0) + 1
        for k, v in (obj.get("attributes") or {}).items():
            seen.setdefault(track, {}).setdefault(k, set()).add(
                json.dumps(v, sort_keys=True, default=str))
            present.setdefault(track, {})[k] = present.get(track, {}).get(k, 0) + 1
    # Track-level only when every keyframe has the same value; one set on a
    # later keyframe alone, or changed along the way, is written per frame.
    return {t: {k for k, vals in attrs.items()
                if len(vals) > 1 or present[t][k] < keyframes[t]}
            for t, attrs in seen.items()}


def openlabel_document(objects: List[dict], frames: Optional[List[str]],
                       poses, *, item_id: str, annotator: str = "",
                       per_keyframe: Tuple[str, ...] = (),
                       cloud: Optional[str] = None) -> Dict[str, Any]:
    """The OpenLABEL document for one item's stored spatial objects.
    ``cloud`` names a single cloud's file (a sequence names one per frame)."""
    from potato.export import spatial_sequences as seq
    from potato.export.spatial_utils import normalize_spatial_object
    cs = "world" if poses else "lidar"
    n_frames = len(frames) if frames else 1
    if frames:
        dense = seq.dense_frames(objects, n_frames)
    else:
        dense = {0: [dict(normalize_spatial_object(o) or {}, track_id=o.get("track_id")
                          or f"o{k}", attributes=o.get("attributes") or {})
                     for k, o in enumerate(objects)]}
    varying = _varying(objects)
    uid_of: Dict[str, str] = {}
    obj_table: Dict[str, Dict[str, Any]] = {}
    frame_table: Dict[str, Dict[str, Any]] = {}
    for f in range(n_frames):
        entry: Dict[str, Any] = {"objects": {}}
        props: Dict[str, Any] = {}
        if frames:
            props["streams"] = {"lidar": {"uri": frames[f]}}
        if poses:
            props["transforms"] = {"lidar_to_world": {
                "src": "lidar", "dst": "world",
                "transform_src_to_dst": {"matrix4x4": [round(v, 9) for row in poses[f]
                                                       for v in row]}}}
        if props:
            entry["frame_properties"] = props
        for obj in sorted(dense.get(f, []), key=lambda o: str(o.get("track_id"))):
            if obj.get("type") not in (None, "cuboid_3d"):
                continue
            cub = _cuboid(obj, cs)
            if cub is None:
                continue
            track = str(obj.get("track_id"))
            uid = uid_of.setdefault(track, str(len(uid_of)))
            attrs = obj.get("attributes") or {}
            frame_level = set(per_keyframe) | varying.get(track, set())
            if uid not in obj_table:
                track_attrs = {k: v for k, v in attrs.items() if k not in frame_level}
                obj_table[uid] = {"name": track, "type": str(obj.get("label") or "object"),
                                  "frame_intervals": [], "_frames": []}
                data = _attr_entries(track_attrs)
                if data:
                    obj_table[uid]["object_data"] = data
            obj_table[uid]["_frames"].append(f)
            data = {"cuboid": [cub]}
            data.update(_attr_entries({k: v for k, v in attrs.items() if k in frame_level}))
            entry["objects"][uid] = {"object_data": data}
        frame_table[str(f)] = entry
    for record in obj_table.values():
        fs = sorted(record.pop("_frames"))
        intervals, start = [], fs[0]
        for a, b in zip(fs, fs[1:] + [None]):
            if b is None or b != a + 1:
                intervals.append({"frame_start": start, "frame_end": a})
                start = b
        record["frame_intervals"] = intervals
    stream: Dict[str, Any] = {"type": "lidar", "description": "point cloud"}
    if not frames and cloud:
        stream["uri"] = cloud
    doc = {
        "metadata": {"schema_version": SCHEMA_VERSION, "tagged_file": item_id,
                     "annotator": annotator, "comment": "Exported by Potato"},
        "coordinate_systems": {
            "world": {"type": "scene_cs", "parent": "", "children": ["lidar"]},
            "lidar": {"type": "sensor_cs", "parent": "world", "children": []}},
        "streams": {"lidar": stream},
        "objects": obj_table,
        "frames": frame_table,
        "frame_intervals": [{"frame_start": 0, "frame_end": n_frames - 1}],
    }
    return {"openlabel": doc}


class OpenLABELExporter(BaseExporter):
    format_name = "openlabel"
    description = "ASAM OpenLABEL 1.0 JSON: 3D boxes and tracks, with ego poses for sequences"
    file_extensions = [".json"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not any(s.get("annotation_type") == "spatial_annotation" for s in context.schemas):
            return False, "No spatial_annotation schema found in config"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.export import spatial_sequences as seq
        from potato.media.poses import PoseError, frame_poses
        from potato.server_utils.annotation_values import _parse_blob
        schemes = [s for s in context.schemas if s.get("annotation_type") == "spatial_annotation"]
        folder = os.path.join(output_path, "openlabel")
        os.makedirs(folder, exist_ok=True)
        files: List[str] = []
        warnings: List[str] = []
        users = {a.get("user_id") for a in context.annotations
                 if any((a.get("labels") or {}).get(s.get("name")) for s in schemes)}
        per_user = len(users) > 1
        skipped_types: Dict[str, int] = {}
        n_objects = 0
        for record in context.annotations:
            instance_id = str(record.get("instance_id", ""))
            item = context.items.get(instance_id) or {}
            for scheme in schemes:
                stored = (record.get("labels") or {}).get(scheme.get("name"))
                if not stored:
                    continue
                objects = [o for o in _parse_blob(stored) if isinstance(o, dict)]
                for o in objects:
                    if o.get("type") != "cuboid_3d":
                        skipped_types[str(o.get("type"))] = skipped_types.get(
                            str(o.get("type")), 0) + 1
                cloud = item.get(scheme.get("source_field") or "point_cloud")
                frames = seq.sequence_frames(cloud)
                try:
                    poses = frame_poses(cloud, item, scheme.get("pose_field")) if frames else None
                except PoseError as e:
                    warnings.append(f"{instance_id}: left out, its poses are unusable ({e})")
                    continue
                per_keyframe = tuple(a.get("name") for a in scheme.get("attributes") or []
                                     if isinstance(a, dict) and a.get("per_keyframe"))
                doc = openlabel_document(
                    objects, frames, poses, item_id=instance_id,
                    annotator=str(record.get("user_id") or ""), per_keyframe=per_keyframe,
                    cloud=str(cloud) if not frames and isinstance(cloud, str) else None)
                n_objects += len(doc["openlabel"]["objects"])
                stem = safe_path_part(instance_id)
                if per_user:
                    stem = f"{stem}__{safe_user_part(record.get('user_id'))}"
                if len(schemes) > 1:
                    stem = f"{stem}__{safe_path_part(scheme.get('name'))}"
                path = os.path.join(folder, f"{stem}.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(doc, f, indent=1, allow_nan=False)
                files.append(path)
        for kind, count in sorted(skipped_types.items()):
            warnings.append(f"{count} {kind} annotation(s) were not written: this export "
                            "carries 3D boxes.")
        return ExportResult(success=True, format_name=self.format_name,
                            files_written=files, warnings=warnings,
                            stats={"items": len(files), "objects": n_objects})
