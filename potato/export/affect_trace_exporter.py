"""
Affect grid exporter (format ``affect_trace``).

Reads ``affect_grid`` answers, on items and on phase pages, and writes:

    affect_points.csv   one row per answer: the placed point
                        (instance_id, user_id, schema, page, x, y)
    affect_trace.csv    one row per sample of a continuous scheme, in time
                        order (instance_id, user_id, schema, page, t, x, y)

``x`` and ``y`` are in each axis's configured range, ``y`` growing upwards;
``t`` is the media time in seconds. The axis names of each scheme are in the
``x_axis`` and ``y_axis`` columns. affect_trace.csv is written only when some
scheme recorded a trace.
"""

from __future__ import annotations

import csv
import os
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .csv_safety import spreadsheet_safe


def _safe(row):
    """``row`` with annotator-written text kept from running as a spreadsheet formula."""
    return {k: spreadsheet_safe(v) for k, v in row.items()}


POINT_COLUMNS = ["instance_id", "user_id", "schema", "page", "x_axis", "y_axis", "x", "y"]
TRACE_COLUMNS = ["instance_id", "user_id", "schema", "page", "x_axis", "y_axis", "t", "x", "y"]


class AffectTraceExporter(BaseExporter):
    format_name = "affect_trace"
    description = ("Affect grid answers: the placed point per annotator, and the "
                   "continuous (t, x, y) trace recorded during playback")
    file_extensions = [".csv"]

    def _schemes(self, context: ExportContext) -> Dict[str, dict]:
        out: Dict[str, dict] = {}
        for s in context.schemas or []:
            if isinstance(s, dict) and s.get("annotation_type") == "affect_grid" and s.get("name"):
                out[str(s["name"])] = s
        phases = (context.config or {}).get("phases")
        entries = phases.values() if isinstance(phases, dict) else (phases or [])
        for phase in entries:
            if isinstance(phase, dict):
                for s in phase.get("annotation_schemes") or []:
                    if (isinstance(s, dict) and s.get("annotation_type") == "affect_grid"
                            and s.get("name")):
                        out.setdefault(str(s["name"]), s)
        return out

    def _records(self, context: ExportContext, schemes: Dict[str, dict]
                 ) -> List[Tuple[str, str, str, str, dict]]:
        """(instance_id, user_id, schema, page, {label: value}) per answer."""
        out = []
        for ann in context.annotations or []:
            labels = ann.get("labels") or {}
            for name in schemes:
                entry = labels.get(name)
                if isinstance(entry, dict) and entry:
                    out.append((str(ann.get("instance_id", "")), str(ann.get("user_id", "")),
                                name, "", entry))
        latest: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        for row in context.phase_responses or []:
            name = row.get("schema")
            if name not in schemes or row.get("superseded") or row.get("hidden"):
                continue
            key = (str(row.get("user_id", "")), str(name), str(row.get("page", "")))
            latest.setdefault(key, {})[str(row.get("label_name"))] = row.get("value")
        for (user, name, page), entry in latest.items():
            out.append(("", user, name, page, entry))
        return out

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        schemes = self._schemes(context)
        if not schemes:
            return False, "No affect_grid scheme in this project"
        if not self._records(context, schemes):
            return False, "No affect_grid answers yet"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.server_utils.schemas.affect_grid import axis_names, parse_point, parse_trace

        schemes = self._schemes(context)
        if not schemes:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["No affect_grid scheme in this project"])
        points, samples, warnings = [], [], []
        for instance_id, user_id, name, page, entry in self._records(context, schemes):
            x_name, y_name = axis_names(schemes[name])
            point = parse_point(entry.get(name))
            if point is None and entry.get(name) not in (None, ""):
                warnings.append(f"{user_id} / {instance_id or page} / {name}: the stored "
                                f"point is not {{x, y}} JSON and was skipped")
            if point is not None:
                points.append({"instance_id": instance_id, "user_id": user_id, "schema": name,
                               "page": page, "x_axis": x_name, "y_axis": y_name,
                               "x": point["x"], "y": point["y"]})
            for t, x, y in parse_trace(entry.get("_data")):
                samples.append({"instance_id": instance_id, "user_id": user_id, "page": page,
                                "schema": name, "x_axis": x_name, "y_axis": y_name,
                                "t": t, "x": x, "y": y})

        os.makedirs(output_path, exist_ok=True)
        files = []
        path = os.path.join(output_path, "affect_points.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=POINT_COLUMNS)
            w.writeheader()
            w.writerows(_safe(r) for r in sorted(points, key=lambda r: (
                r["schema"], r["instance_id"], r["page"], r["user_id"])))
        files.append(path)
        if samples:
            path = os.path.join(output_path, "affect_trace.csv")
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=TRACE_COLUMNS)
                w.writeheader()
                # Sorted by time within each (schema, item, annotator).
                w.writerows(_safe(r) for r in sorted(samples, key=lambda r: (
                    r["schema"], r["instance_id"], r["page"], r["user_id"], r["t"])))
            files.append(path)
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings,
                            stats={"points": len(points), "trace_samples": len(samples)})
