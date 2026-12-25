"""
Exporters for ``interval_label`` answers (labels on a ``time_series`` signal).

``interval_label`` (format name)
    ``intervals.csv`` and ``intervals.jsonl``: one row per labelled interval
    or point event, with ``user_id, instance_id, schema, kind, start, end,
    duration, label, channel, source``. A point event has ``kind: event``,
    ``start == end`` and duration 0. Times are seconds from the start of the
    recording (or the recording's own time unit for CSV/Parquet data).

``bids_events`` (format name)
    One BIDS ``events.tsv`` per annotator and item, at
    ``<output>/<user>/<instance>_events.tsv`` (file names made safe), with the
    columns ``onset, duration, trial_type, channel``, plus one
    ``events.json`` sidecar per scheme describing them. Use one per scheme
    when a project has several: the scheme name goes into the folder
    (``<output>/<scheme>/<user>/...``) when there is more than one.

``edf_annotations`` (format name)
    One annotation-only EDF+ file per annotator and item, at
    ``<output>/<user>/<instance>_annotations.edf``: a single "EDF Annotations"
    signal whose TALs hold every interval (onset and duration) and point
    event (onset only). A channel is written into the text as
    ``label@@channel``, as MNE-Python's own EDF export does.
    ``mne.read_annotations`` returns that text whole; MNE splits it into
    label and channel only when it reads the annotations with a recording
    that has the channel (``mne.io.read_raw_edf``). No patient or recording
    identification is written.

``wfdb_atr`` (format name)
    One WFDB annotation file per annotator and item, at
    ``<output>/<user>/<record>.potato``, written with the ``wfdb`` library (the
    ``signals`` extra). ``<record>`` is the source record's name when the item
    is a WFDB record, else the instance id. Sample numbers are times x the
    recording's sampling rate, so the recording is opened to read the rate
    (or pass ``--option fs=<Hz>``). An event whose label is a standard WFDB
    beat or event symbol (``N``, ``V``, ``A``, ...) is written as that symbol;
    any other event is a comment annotation (``"``) with the label as its
    text. An interval is a waveform onset ``(`` and offset ``)`` pair with the
    label as both aux notes, so overlapping intervals and gaps survive.
    ``--option annotation_extension=<ext>`` changes the extension (the WFDB
    annotator name). The default is ``potato`` rather than ``atr`` because
    ``atr`` is the reference annotator of PhysioNet records: a ``.atr`` file
    copied beside a record replaces its reference annotations. Choosing
    ``atr`` is allowed and the export warns.

With several schemes, both write one folder per scheme, as ``bids_events``
does.

The generic CSV/JSONL exports also carry the answer, as one JSON cell per
scheme; these give one row or file per interval set instead.
"""

from __future__ import annotations

import csv
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .csv_safety import spreadsheet_safe
from .option_safety import safe_path_part, safe_user_part

COLUMNS = ["user_id", "instance_id", "schema", "kind", "start", "end", "duration",
           "label", "channel", "source"]


def _schemes(context: ExportContext) -> Dict[str, dict]:
    return {s["name"]: s for s in context.schemas or []
            if s.get("annotation_type") == "interval_label"}


def decode_answer(labels: Any, schema: str) -> Optional[Dict[str, List[dict]]]:
    """The stored ``{"intervals", "events"}`` for one scheme, or None."""
    from potato.science.signals import normalize_annotations
    if not isinstance(labels, dict):
        return None
    raw = labels.get(schema)
    # {label_name: stored}, unwrapped unless it already is the answer. Tested
    # on the value types: a scheme named "events" stores {"events": "<json>"}.
    is_answer = isinstance(raw, dict) and (isinstance(raw.get("intervals"), list)
                                           or isinstance(raw.get("events"), list))
    if isinstance(raw, dict) and not is_answer and schema in raw:
        raw = raw[schema]
    elif isinstance(raw, dict) and not is_answer and len(raw) == 1:
        raw = next(iter(raw.values()))
    if isinstance(raw, str):
        if not raw.strip():
            return None
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if raw is None:
        return None
    try:
        return normalize_annotations(raw, strict=False)
    except ValueError:
        return None


