"""Model runs: where a model's predictions are, and which items they cover."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)


@dataclass
class Run:
    key: str
    origin: str
    model: str = ""
    version: str = ""
    created_at: Optional[float] = None
    #: ``{(instance_id, scheme): payload}``
    payloads: Dict[Tuple[str, str], Any] = field(default_factory=dict)
    #: ``{(instance_id, scheme): confidence}`` given beside the payload
    #: rather than inside it: the item-level ``confidence`` of a predictions
    #: field, or a training record's ``confidence``.
    confidences: Dict[Tuple[str, str], float] = field(default_factory=dict)
    #: Items the run trained on: never scored.
    excluded: Set[str] = field(default_factory=set)
    notes: List[str] = field(default_factory=list)

    def card(self) -> Dict[str, Any]:
        schemes = sorted({s for _, s in self.payloads})
        return {"key": self.key, "origin": self.origin, "model": self.model,
                "version": self.version, "created_at": self.created_at,
                "schemes": schemes, "n_predictions": len(self.payloads),
                "n_excluded_items": len(self.excluded), "notes": list(self.notes)}


def _item_data(ism, instance_id: str) -> Dict[str, Any]:
    try:
        item = ism.get_item(instance_id)
    except Exception:
        return {}
    data = item.get_data() if hasattr(item, "get_data") else item
    return data if isinstance(data, dict) else {}


def _field(config: Dict[str, Any]) -> str:
    from potato.model_review import prediction_field
    return prediction_field(config)


def _field_run(config, ism, item_ids: Iterable[str]) -> Optional[Run]:
    name = _field(config)
    run = Run(key=f"field:{name}", origin="item field")
    sources: Dict[str, Set[str]] = {}
    digest = hashlib.sha256()
    for iid in item_ids:
        data = _item_data(ism, iid)
        preds = data.get(name)
        if not isinstance(preds, dict):
            continue
        # quality_control.prediction_confidence: a number under "confidence"
        # beside the schemes applies to every scheme of the item.
        from potato.labeling_engine.families import _conf
        item_conf = _conf(preds.get("confidence"))
        for scheme, payload in preds.items():
            if scheme == "confidence":
                continue
            run.payloads[(str(iid), str(scheme))] = payload
            if item_conf is not None:
                run.confidences[(str(iid), str(scheme))] = item_conf
            digest.update(json.dumps([iid, scheme, payload], sort_keys=True, default=str).encode())
        for scheme, source in (data.get("prediction_sources") or {}).items():
            if isinstance(source, dict) and source.get("model"):
                sources.setdefault(str(scheme), set()).add(str(source["model"]))
    if not run.payloads:
        return None
    run.version = digest.hexdigest()[:12]
    models = sorted({m for ms in sources.values() for m in ms})
    if models:
        run.model = ", ".join(models[:3]) + (" ..." if len(models) > 3 else "")
    return run


def _training_runs(config) -> List[Any]:
    try:
        from potato.training.store import list_runs as stored
        return [r for r in stored(config, limit=200)
                if r.status == "success" or _predictions_path(r)]
    except Exception:
        return []


def _predictions_path(run) -> Optional[str]:
    base = getattr(run, "artifact_dir", "") or ""
    for candidate in (os.path.join(base, "predictions.jsonl"),
                      os.path.join(os.path.dirname(base), "predictions.jsonl")):
        if base and os.path.isfile(candidate):
            return candidate
    return None


def _training_run(config, run_id: str) -> Optional[Run]:
    from potato.training.store import load_run as get_run, run_item_splits
    try:
        stored = get_run(config, run_id)
    except Exception:
        stored = None
    if stored is None:
        return None
    run = Run(key=f"training:{run_id}", origin="training run", model=stored.trainer,
              version=str(getattr(stored, "model_version", "") or run_id),
              created_at=stored.created_at)
    path = _predictions_path(stored)
    if path:
        _read_predictions_file(path, run)
    else:
        try:
            from potato.training.store import load_predictions
            for row in load_predictions(config, run_id=run_id):
                run.payloads[(str(row.get("instance_id")), str(row.get("schema_name")))] = \
                    row.get("payload")
        except Exception:
            pass
        run.notes.append("this run's predictions.jsonl is gone; only the predictions still "
                         "stored for it are scored, which may be some of them")
    splits = run_item_splits(config, run_id)
    run.excluded = {iid for iid, split in splits.items() if split == "train"}
    return run


def _read_predictions_file(path: str, run: Run) -> None:
    """predictions.jsonl into the run: each record's payload, and its
    ``confidence`` (a trainer such as ultralytics-detect puts the score
    there and not in the payload)."""
    from potato.labeling_engine.families import _conf
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if record.get("frame_of"):
                # One frame of a sequence the run also predicted whole
                # (training/spatial.stitch_sequences); the sequence is the item.
                continue
            key = (str(record.get("instance_id", "")), str(record.get("schema_name", "")))
            run.payloads[key] = record.get("payload")
            conf = _conf(record.get("confidence"))
            if conf is not None:
                run.confidences[key] = conf


def _engine_store(config: Dict[str, Any]):
    """The labelling engine's store, or None when the study has never used
    the engine (no database is created just to look)."""
    from potato.labeling_engine.store import EngineStore
    from potato.labeling_engine.store.migrations import DATABASE
    task_dir = config.get("task_dir", ".")
    if not os.path.isfile(os.path.join(task_dir, f"{DATABASE}.sqlite")):
        return None
    return EngineStore(task_dir)


def _engine_versions(config: Dict[str, Any],
                     version_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """One row per engine source version with predictions (or the one named),
    newest first."""
    store = _engine_store(config)
    if store is None:
        return []
    where, args = ("WHERE p.source_version_id = ?", [version_id]) if version_id else ("", [])
    try:
        rows = store.conn.execute(
            "SELECT p.source_version_id AS vid, sv.source_id, sv.kind, sv.model,"
            " sv.revision, MAX(p.created_at) AS last, COUNT(*) AS n,"
            " GROUP_CONCAT(DISTINCT p.schema_name) AS schemes"
            " FROM prediction p LEFT JOIN source_version sv"
            "  ON sv.version_id = p.source_version_id "
            + where + " GROUP BY p.source_version_id ORDER BY last DESC", args).fetchall()
    except Exception:
        logger.debug("Could not list engine source versions", exc_info=True)
        return []
    out = []
    for r in rows:
        row = dict(r)
        # A prediction whose version was never registered still names one.
        row["source_id"] = row["source_id"] or f"(unregistered version {row['vid'][:12]})"
        out.append(row)
    return out


def _engine_run(config: Dict[str, Any], version_id: str) -> Optional[Run]:
    """A labelling-engine source version's latest prediction per item and
    scheme. An abstention (the engine sending the item to people) or an error
    is not a prediction: it is not scored, and coverage counts it. Latest
    means latest: an error after an earlier answer leaves the item
    unscored, as the engine itself would treat it."""
    rows = _engine_versions(config, version_id)
    if not rows:
        return None
    row = rows[0]
    store = _engine_store(config)
    run = Run(key=f"engine:{version_id}", origin=f"labelling engine source {row['source_id']}",
              model=row["model"] or row["kind"] or "", version=row["revision"] or version_id,
              created_at=row["last"])
    skipped = {"abstain": 0, "error": 0}
    for scheme in sorted(set((row["schemes"] or "").split(","))):
        if not scheme:
            continue
        for iid, pred in store.current_predictions(scheme, version_id).items():
            if pred.status != "ok":
                skipped["abstain" if pred.status == "abstain" else "error"] += 1
                continue
            key = (str(iid), scheme)
            run.payloads[key] = pred.value
            conf = pred.calibrated_conf if pred.calibrated_conf is not None else pred.raw_conf
            from potato.labeling_engine.families import _conf
            if _conf(conf) is not None:
                run.confidences[key] = _conf(conf)
    if any(skipped.values()):
        run.notes.append(f"{skipped['abstain']} abstained and {skipped['error']} failed "
                         "(latest prediction per item and scheme) are not scored; "
                         "coverage counts them")
    return run


def _gene_model_schemes(config) -> List[Dict[str, Any]]:
    return [s for s in config.get("annotation_schemes") or []
            if isinstance(s, dict) and s.get("annotation_type") == "gene_model" and s.get("name")]


def _gene_model_sources(config, ism) -> List[Tuple[str, str, bool]]:
    """``(scheme, source, genome_wide)`` for every gene-model predictor: the
    scheme's ``candidate_files`` (genome-wide) and the sources items name."""
    from potato.genomics.editor import item_sources
    out: List[Tuple[str, str, bool]] = []
    for scheme in _gene_model_schemes(config):
        wide = set(map(str, (scheme.get("candidate_files") or {}).keys()))
        names = {name: True for name in sorted(wide)}
        field_only = {"candidates_field": scheme.get("candidates_field")}
        for iid in ism.get_instance_ids():
            for name, _value in item_sources(field_only, _item_data(ism, iid)):
                names.setdefault(name, False)
        out += [(scheme["name"], name, genome_wide) for name, genome_wide in names.items()]
    return out


