"""Relations between video tracks, as scene graphs (JSON) and a table (CSV).

For every ``video_annotation`` scheme with ``relations``, writes:

* ``scene_graphs.json``: one entry per item, annotator and scheme, holding
  the tracks as objects (``{id, label, start_frame, end_frame}``) and the
  relations between them (``{id, subject, subject_label, predicate, object,
  object_label, start_frame, end_frame}``);
* ``relations.csv``: one row per relation, with the columns ``instance_id,
  user_id, schema, relation_id, subject, subject_label, predicate, object,
  object_label, start_frame, end_frame, media``.

``--option per_frame=true`` also writes ``scene_graph_frames.jsonl``: one line
per frame on which some relation holds, with the relations in force on that
frame and the objects they name, which is the shape frame-level scene-graph
benchmarks read.

Track ids are each annotator's own, so the same object has different ids
under different annotators. The agreement report matches tracks by position
first (``iaa/relations.py``). The boxes themselves are in the MOT, CVAT and
other tracking exports.
"""

import csv
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .csv_safety import spreadsheet_safe

COLUMNS = ["instance_id", "user_id", "schema", "relation_id", "subject", "subject_label",
           "predicate", "object", "object_label", "start_frame", "end_frame", "media"]


#: The most relation-frames the per-frame file expands to.
MAX_FRAME_ROWS = 2_000_000


def _schemes(context: ExportContext) -> List[dict]:
    return [s for s in context.schemas or []
            if s.get("annotation_type") == "video_annotation" and s.get("relations")
            and s.get("name")]


def _truthy(value: Any) -> bool:
    """An on/off option; anything else is an error rather than silently off."""
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    raise ValueError(f"per_frame must be true or false, not {value!r}")


class SceneGraphExporter(BaseExporter):
    format_name = "scene_graph"
    description = "Relations between video tracks, as scene-graph JSON and a CSV table"
    file_extensions = [".json", ".csv", ".jsonl"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not _schemes(context):
            return False, "No video_annotation scheme with relations in this project"
        return True, ""

    def graphs(self, context: ExportContext) -> List[Dict[str, Any]]:
        from potato.export.segments_exporter import _media_of
        from potato.server_utils.schemas.track_relations import (
            relations_of, stored_answer, track_frame_range)

        text_key = str(((context.config or {}).get("item_properties") or {})
                       .get("text_key") or "")
        out = []
        for record in context.annotations or []:
            labels = record.get("labels") or {}
            iid = str(record.get("instance_id", ""))
            uid = str(record.get("user_id", ""))
            item = (context.items or {}).get(iid) or {}
            for scheme in _schemes(context):
                name = scheme["name"]
                if name not in labels:
                    continue
                relations = relations_of(labels[name])
                if not relations:
                    continue
                tracks = stored_answer(labels[name]).get("tracks") or {}
                named = {r[side] for r in relations for side in ("subject", "object")}
                objects = []
                for track_id in sorted(named):
                    track = tracks.get(track_id) or {}
                    span = track_frame_range(track) or (None, None)
                    objects.append({"id": track_id, "label": track.get("label"),
                                    "start_frame": span[0], "end_frame": span[1]})
                out.append({"instance_id": iid, "user_id": uid, "schema": name,
                            "media": _media_of(item, scheme, text_key),
                            "objects": objects,
                            "relations": sorted(relations, key=lambda r: (
                                r["start_frame"], r["end_frame"], str(r["id"])))})
        out.sort(key=lambda g: (g["schema"], g["instance_id"], g["user_id"]))
        return out

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        options = options or {}
        try:
            per_frame = _truthy(options.get("per_frame", False))
        except ValueError as exc:
            return ExportResult(success=False, format_name=self.format_name, errors=[str(exc)])
        graphs = self.graphs(context)
        if not graphs:
            return ExportResult(
                success=False, format_name=self.format_name,
                errors=["No relations to export. Relations come from a video_annotation "
                        "scheme in tracking or combined mode with a relations block."])
        os.makedirs(output_path, exist_ok=True)
        written = []
        json_path = os.path.join(output_path, "scene_graphs.json")
        with open(json_path, "w", encoding="utf-8") as fh:
            json.dump(graphs, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        written.append(json_path)
        csv_path = os.path.join(output_path, "relations.csv")
        n_relations = 0
        with open(csv_path, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=COLUMNS)
            writer.writeheader()
            for graph in graphs:
                for rel in graph["relations"]:
                    n_relations += 1
                    row = {
                        "instance_id": graph["instance_id"], "user_id": graph["user_id"],
                        "schema": graph["schema"], "relation_id": rel["id"],
                        "subject": rel["subject"], "subject_label": rel["subject_label"],
                        "predicate": rel["predicate"], "object": rel["object"],
                        "object_label": rel["object_label"],
                        "start_frame": rel["start_frame"], "end_frame": rel["end_frame"],
                        "media": graph["media"]}
                    # Ids are free text in a posted answer (csv_safety.py).
                    writer.writerow({k: spreadsheet_safe(v) for k, v in row.items()})
        written.append(csv_path)
        warnings = []
        frame_rows = sum(r["end_frame"] - r["start_frame"] + 1
                         for g in graphs for r in g["relations"])
        if per_frame and frame_rows > MAX_FRAME_ROWS:
            warnings.append(f"per_frame skipped: the relations cover {frame_rows} frames "
                            f"and the per-frame file is limited to {MAX_FRAME_ROWS}")
        elif per_frame:
            frames_path = os.path.join(output_path, "scene_graph_frames.jsonl")
            with open(frames_path, "w", encoding="utf-8") as fh:
                for graph in graphs:
                    by_frame: Dict[int, List[dict]] = {}
                    for rel in graph["relations"]:
                        for frame in range(rel["start_frame"], rel["end_frame"] + 1):
                            by_frame.setdefault(frame, []).append(rel)
                    labels = {o["id"]: o["label"] for o in graph["objects"]}
                    for frame in sorted(by_frame):
                        rels = by_frame[frame]
                        ids = sorted({r[side] for r in rels for side in ("subject", "object")})
                        fh.write(json.dumps({
                            "instance_id": graph["instance_id"], "user_id": graph["user_id"],
                            "schema": graph["schema"], "frame": frame,
                            "objects": [{"id": i, "label": labels.get(i)} for i in ids],
                            "relations": [[r["subject"], r["predicate"], r["object"]]
                                          for r in rels]}, ensure_ascii=False) + "\n")
            written.append(frames_path)
        return ExportResult(
            success=True, format_name=self.format_name, files_written=written,
            warnings=warnings,
            stats={"num_relations": n_relations,
                   "num_annotators": len({g["user_id"] for g in graphs}),
                   "num_items": len({g["instance_id"] for g in graphs})})