def _rows(context: ExportContext) -> Tuple[List[Dict[str, Any]], Dict[Tuple[str, str, str], dict]]:
    rows: List[Dict[str, Any]] = []
    answers: Dict[Tuple[str, str, str], dict] = {}
    names = _schemes(context)
    for ann in context.annotations:
        uid, iid = str(ann.get("user_id", "")), str(ann.get("instance_id", ""))
        for name in names:
            answer = decode_answer(ann.get("labels") or {}, name)
            if not answer or not (answer["intervals"] or answer["events"]):
                continue
            answers[(name, uid, iid)] = answer
            for iv in answer["intervals"]:
                rows.append({"user_id": uid, "instance_id": iid, "schema": name, "kind": "interval",
                             "start": iv["start"], "end": iv["end"],
                             "duration": round(iv["end"] - iv["start"], 6), "label": iv["label"],
                             "channel": iv.get("channel") or "", "source": iv.get("source", "annotator")})
            for ev in answer["events"]:
                rows.append({"user_id": uid, "instance_id": iid, "schema": name, "kind": "event",
                             "start": ev["time"], "end": ev["time"], "duration": 0,
                             "label": ev["label"], "channel": ev.get("channel") or "",
                             "source": ev.get("source", "annotator")})
    rows.sort(key=lambda r: (r["schema"], r["user_id"], r["instance_id"], r["start"]))
    return rows, answers


class IntervalLabelExporter(BaseExporter):
    format_name = "interval_label"
    description = "Signal labels: one CSV/JSONL row per interval or point event"
    file_extensions = [".csv", ".jsonl"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if not _schemes(context):
            return False, "No interval_label scheme in this project"
        if not context.annotations:
            return False, "No annotations to export"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        rows, _answers = _rows(context)
        if not rows:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["No interval_label answers to export"])
        os.makedirs(output_path, exist_ok=True)
        csv_path = os.path.join(output_path, "intervals.csv")
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows({k: spreadsheet_safe(v) for k, v in r.items()} for r in rows)
        jsonl_path = os.path.join(output_path, "intervals.jsonl")
        with open(jsonl_path, "w", encoding="utf-8") as f:
            for r in rows:
                r = dict(r)
                r["channel"] = r["channel"] or None
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        return ExportResult(success=True, format_name=self.format_name,
                            files_written=[csv_path, jsonl_path],
                            stats={"num_rows": len(rows),
                                   "num_intervals": sum(r["kind"] == "interval" for r in rows),
                                   "num_events": sum(r["kind"] == "event" for r in rows)})


class BIDSEventsExporter(BaseExporter):
    format_name = "bids_events"
    description = "Signal labels as BIDS events.tsv files (onset, duration, trial_type, channel)"
    file_extensions = [".tsv", ".json"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        return IntervalLabelExporter().can_export(context)

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.science.converters.bids_events import dumps_sidecar, write_bids_events
        from potato.server_utils.schemas.interval_label import labels_of
        _rows_, answers = _rows(context)
        if not answers:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["No interval_label answers to export"])
        schemes = _schemes(context)
        several = len({k[0] for k in answers}) > 1
        files: List[str] = []
        os.makedirs(output_path, exist_ok=True)
        for name in sorted({k[0] for k in answers}):
            base = os.path.join(output_path, safe_path_part(name)) if several else output_path
            os.makedirs(base, exist_ok=True)
            levels = {lab["name"]: (lab["tooltip"] or lab["name"]) for lab in labels_of(schemes[name])}
            for (_n, _u, _i), a in answers.items():
                if _n == name:
                    for x in a["intervals"] + a["events"]:
                        levels.setdefault(x["label"], x["label"])
            side = os.path.join(base, "events.json")
            with open(side, "w", encoding="utf-8") as f:
                f.write(dumps_sidecar(levels))
            files.append(side)
        for (name, uid, iid), answer in sorted(answers.items()):
            base = os.path.join(output_path, safe_path_part(name)) if several else output_path
            folder = os.path.join(base, safe_user_part(uid))
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"{safe_path_part(iid)}_events.tsv")
            write_bids_events(answer, path)
            files.append(path)
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            stats={"num_files": len(answers)})