def _gene_model_run(config, ism, scheme_name: str, source: str) -> Optional[Run]:
    """One predictor's models as a run: per item, the genes it put in the
    locus. A genome-wide predictor with no gene in a locus predicts "no gene
    here"; an item-field source predicts only for the items that name it."""
    from potato.genomics.editor import candidates, file_sequences, item_locus
    scheme = next((s for s in _gene_model_schemes(config) if s["name"] == scheme_name), None)
    if scheme is None:
        return None
    genome_wide = source in set(map(str, (scheme.get("candidate_files") or {}).keys()))
    covered = file_sequences(config, scheme, source) if genome_wide else None
    skipped_sequences: Set[str] = set()
    no_locus = 0
    only = dict(scheme, candidate_files={k: v for k, v in (scheme.get("candidate_files") or {}).items()
                                         if str(k) == source})
    run = Run(key=f"gene_model:{scheme_name}:{source}", origin=f"gene predictor {source}",
              model=source)
    digest = hashlib.sha256()
    warnings: List[str] = []
    for iid in ism.get_instance_ids():
        data = _item_data(ism, iid)
        found = candidates(config, only, data, warnings)
        mine = [c for c in found["candidates"] if c["source"] == source]
        if not mine and not genome_wide:
            continue
        locus = item_locus(scheme, data)
        if genome_wide and (not locus or locus[1] is None):
            # A genome-wide file has no locus to cut to: every gene in it would
            # be this item's prediction.
            no_locus += 1
            continue
        if not mine and covered is not None and locus[0] not in covered:
            skipped_sequences.add(locus[0])
            continue
        transcripts = [t for c in mine for t in c["transcripts"]]
        payload = {"decision": "edited" if transcripts else "no_gene", "transcripts": transcripts}
        run.payloads[(str(iid), scheme_name)] = payload
        digest.update(json.dumps([iid, payload], sort_keys=True).encode())
    if warnings:
        run.notes.append(f"{len(warnings)} candidate source(s) could not be read: {warnings[0]}")
    if no_locus:
        run.notes.append(f"{no_locus} item(s) have no locus range to cut {source}'s genes to "
                         "and are not scored")
    if skipped_sequences:
        shown = ", ".join(sorted(skipped_sequences)[:5])
        run.notes.append(f"not scored on loci on sequences {source} has no gene on at all "
                         f"({shown}): a predictor that never looked there did not predict "
                         "no gene")
    if not run.payloads:
        return None
    run.version = digest.hexdigest()[:12]
    return run


