"""
DOTA oriented-box labels, for images and for video tracks; and YOLO-OBB
labels for video tracks.

DOTA (v1.0/1.5 text) writes one file per image under ``labelTxt/``::

    imagesource:Potato
    gsd:null
    x1 y1 x2 y2 x3 y3 x4 y4 category difficult

the four corners in pixels, clockwise round the box on screen starting from
its (unturned) top-left, as :func:`cv_utils.rotated_box_corners` gives them;
loaders skip the two header lines (fewer than nine fields). ``category`` is the
label with spaces turned into hyphens (DOTA's ``small-vehicle``), and
``difficult`` is 1 when the object has a true ``difficult`` attribute.

* Images (``image_annotation``): rotated boxes as drawn, upright boxes as
  their four corners, four-point polygons as they are; other polygons,
  ellipses and masks as the upright box enclosing them, counted in a warning.
* Video tracks (``video_annotation`` in tracking mode, boxes or rotated
  boxes): one file per frame the track spans, ``labelTxt/<sequence>/
  <frame>.txt`` with the real frame numbered from 1 as MOT numbers it, boxes
  interpolated between keyframes as the page draws them (rotated ones turn
  the short way round). Pixel sizes come from the item or ffprobe, as for
  MOT.

``yolo_obb_video`` writes the same video tracks as Ultralytics YOLO-OBB:
``labels/<sequence>/<frame>.txt`` with ``class x1 y1 ... x4 y4`` as fractions
of the frame, and ``data.yaml`` naming the classes.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Iterator, List, Optional, Tuple

from potato.export.option_safety import safe_path_part, safe_user_part

from .base import BaseExporter, ExportContext, ExportResult

logger = logging.getLogger(__name__)

HEADER = "imagesource:Potato\ngsd:null\n"


def dota_category(label: str) -> str:
    return "-".join(str(label).split()) or "object"


def _difficult(attributes: Any) -> int:
    value = (attributes or {}).get("difficult") if isinstance(attributes, dict) else None
    return 1 if value in (True, 1, "1", "true", "yes") else 0


def _line(corners, category: str, difficult: int) -> str:
    return " ".join(f"{x:.1f} {y:.1f}" for x, y in corners) + f" {category} {difficult}"


def video_track_frames(context: ExportContext, options: dict,
                       warnings: List[str]) -> Iterator[Dict[str, Any]]:
    """Every box of every video track, frame by frame, in pixels:
    ``{sequence, frame (1-based), label, corners, attributes, width, height}``.
    Point tracks and videos of unknown size are left out, with warnings."""
    from potato.export.mot_exporter import (_box_between, _is_tracking_video, _number,
                                            _normalized_keyframes, _real_frame,
                                            _video_size, box_pixels)
    from potato.server_utils.iaa.attribute_agreement import track_objects
    from potato.server_utils.track_attributes import attributes_at
    from potato.server_utils.video_points import is_point_keyframe

    schemes = [s for s in context.schemas if _is_tracking_video(s)]
    users = {a.get("user_id") for a in context.annotations}
    no_size: List[str] = []
    points = 0
    for record in context.annotations:
        instance_id = str(record.get("instance_id", ""))
        item = context.items.get(instance_id, {})
        for scheme in schemes:
            tracks = track_objects((record.get("labels") or {}).get(scheme.get("name")))
            boxes = [t for t in tracks if not ((t.get("keyframes") or {}) and all(
                is_point_keyframe(kf) for kf in (t.get("keyframes") or {}).values()))]
            points += len(tracks) - len(boxes)
            if not boxes:
                continue
            width, height, probed_fps = _video_size(context, item, scheme, options)
            if not width or not height:
                no_size.append(instance_id)
                continue
            page_fps = _number(scheme.get("video_fps")) or 30.0
            fps = probed_fps or page_fps
            sequence = instance_id if len(users) <= 1 \
                else f"{instance_id}__{safe_user_part(record.get('user_id'))}"
            if len(schemes) > 1:
                sequence += f"__{scheme.get('name')}"
            for track in boxes:
                keyframes = _normalized_keyframes(track, page_fps, fps)
                if not keyframes:
                    continue
                hold = (track.get("interpolation") or "linear") == "constant"
                frame_of = (lambda key, kf, _p=page_fps, _f=fps: _real_frame(key, kf, _p, _f))
                for frame in range(keyframes[0][0], keyframes[-1][0] + 1):
                    box = _box_between(keyframes, frame, hold=hold)
                    *_xywh, corners = box_pixels(box, width, height)
                    yield {"sequence": safe_path_part(sequence, "sequence"),
                           "frame": frame + 1, "label": str(track.get("label") or ""),
                           "corners": corners,
                           "attributes": attributes_at(track, frame, frame_of),
                           "width": width, "height": height}
    if no_size:
        warnings.append(
            f"{len(no_size)} video(s) were not written because their pixel size is unknown: "
            "pass --option width=... --option height=..., add width and height to the "
            f"items, or install ffprobe. {', '.join(sorted(set(no_size))[:10])}")
    if points:
        warnings.append(f"{points} point track(s) were not written: a point has no box.")


class DOTAExporter(BaseExporter):
    format_name = "dota"
    description = "DOTA oriented boxes (labelTxt/*.txt), from images and from video tracks"
    file_extensions = [".txt"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        from potato.export.mot_exporter import _is_tracking_video
        if not any(s.get("annotation_type") == "image_annotation" or _is_tracking_video(s)
                   for s in context.schemas):
            return False, ("No image_annotation schema, and no video_annotation scheme in "
                           "tracking or combined mode, found in config")
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        options = options or {}
        warnings: List[str] = []
        files: List[str] = []
        folder = os.path.join(output_path, "labelTxt")
        os.makedirs(folder, exist_ok=True)
        n_objects = self._images(context, folder, warnings, files)

        by_file: Dict[Tuple[str, int], List[str]] = {}
        for box in video_track_frames(context, options, warnings):
            by_file.setdefault((box["sequence"], box["frame"]), []).append(
                _line(box["corners"], dota_category(box["label"]),
                      _difficult(box["attributes"])))
        for (sequence, frame), lines in sorted(by_file.items()):
            path = os.path.join(folder, sequence, f"{frame:06d}.txt")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(HEADER + "\n".join(lines) + "\n")
            files.append(path)
            n_objects += len(lines)
        return ExportResult(success=True, format_name=self.format_name,
                            files_written=files, warnings=warnings,
                            stats={"files": len(files), "objects": n_objects})

    def _images(self, context, folder, warnings, files) -> int:
        from .cv_utils import (extract_image_annotations, get_image_dimensions,
                               get_image_filename, label_file_paths,
                               normalize_annotation_object)
        annotated = [a for a in context.annotations if extract_image_annotations(a)]
        if not annotated:
            return 0
        annotators = sorted({str(a.get("user_id", "")) for a in annotated})
        per_user = len(annotators) > 1
        paths = label_file_paths({
            a.get("instance_id", ""): (get_image_filename(
                context.items.get(a.get("instance_id", ""), {}), context.config)
                or a.get("instance_id", "")) for a in annotated})
        enclosed: Dict[str, int] = {}
        n = 0
        for ann in annotated:
            iid = ann.get("instance_id", "")
            item = context.items.get(iid, {})
            w, h = get_image_dimensions(item, config=context.config, annotation=ann)
            if w <= 0 or h <= 0:
                warnings.append(f"Skipping {iid}: no image dimensions")
                continue
            lines = []
            for _schema, objects in extract_image_annotations(ann):
                for obj in objects:
                    kind = obj.get("type", "")
                    if kind == "landmark":
                        continue
                    canon = normalize_annotation_object(obj, w, h)
                    if canon is None:
                        warnings.append(f"Unusable {kind} in {iid}, skipping")
                        continue
                    if kind == "rotated_bbox":
                        corners = canon["points"]
                    elif kind == "polygon" and len(canon.get("points") or []) == 4:
                        corners = canon["points"]
                    else:
                        if kind != "bbox":
                            enclosed[kind] = enclosed.get(kind, 0) + 1
                        bx, by, bw, bh = canon["bbox"]
                        corners = [[bx, by], [bx + bw, by], [bx + bw, by + bh], [bx, by + bh]]
                    lines.append(_line(corners, dota_category(obj.get("label", "")),
                                       _difficult(obj.get("attributes"))))
            rel = paths.get(iid, iid)
            if per_user:
                rel = f"{safe_user_part(ann.get('user_id'))}/{rel}"
            path = os.path.join(folder, *f"{rel}.txt".split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(HEADER + "".join(line + "\n" for line in lines))
            files.append(path)
            n += len(lines)
        for kind, count in sorted(enclosed.items()):
            warnings.append(f"{count} {kind} shape(s) were written as the upright box "
                            "enclosing them: DOTA objects are quadrilaterals.")
        if per_user:
            warnings.append(f"{len(annotators)} annotators drew boxes: wrote one label set "
                            "per annotator under labelTxt/<annotator>/.")
        return n


class YOLOOBBVideoExporter(BaseExporter):
    format_name = "yolo_obb_video"
    description = "Ultralytics YOLO-OBB labels per video frame, from box and rotated-box tracks"
    file_extensions = [".txt", ".yaml"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        from potato.export.mot_exporter import _is_tracking_video
        if not any(_is_tracking_video(s) for s in context.schemas):
            return False, "No video_annotation scheme in tracking or combined mode found in config"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.export.mot_exporter import _is_tracking_video
        options = options or {}
        warnings: List[str] = []
        files: List[str] = []
        names: List[str] = []
        for scheme in context.schemas:
            if _is_tracking_video(scheme):
                for label in scheme.get("labels") or []:
                    name = label.get("name") if isinstance(label, dict) else label
                    if name is not None and str(name) not in names:
                        names.append(str(name))
        boxes = list(video_track_frames(context, options, warnings))
        # Labels the schemes do not list, in a fixed order, so class ids do
        # not depend on which annotation came first.
        names += sorted({b["label"] for b in boxes} - set(names))
        by_file: Dict[Tuple[str, int], List[str]] = {}
        clamped = 0
        for box in boxes:
            w, h = box["width"], box["height"]
            if any(not (0 <= x <= w and 0 <= y <= h) for x, y in box["corners"]):
                clamped += 1
            coords = " ".join(f"{min(max(x / w, 0.0), 1.0):.6f} {min(max(y / h, 0.0), 1.0):.6f}"
                              for x, y in box["corners"])
            by_file.setdefault((box["sequence"], box["frame"]), []).append(
                f"{names.index(box['label'])} {coords}")
        labels = os.path.join(output_path, "labels")
        for (sequence, frame), lines in sorted(by_file.items()):
            path = os.path.join(labels, sequence, f"{frame:06d}.txt")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            files.append(path)
        os.makedirs(output_path, exist_ok=True)
        data_yaml = os.path.join(output_path, "data.yaml")
        with open(data_yaml, "w", encoding="utf-8") as fh:
            # JSON strings are valid YAML, quoted as YAML needs them; repr()
            # is not (a label with an apostrophe broke the file).
            fh.write("# Labels only: put each frame's picture under images/<video>/\n"
                     f"path: {json.dumps(output_path)}\ntrain: images\nval: images\n"
                     f"nc: {len(names)}\nnames: {json.dumps(names, ensure_ascii=False)}\n")
        files.append(data_yaml)
        if clamped:
            warnings.append(f"{clamped} box(es) reach past the frame edge; YOLO-OBB corners "
                            "were clamped to the frame.")
        return ExportResult(success=True, format_name=self.format_name,
                            files_written=files, warnings=warnings,
                            stats={"frames": len(by_file),
                                   "objects": sum(len(v) for v in by_file.values()),
                                   "num_classes": len(names)})