def _folder(output_path: str, scheme: str, several: bool, uid: str) -> str:
    base = os.path.join(output_path, safe_path_part(scheme)) if several else output_path
    folder = os.path.join(base, safe_user_part(uid))
    os.makedirs(folder, exist_ok=True)
    return folder


class EDFAnnotationsExporter(BaseExporter):
    """Annotation-only EDF+ files, readable by EDFbrowser, MNE-Python
    (``mne.read_annotations``) and Potato's own ``preannotation_field``."""

    format_name = "edf_annotations"
    description = "Signal labels as annotation-only EDF+ files (TALs), one per annotator and item"
    file_extensions = [".edf"]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        return IntervalLabelExporter().can_export(context)

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.science.converters.edf import write_edf_annotations
        _rows_, answers = _rows(context)
        if not answers:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["No interval_label answers to export"])
        several = len({k[0] for k in answers}) > 1
        files: List[str] = []
        total = 0
        for (name, uid, iid), answer in sorted(answers.items()):
            path = os.path.join(_folder(output_path, name, several, uid),
                                f"{safe_path_part(iid)}_annotations.edf")
            total += write_edf_annotations(path, answer)
            files.append(path)
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            stats={"num_files": len(files), "num_annotations": total})


def _sampling_rate(context: ExportContext, scheme: dict, iid: str) -> Tuple[Optional[float], str, str]:
    """``(rate, record name, problem)`` for an item's recording."""
    field = scheme.get("signal_field")
    item = context.items.get(iid) if isinstance(context.items, dict) else None
    if hasattr(item, "get_data"):
        item = item.get_data()
    value = (item or {}).get(field) if field else None
    if value in (None, ""):
        return None, safe_path_part(iid), (f"item {iid} has no '{field}' signal to read the "
                                           f"sampling rate from")
    record = safe_path_part(iid)
    if isinstance(value, str) and value.lower().endswith(".hea"):
        record = safe_path_part(os.path.splitext(os.path.basename(value))[0])
    try:
        from potato.science.signal_store import open_signal
        options = {}
        for f in ((context.config or {}).get("instance_display") or {}).get("fields") or []:
            if isinstance(f, dict) and f.get("key") == field:
                options = dict(f.get("display_options") or {})
                options.update({k: v for k, v in f.items() if k not in ("key", "type",
                                                                         "display_options")})
        from potato.server_utils.item_files import reading_item
        with reading_item(item if isinstance(item, dict) else {}):
            _key, rec = open_signal(context.config or {}, value, options)
    except Exception as e:      # noqa: BLE001 - reported per item, the rest still export
        return None, record, f"item {iid}: the recording could not be opened ({e})"
    rates = [c.sampling_rate for c in rec.channels if c.sampling_rate]
    if not rates:
        return None, record, (f"item {iid}: the recording is irregularly sampled, so times "
                              f"cannot be turned into sample numbers")
    return float(max(rates)), record, ""


def _wfdb_symbols() -> set:
    from wfdb.io.annotation import ann_labels
    return {lab.symbol for lab in ann_labels} - {" ", "(", ")", "+", '"'}


#: The WFDB annotator name (file extension) ``wfdb_atr`` writes by default.
#: Not ``atr``: that is a PhysioNet record's reference annotator, and a file
#: with that extension copied beside the record would replace it.
WFDB_ANNOTATOR = "potato"


