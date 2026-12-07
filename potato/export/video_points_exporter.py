"""Points on video frames, as JSON and CSV.

Writes every point a ``video_annotation`` scheme holds, one row each:

* frame and keyframe points (``point_marks: true``),
* point-track keyframes (``tracking_options.tools`` with ``point``).

``video_points.json`` is a list of rows; ``video_points.csv`` has the same
columns::

    instance_id, user_id, schema, source, mark_id, frame, time, x, y, label,
    keyframe, media

``source`` is ``frame``, ``keyframe`` or ``track``. ``mark_id`` is the
point's own id, or the track's id for a track. ``x`` and ``y`` are fractions
of the video picture, 0 to 1 from its top-left corner (the same convention as
the image ``landmark`` tool). ``frame`` is the page's frame number at the
scheme's ``video_fps`` (30 when unset); ``time`` is seconds into the video,
which does not depend on that rate.

Track rows are the keyframes the annotator placed. ``--option
interpolate=true`` adds a row for every frame between a track's first and
last keyframe, worked out as the page draws it (a straight line, or held for
``interpolation: constant``), with ``keyframe`` false on those rows and
``time`` left empty.

Boxes are not written here: MOT, CVAT and the other tracking formats carry
them.
"""

import csv
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .csv_safety import spreadsheet_safe

COLUMNS = ["instance_id", "user_id", "schema", "source", "mark_id", "frame", "time",
           "x", "y", "label", "keyframe", "media"]


def _schemes(context: ExportContext) -> List[dict]:
    return [s for s in context.schemas or []
            if s.get("annotation_type") == "video_annotation" and s.get("name")]


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in ("1", "true", "yes", "on")


class VideoPointsExporter(BaseExporter):
    format_name = "video_points"
    description = "Points marked on video frames and point tracks, as JSON and CSV"
    file_extensions = [".json", ".csv"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not _schemes(context):
            return False, "No video_annotation scheme in this project"
        return True, ""

    def rows(self, context: ExportContext, interpolate: bool = False) -> List[Dict[str, Any]]:
        from potato.export.segments_exporter import _media_of
        from potato.server_utils.video_points import (
            point_marks, point_tracks, track_point_at)

        text_key = str(((context.config or {}).get("item_properties") or {})
                       .get("text_key") or "")
        rows: List[Dict[str, Any]] = []
        for record in context.annotations or []:
            labels = record.get("labels") or {}
            iid = str(record.get("instance_id", ""))
            uid = str(record.get("user_id", ""))
            item = (context.items or {}).get(iid) or {}
            for scheme in _schemes(context):
                name = scheme["name"]
                if name not in labels:
                    continue
                media = _media_of(item, scheme, text_key)
                base = {"instance_id": iid, "user_id": uid, "schema": name, "media": media}
                for mark in point_marks(labels[name]):
                    rows.append(dict(base, source=mark["kind"], mark_id=mark["id"],
                                     frame=mark["frame"], time=mark["time"],
                                     x=round(mark["x"], 6), y=round(mark["y"], 6),
                                     label=mark["label"], keyframe=True))
                for track in point_tracks(labels[name]):
                    placed = {k[0]: k for k in track["keyframes"]}
                    frames = (range(track["keyframes"][0][0], track["keyframes"][-1][0] + 1)
                              if interpolate else sorted(placed))
                    for frame in frames:
                        if frame in placed:
                            _, time, x, y = placed[frame]
                        else:
                            x, y = track_point_at(track, frame)
                            time = None
                        rows.append(dict(base, source="track", mark_id=track["id"],
                                         frame=frame, time=time, x=round(x, 6),
                                         y=round(y, 6), label=track["label"],
                                         keyframe=frame in placed))
        rows.sort(key=lambda r: (r["schema"], r["instance_id"], r["user_id"], r["frame"],
                                 r["source"], r["mark_id"]))
        return rows

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        options = options or {}
        rows = self.rows(context, interpolate=_truthy(options.get("interpolate", False)))
        if not rows:
            return ExportResult(
                success=False, format_name=self.format_name,
                errors=["No video points to export. Points come from point_marks: true "
                        "(frame, keyframe or combined mode) or from point tracks "
                        "(tracking_options.tools including point)."])
        os.makedirs(output_path, exist_ok=True)
        json_path = os.path.join(output_path, "video_points.json")
        with open(json_path, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        csv_path = os.path.join(output_path, "video_points.csv")
        with open(csv_path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: ("" if row.get(k) is None else spreadsheet_safe(row[k]))
                                 for k in COLUMNS})
        return ExportResult(
            success=True, format_name=self.format_name,
            files_written=[json_path, csv_path],
            stats={"num_points": len(rows),
                   "num_annotators": len({r["user_id"] for r in rows}),
                   "num_items": len({r["instance_id"] for r in rows})})
