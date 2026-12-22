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
            key = (str(record.get("instance_id", "")), str(record.get("schema_name", "")))
            run.payloads[key] = record.get("payload")
            conf = _conf(record.get("confidence"))
            if conf is not None:
                run.confidences[key] = conf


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
    raise ValueError(f"unknown run {key!r}: use field:<name> or training:<run id>")