class WFDBAnnotationsExporter(BaseExporter):
    """WFDB annotation files (``.potato`` by default), written with the
    ``wfdb`` library."""

    format_name = "wfdb_atr"
    description = ("Signal labels as WFDB annotation files (annotator 'potato', "
                   "not the reference 'atr'), one per annotator and item")
    file_extensions = ["." + WFDB_ANNOTATOR]

    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        ok, why = IntervalLabelExporter().can_export(context)
        if not ok:
            return ok, why
        try:
            import wfdb  # noqa: F401
        except ImportError:
            return False, "needs wfdb: pip install 'potato-annotation[signals]'"
        return True, ""

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        import numpy as np
        options = options or {}
        ok, why = self.can_export(context)
        if not ok:
            return ExportResult(success=False, format_name=self.format_name, errors=[why])
        import wfdb
        ext = str(options.get("annotation_extension") or WFDB_ANNOTATOR)
        # wfdb.wrann takes letters only ("extension must only comprise of
        # letters"); isascii keeps out letters wfdb's readers would not expect.
        if not (ext.isascii() and ext.isalpha()):
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["annotation_extension must be letters only, "
                                        f"such as {WFDB_ANNOTATOR}"])
        early_warnings: List[str] = []
        if ext.lower() == "atr":
            early_warnings.append(
                "annotation_extension=atr: copying these files beside a PhysioNet "
                "record replaces its reference annotations (<record>.atr); keep "
                "them in a separate folder")
        fixed_fs = None
        if options.get("fs") not in (None, ""):
            try:
                fixed_fs = float(options["fs"])
            except (TypeError, ValueError):
                fixed_fs = None
            if not fixed_fs or fixed_fs <= 0:
                return ExportResult(success=False, format_name=self.format_name,
                                    errors=["fs must be a positive number of samples per second"])
        _rows_, answers = _rows(context)
        if not answers:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=["No interval_label answers to export"])
        schemes = _schemes(context)
        symbols = _wfdb_symbols()
        several = len({k[0] for k in answers}) > 1
        files: List[str] = []
        warnings: List[str] = list(early_warnings)
        total = 0
        for (name, uid, iid), answer in sorted(answers.items()):
            fs, record, problem = _sampling_rate(context, schemes[name], iid)
            if fixed_fs:
                fs = fixed_fs
            if not fs:
                warnings.append(f"{problem}; not written (pass --option fs=<Hz>)")
                continue
            folder = _folder(output_path, name, several, uid)
            own = safe_path_part(iid)
            if record != own and os.path.exists(os.path.join(folder, f"{record}.{ext}")):
                record = own
            marks = []          # (sample, order, symbol, aux)

            def note(label, channel):
                text = str(label).replace("\x00", " ")
                return f"{text}@@{channel}" if channel else text

            for iv in answer["intervals"]:
                a = int(round(iv["start"] * fs))
                b = int(round(iv["end"] * fs))
                if a < 0:
                    continue
                aux = note(iv["label"], iv.get("channel"))
                marks.append((a, 1, "(", aux))
                marks.append((max(b, a + 1), 0, ")", aux))
            for ev in answer["events"]:
                t = int(round(ev["time"] * fs))
                if t < 0:
                    continue
                if ev["label"] in symbols:
                    aux = f"@@{ev['channel']}" if ev.get("channel") else ""
                    marks.append((t, 2, ev["label"], aux))
                else:
                    marks.append((t, 2, '"', note(ev["label"], ev.get("channel"))))
            if not marks:
                continue
            marks.sort(key=lambda m: (m[0], m[1]))
            try:
                wfdb.wrann(record, ext, np.array([m[0] for m in marks], dtype=np.int64),
                           symbol=[m[2] for m in marks], aux_note=[m[3] for m in marks],
                           fs=fs, write_dir=folder)
            except Exception as e:      # noqa: BLE001 - wfdb raises bare Exception
                warnings.append(f"item {iid} ({uid}): the annotation file could not be "
                                f"written ({e})")
                continue
            files.append(os.path.join(folder, f"{record}.{ext}"))
            total += len(marks)
        if not files:
            return ExportResult(success=False, format_name=self.format_name,
                                errors=warnings or ["No annotations to write"])
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings,
                            stats={"num_files": len(files), "num_annotations": total})
