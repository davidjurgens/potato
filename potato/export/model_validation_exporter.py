"""
The model-validation report as files: how good a model run is against the
people who labelled the same items, with their agreement as the ceiling.

Writes, for the run named by ``--option run=<key>`` (default ``field:<the
prediction field>``, the predictions in the items' data):

- ``model_validation.json``: the full report (see
  :func:`potato.model_validation.build_report`);
- ``model_validation.md``: the same, as tables to read;
- ``model_validation_items.csv``: one row per item, scheme and person, with
  the model's answer, the person's, and whether they agree.

Options: ``run``, ``compare`` (a second run, compared on the items both
cover), ``slice`` (an item field to break the numbers down by), ``schemes``
(comma-separated), ``n_boot`` (bootstrap replicates, default 1000; 0 for
none), ``seed``.
"""

from __future__ import annotations

import csv
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult


class _Item:
    def __init__(self, data):
        self._data = data

    def get_data(self):
        return self._data


class _Items:
    """The ExportContext's items, read the way the report reads the server's."""

    def __init__(self, items: Dict[str, dict]):
        self.items = items

    def get_instance_ids(self):
        return list(self.items)

    def get_item(self, iid):
        return _Item(self.items.get(iid) or {})


class _Person:
    def __init__(self, user_id: str, origin: Optional[dict]):
        self.user_id = user_id
        # Read by annotator_origin.origin_of, as the server reads a state's
        # origin: absent means a person, anything else is judged there.
        if origin:
            self.origin = origin
        self.answers: Dict[str, Dict[str, Any]] = {}
        self.spans: Dict[str, list] = {}
        self.saved: set = set()
        self.nothing: Dict[str, set] = {}

    def get_annotated_instance_ids(self):
        return set(self.saved)

    def has_annotated(self, iid):
        return iid in self.saved

    def get_nothing_schemas(self, iid):
        return self.nothing.get(iid) or set()

    def get_span_annotations(self, iid):
        # The server's shape: one flat collection across schemes, each span
        # naming its scheme.
        return self.spans.get(iid) or []

    def get_label_annotations(self, iid):
        return self.answers.get(iid) or {}

    def get_presentation_order(self, iid):
        # Export records are already in data order.
        return {}


class _People:
    def __init__(self, annotations: List[dict]):
        people: Dict[str, _Person] = {}
        for record in annotations:
            uid = str(record.get("user_id") or "")
            person = people.setdefault(uid, _Person(uid, record.get("_origin")))
            iid = str(record.get("instance_id"))
            labels = record.get("labels") or {}
            if labels:
                person.answers[iid] = labels
            for schema, spans in (record.get("spans") or {}).items():
                for span in spans or []:
                    if isinstance(span, dict):
                        person.spans.setdefault(iid, []).append({**span, "schema": schema})
            # A record is a saved item, even with no labels: "nothing to
            # mark" is an answer for a span scheme.
            person.saved.add(iid)
            person.nothing[iid] = set(record.get("_nothing_here") or ())
        self.people = list(people.values())

    def get_all_users(self):
        return self.people


def _cell(value: Any) -> str:
    """A CSV cell: text as it is, anything else as JSON."""
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, default=str)


