"""
Music annotation exports: JAMS, MIREX-style lab files, and a score report.

These read ``tiered_annotation`` schemes whose tiers carry a ``music_role``
(see :mod:`potato.music`).

- ``jams``: one JAMS file per item and annotator, ``<id>_<user>.jams``, with a
  beat, chord, key_mode or segment_open annotation per music tier. When the
  item's audio is a file in the project's media directory, its SHA-256 is
  recorded under ``file_metadata.identifiers.sha256``, so an annotation names
  the recording it was made on (a dataset's audio is often re-encoded or
  re-sourced later). Audio is never copied into the export.
- ``mirex_lab``: one tab-separated lab file per item, annotator and music tier,
  ``<id>_<user>_<tier>.lab``, in the layout MIREX and most MIR datasets use.
- ``music_eval``: how the model and the annotators agree. For each item it
  compares the model's pre-annotation (the field the page pre-fills from:
  ``pre_annotation.field``, or the training write-back field when write-back
  publishes and no pre_annotation block is enabled) with each annotator's
  answer, and every pair of
  annotators with each other, with the measures in
  :mod:`potato.music.metrics`. It writes ``music_eval.csv`` (one row per item,
  tier, pair and measure), ``music_edits.csv`` (what each annotator changed
  in the model's answer), and ``music_eval_summary.json`` (each measure's
  mean over items, model against people and people against people). People
  against people is the ceiling the model is measured against.
"""

from __future__ import annotations

import csv
import hashlib
import itertools
import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from .base import BaseExporter, ExportContext, ExportResult
from .textgrid_exporter import tiered_payload

logger = logging.getLogger(__name__)


def _music_schemes(context: ExportContext) -> List[dict]:
    from potato.music.formats import music_tiers
    return [s for s in context.schemas
            if s.get("annotation_type") == "tiered_annotation" and music_tiers(s)]


def _safe(text: str) -> str:
    from potato.server_utils.unicode_names import is_name_char
    return "".join(c if c in "-_" or is_name_char(c) else "_" for c in str(text)) or "_"


class _Names:
    """File names that stay distinct: ``_safe`` maps "a/b" and "a_b" to one
    name, and the second file would overwrite the first. A name already taken
    gets a short hash of what it was made from, and a longer one if that is
    taken too. Names that differ only in case are one file on macOS and
    Windows, so they count as taken."""

    def __init__(self):
        self.used: Dict[str, str] = {}
        self.warnings: List[str] = []

    def __call__(self, ext: str, *parts: str) -> str:
        base = "_".join(_safe(p) for p in parts)
        key = "\x00".join(parts)
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
        name, width = base, 8
        while self.used.get(name.lower(), key) != key:
            name = f"{base}-{digest[:width]}"
            width += 4
            if width > len(digest):
                digest = hashlib.sha1((digest + key).encode("utf-8")).hexdigest() + digest
        if name != base:
            self.warnings.append(f"{base}{ext} names two different items or annotators; "
                                 f"this one is written as {name}{ext}")
        self.used[name.lower()] = key
        return name + ext


def _answers(context: ExportContext, instance_id: str, schema_name: str) -> List[Tuple[str, dict]]:
    out = []
    for ann in context.annotations:
        if ann.get("instance_id") != instance_id or schema_name not in (ann.get("labels") or {}):
            continue
        data = tiered_payload(ann["labels"][schema_name])
        if data:
            out.append((str(ann.get("user_id") or ""), data))
    return out


def _audio_sha256(config: dict, scheme: dict, item: dict) -> Optional[str]:
    """The SHA-256 of the item's audio, when it is a file under media/."""
    from potato.media.paths import resolve_media_path
    reference = (item or {}).get(scheme.get("source_field", "audio_url"))
    if not isinstance(reference, str) or not reference or "://" in reference:
        return None
    reference = reference.split("?", 1)[0]
    for prefix in ("/media/", "media/"):
        if reference.startswith(prefix):
            reference = reference[len(prefix):]
    reference = reference.lstrip("/")
    try:
        _root, path = resolve_media_path(config, reference, context="music export")
    except Exception:  # an unusual config: no media directory to resolve against
        return None
    if not path or not os.path.isfile(path):
        return None
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _duration(item: dict, answer: dict) -> Optional[float]:
    for value in ((answer or {}).get("media_duration"), (item or {}).get("duration")):
        try:
            if value is not None and float(value) > 0:
                return float(value)
        except (TypeError, ValueError):
            continue
    return None


class _MusicExporter(BaseExporter):
    def can_export(self, context: ExportContext) -> Tuple[bool, str]:
        if _music_schemes(context):
            return True, ""
        return False, "No tiered_annotation scheme has a tier with a music_role"


class JamsExporter(_MusicExporter):
    format_name = "jams"
    description = "JAMS files (beats, chords, keys, sections) for MIR tools and mir_eval"
    file_extensions = [".jams"]

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.music.formats import dumps, to_jams
        os.makedirs(output_path, exist_ok=True)
        files, stats = [], {"files": 0, "items": 0}
        names = _Names()
        schemes = _music_schemes(context)
        for instance_id, item in context.items.items():
            wrote = False
            for scheme in schemes:
                sha = None
                answers = _answers(context, instance_id, scheme.get("name"))
                if answers:
                    sha = _audio_sha256(context.config, scheme, item)
                for user, answer in answers:
                    ids = {"potato_instance_id": str(instance_id)}
                    if sha:
                        ids["sha256"] = sha
                    doc = to_jams(scheme, answer, duration=_duration(item, answer),
                                  annotator=user, title=str(instance_id), identifiers=ids)
                    parts = [str(instance_id), user] + ([scheme["name"]] if len(schemes) > 1 else [])
                    path = os.path.join(output_path, names(".jams", *parts))
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(dumps(doc))
                    files.append(path)
                    wrote = True
            stats["items"] += int(wrote)
        stats["files"] = len(files)
        return ExportResult(success=True, format_name=self.format_name,
                            files_written=files, warnings=names.warnings, stats=stats)