def list_runs(config: Dict[str, Any], ism) -> List[Dict[str, Any]]:
    """The model runs this study has, newest training runs first."""
    out = []
    field_run = _field_run(config, ism, ism.get_instance_ids())
    if field_run:
        out.append(field_run.card())
    for stored in _training_runs(config):
        out.append({"key": f"training:{stored.run_id}", "origin": "training run",
                    "model": stored.trainer, "created_at": stored.created_at,
                    "schemes": list(stored.schema_names), "status": stored.status})
    for scheme_name, source, genome_wide in _gene_model_sources(config, ism):
        out.append({"key": f"gene_model:{scheme_name}:{source}",
                    "origin": f"gene predictor {source}", "model": source,
                    "schemes": [scheme_name],
                    "notes": ["genome-wide: a locus with none of its genes counts as "
                              "predicting no gene"] if genome_wide else []})
    for row in _engine_versions(config):
        out.append({"key": f"engine:{row['vid']}",
                    "origin": f"labelling engine source {row['source_id']}",
                    "model": row["model"] or row["kind"] or "", "created_at": row["last"],
                    "schemes": sorted(set((row["schemes"] or "").split(",")) - {""}),
                    "n_predictions": row["n"]})
    return out


def load_run(config: Dict[str, Any], ism, key: str) -> Run:
    """The run named by *key*; ValueError when there is none."""
    kind, _, name = str(key or "").partition(":")
    if kind == "field":
        run = _field_run(config, ism, ism.get_instance_ids())
        configured = _field(config)
        if name and name != configured:
            raise ValueError(f"field:{name} is not where this study's predictions are read from; "
                             f"use field:{configured} (pre_annotation.field, or the training "
                             f"write-back field)")
        if run is None:
            raise ValueError(f"no item has predictions in the {configured!r} field")
        return run
    if kind == "training" and name:
        run = _training_run(config, name)
        if run is None:
            raise ValueError(f"no training run {name!r}")
        return run
    if kind == "engine" and name:
        run = _engine_run(config, name)
        if run is None:
            raise ValueError(f"the labelling engine has no predictions from source version "
                             f"{name!r}")
        return run
    if kind == "gene_model" and name:
        scheme_name, _, source = name.partition(":")
        run = _gene_model_run(config, ism, scheme_name, source) if source else None
        if run is None:
            raise ValueError(f"no gene predictor {source!r} on scheme {scheme_name!r}")
        return run
    raise ValueError(f"unknown run {key!r}: use field:<name>, training:<run id>, "
                     "engine:<source version> or gene_model:<scheme>:<source>")