def _md(report: Dict[str, Any]) -> str:
    def pct(x):
        return "n/a" if x is None else f"{100 * x:.1f}%"

    run = report.get("run") or {}
    lines = [f"# Model validation: {run.get('key')}", "",
             f"Model: {run.get('model') or 'unnamed'}, version {run.get('version') or 'n/a'}, "
             f"{run.get('n_predictions', 0)} predictions."]
    for note in run.get("notes") or []:
        lines.append(f"\nNote: {note}")
    if report.get("note"):
        lines.append(f"\n{report['note']}.")
    for name, s in (report.get("schemes") or {}).items():
        lines += ["", f"## {name} ({s.get('family')})", ""]
        if s.get("family") == "unsupported":
            lines.append(s.get("note", ""))
            continue
        ci = s.get("intervals") or {}

        def with_ci(key):
            iv = ci.get(key)
            return pct(s.get(key)) + (f" (95% CI {pct(iv[0])} to {pct(iv[1])})" if iv else "")
        cov = s.get("coverage") or {}
        lines += ["| | |", "|---|---|",
                  f"| Items predicted that people answered | {s.get('n_items_with_people', 0)} "
                  f"(of {cov.get('items_people_answered', 0)} people answered: "
                  f"coverage {pct(cov.get('coverage'))}) |",
                  f"| Model accuracy against each person ({s.get('n_items_with_people', 0)} items) "
                  f"| {with_ci('model_accuracy')} |",
                  f"| People against each other, the ceiling "
                  f"({s.get('n_items_with_two_people', 0)} items with 2+ people) | {with_ci('ceiling_accuracy')} |",
                  f"| Model minus ceiling, on those same items | {with_ci('accuracy_gap_to_ceiling')} |"]
        cal = s.get("calibration") or {}
        if cal.get("ece") is not None:
            lines.append(f"| Calibration error (ECE) | {cal['ece']:.3f} |")
        # After the table: a note between rows ended it, and the ECE row
        # printed as a stray line of pipes.
        for note in s.get("notes") or []:
            lines.append(f"\nNote: {note}.")
        spans = (s.get("detail") or {}).get("span_f1")
        if spans and (s.get("detail") or {}).get("note"):
            lines.append(f"\nSpan F1: {s['detail']['note']}.")
        if spans:
            lines += ["", "Span F1, the model's spans against each person's. Exact spans have the same "
                      "characters and label; overlapping spans share a character and a label.", "",
                      "| Spans | Precision | Recall | F1 | People F1 |", "|---|---|---|---|---|"]
            for mode, title in (("exact", "Exact"), ("overlap", "Overlapping")):
                m, h = spans[mode]["model_vs_people"], spans[mode]["people_vs_people"]
                lines.append(f"| {title} | {pct(m['precision'])} | {pct(m['recall'])} | "
                             f"{pct(m['f1'])} | {pct(h['f1']) if h else 'needs 2+ people'} |")
        per_label = (s.get("detail") or {}).get("per_label") or {}
        if per_label:
            lines += ["", "| Label | Precision | Recall | F1 |", "|---|---|---|---|"]
            for c, row in per_label.items():
                lines.append(f"| {c} | {pct(row['precision'])} | {pct(row['recall'])} | {pct(row['f1'])} |")
        per = (s.get("detail") or {}).get("per_class") or {}
        if per:
            lines += ["", "| Class | Precision | Recall | F1 | Support |", "|---|---|---|---|---|"]
            for c, row in per.items():
                lines.append(f"| {c} | {pct(row['precision'])} | {pct(row['recall'])} | "
                             f"{pct(row['f1'])} | {row['support']:g} |")
        nus = (s.get("detail") or {}).get("nuscenes")
        if nus:
            num = lambda v, f: "n/a" if v is None else f % v
            lines += ["", "3D boxes, nuScenes-style (centres matched within 0.5, 1, 2 and 4 m; "
                      "errors on the matches at 2 m):", "",
                      "| mAP | Translation error (m) | Scale error | Orientation error (rad) | "
                      "Detection score (subset) |", "|---|---|---|---|---|",
                      f"| {pct(nus['mAP'])} | {num(nus['ate'], '%.2f')} | {num(nus['ase'], '%.2f')} | "
                      f"{num(nus['aoe'], '%.2f')} | {pct(nus['nds_subset'])} |"]
            if nus.get("amota") is not None:
                lines.append(f"\nTracks (sequences): AMOTA {pct(nus['amota'])}.")
            if nus.get("note"):
                lines.append(f"\n{nus['note']}.")
        served = s.get("served")
        if served:
            lines += ["", "Served traffic (requests potato serve-model kept; weighted by one over "
                      "each one's chance of being kept):", "",
                      "| Served by (revision) | Labelled | Requests they stand for | Weighted | "
                      "Random draws only | Unweighted |", "|---|---|---|---|---|---|"]
            for rev, row in served.items():
                lines.append(f"| {rev} | {row['n_items']} | {row['estimated_requests']:.0f} | "
                             f"{pct(row['weighted_accuracy'])} | {pct(row['audit_accuracy'])} | "
                             f"{pct(row['unweighted_accuracy'])} |")
        sl = s.get("by_slice")
        if sl:
            lines += ["", f"By {sl['field']}{' (quartiles)' if sl.get('quartiles') else ''}:"
                      + (f" {sl['note']}." if sl.get("note") else ""), "",
                      f"| {sl['field']} | Items | Model vs people | People vs people |",
                      "|---|---|---|---|"]
            for k, row in sl["slices"].items():
                lines.append(f"| {k} | {row['n_items_with_people']} | {pct(row['model_accuracy'])} | "
                             f"{pct(row['ceiling_accuracy'])} |")
        comp = s.get("comparison")
        if comp and not comp.get("n_items") and comp.get("note"):
            lines.append(f"\nComparison: {comp['note']}.")
        if comp and comp.get("n_items"):
            iv = comp.get("difference_ci")
            lines.append(f"\nAgainst {report['compare_with']['key']} on {comp['n_items']} items: "
                         f"{pct(comp['accuracy_a'])} vs {pct(comp['accuracy_b'])}, difference "
                         f"{100 * comp['difference']:+.1f} points"
                         + (f" (95% CI {100 * iv[0]:+.1f} to {100 * iv[1]:+.1f})" if iv else "") + ".")
    return "\n".join(lines) + "\n"