class MirexLabExporter(_MusicExporter):
    format_name = "mirex_lab"
    description = "MIREX-style lab files, one per item, annotator and music tier"
    file_extensions = [".lab"]

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.music.formats import music_tiers, to_lab
        os.makedirs(output_path, exist_ok=True)
        files = []
        names = _Names()
        for instance_id in context.items:
            for scheme in _music_schemes(context):
                tiers = music_tiers(scheme)
                for user, answer in _answers(context, instance_id, scheme.get("name")):
                    for tier in tiers:
                        path = os.path.join(output_path, names(".lab", str(instance_id), user,
                                                               tier["name"]))
                        with open(path, "w", encoding="utf-8") as f:
                            f.write(to_lab(tier, answer))
                        files.append(path)
        return ExportResult(success=True, format_name=self.format_name,
                            files_written=files, warnings=names.warnings,
                            stats={"files": len(files)})


def _flat(scores: Dict[str, Any]):
    for key, value in scores.items():
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not key.startswith("n_"):
            yield key, float(value)


class MusicEvalExporter(_MusicExporter):
    format_name = "music_eval"
    description = "Model vs annotators and annotator vs annotator scores for music tiers"
    file_extensions = [".csv", ".json"]

    def export(self, context: ExportContext, output_path: str,
               options: Optional[dict] = None) -> ExportResult:
        from potato.music.metrics import compare, edit_counts
        os.makedirs(output_path, exist_ok=True)
        # Where the page reads pre-annotations from: pre_annotation.field, or
        # model_training.writeback.field when write-back publishes them.
        from potato.model_review import prediction_field
        field = prediction_field(context.config)
        rows, edits = [], []
        skipped_empty = 0
        sums: Dict[Tuple[str, str, str, str], List[float]] = {}
        warnings = []
        for instance_id, item in context.items.items():
            for scheme in _music_schemes(context):
                name = scheme.get("name")
                answers = _answers(context, instance_id, name)
                predicted = ((item or {}).get(field) or {}).get(name) \
                    if isinstance((item or {}).get(field), dict) else None
                model = tiered_payload(predicted) if predicted is not None else None
                pairs = []
                if model:
                    pairs += [("model", user, answer, model, "model_vs_human")
                              for user, answer in answers]
                    for user, answer in answers:
                        for tier, counts in edit_counts(scheme, model, answer).items():
                            edits.append(dict(instance_id=instance_id, annotator=user,
                                              tier=tier, **counts))
                for (u1, a1), (u2, a2) in itertools.combinations(answers, 2):
                    pairs.append((u2, u1, a1, a2, "human_vs_human"))
                for est_name, ref_name, reference, estimate, kind in pairs:
                    for tier, scores in compare(scheme, reference, estimate).items():
                        # A person who left a tier empty did not annotate it:
                        # scoring them 0 would pull the mean down for nothing.
                        # An empty model tier is a model that found nothing,
                        # and scores 0.
                        if not scores.get("n_reference") or (
                                kind == "human_vs_human" and not scores.get("n_estimate")):
                            skipped_empty += 1
                            continue
                        for metric, value in _flat(scores):
                            rows.append({"instance_id": instance_id, "scheme": name, "tier": tier,
                                         "role": scores["role"], "comparison": kind,
                                         "reference": ref_name, "estimate": est_name,
                                         "metric": metric, "value": round(value, 6)})
                            sums.setdefault((name, tier, kind, metric), []).append(value)
                        if scores.get("note"):
                            note = f"tier '{tier}': {scores['note']}"
                            if note not in warnings:
                                warnings.append(note)
        files = []
        path = os.path.join(output_path, "music_eval.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["instance_id", "scheme", "tier", "role",
                                                   "comparison", "reference", "estimate",
                                                   "metric", "value"])
            writer.writeheader()
            writer.writerows(rows)
        files.append(path)
        path = os.path.join(output_path, "music_edits.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["instance_id", "annotator", "tier", "kept",
                                                   "moved", "relabelled", "deleted", "added"])
            writer.writeheader()
            writer.writerows(edits)
        files.append(path)
        summary: Dict[str, Any] = {}
        for (scheme, tier, kind, metric), values in sorted(sums.items()):
            summary.setdefault(scheme, {}).setdefault(tier, {}).setdefault(kind, {})[metric] = {
                "mean": round(sum(values) / len(values), 6), "n": len(values)}
        path = os.path.join(output_path, "music_eval_summary.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
        files.append(path)
        if skipped_empty:
            warnings.append(f"{skipped_empty} comparison(s) left out because an annotator left "
                            f"that tier empty")
        if not rows:
            warnings.append("nothing to compare: no item had a model answer and an annotator, "
                            "or two annotators")
        return ExportResult(success=True, format_name=self.format_name, files_written=files,
                            warnings=warnings, stats={"comparisons": len(rows),
                                                      "edited_answers": len(edits)})