class ModelValidationExporter(BaseExporter):
    format_name = "model_validation"
    description = "A model run scored against annotators, with their agreement as the ceiling"
    file_extensions = [".json", ".md", ".csv"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        from potato.model_review import prediction_field
        field = prediction_field(context.config)
        if any(isinstance((item or {}).get(field), dict) for item in context.items.values()):
            return True, ""
        return True, ("no item has predictions in the "
                      f"{field!r} field; name a training run with --option run=training:<id>")

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.model_review import prediction_field
        from potato.model_validation import build_report
        options = options or {}
        os.makedirs(output_path, exist_ok=True)
        run = options.get("run") or f"field:{prediction_field(context.config)}"
        schemes = [s.strip() for s in str(options.get("schemes") or "").split(",") if s.strip()]
        try:
            n_boot, seed = int(options.get("n_boot", 1000)), int(options.get("seed", 0))
        except (TypeError, ValueError):
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["n_boot and seed must be whole numbers"])
        try:
            report = build_report(context.config, _People(context.annotations),
                                  _Items(context.items), run, schemes=schemes or None,
                                  slice_field=options.get("slice") or None,
                                  compare_key=options.get("compare") or None,
                                  n_boot=n_boot, seed=seed, per_item=True)
        except ValueError as exc:
            return ExportResult(success=False, format_name=self.format_name, errors=[str(exc)])
        rows = []
        for name, s in report["schemes"].items():
            for item in s.pop("per_item", []):
                for comp in item["model_vs_people"]:
                    rows.append({"instance_id": item["instance_id"], "scheme": name,
                                 "annotator": comp["user"],
                                 "prediction": _cell(item["prediction"]),
                                 "confidence": item["confidence"],
                                 "answer": _cell(item["people"].get(comp["user"])),
                                 "agrees": comp["correct"], "loss": round(comp["loss"], 6)})
        files = []
        path = os.path.join(output_path, "model_validation.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, default=str)
        files.append(path)
        path = os.path.join(output_path, "model_validation.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(_md(report))
        files.append(path)
        path = os.path.join(output_path, "model_validation_items.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["instance_id", "scheme", "annotator", "prediction",
                                                   "confidence", "answer", "agrees", "loss"])
            writer.writeheader()
            writer.writerows(rows)
        files.append(path)
        warnings = [n for s in report["schemes"].values() for n in [s.get("note")] if n]
        if report.get("note"):
            warnings.append(report["note"])
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings, stats={"schemes": len(report["schemes"]),
                                                      "rows": len(rows)})
