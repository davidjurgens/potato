"""
Read a file of labels a model or tool produced somewhere else.

One reader for every place Potato takes such a file, so the shapes accepted
stay the same everywhere: the labeling engine's ``static`` source and a
machine annotator's ``predictions_file`` read through it. Three shapes:

* JSON Lines rows ``{"id", "schema", "label", "confidence"?}``;
* a JSON object ``{item_id: {scheme: value}}``;
* records naming their item with ``id`` (or ``instance_id``) and holding
  ``{scheme: value}`` under ``field`` (default ``predictions``), as a JSON
  list or one record per line.

A value that is ``{"label": ..., "confidence": ...}`` keeps its confidence;
any other value is the label. A row or record may also carry ``annotator``,
which lets one file hold a whole panel of raters.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional


def is_row(record: Dict[str, Any]) -> bool:
    """``{"id", "schema", "label"}``: one label on one item."""
    # A string schema: a map whose item ids happen to be "schema" and "label"
    # has dicts there, and used as a key one raised TypeError.
    return isinstance(record.get("schema"), str) and "label" in record


def is_record(record: Dict[str, Any], field: Optional[str] = None) -> bool:
    """``{"id": ..., "predictions": {scheme: value}}``, one item's record."""
    key = field or "predictions"
    return (("id" in record or "instance_id" in record)
            and isinstance(record.get(key, record.get("predictions")), dict))


def read_prediction_records(path: str, field: Optional[str] = None
                            ) -> List[Dict[str, Any]]:
    """Every label in the file as ``{"id", "schema", "label", ...}`` rows.

    Rows keep their other keys (``confidence``, ``annotator``). Raises
    ``FileNotFoundError`` for a missing file and ``ValueError`` for one that
    is neither JSON nor JSON Lines.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        whole = json.loads(text)
    except ValueError:
        records = []
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except ValueError as exc:
                raise ValueError(f"{path}, line {number}: {exc}") from exc
    else:
        if isinstance(whole, dict) and (is_row(whole) or is_record(whole, field)):
            # One row or one record: a one-line JSON Lines file parses as a
            # single object, and read as a map it named an item "id" and gave
            # the real item nothing.
            records = [whole]
        elif isinstance(whole, dict):
            records = [{"id": k, "predictions": v} for k, v in whole.items()]
        elif isinstance(whole, list):
            records = whole
        else:
            records = []

    key = field or "predictions"
    out: List[Dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        if is_row(record):
            row = dict(record)
            row["id"] = str(record.get("id"))
            out.append(row)
            continue
        item_id = record.get("id", record.get("instance_id"))
        predictions = record.get(key, record.get("predictions"))
        if item_id is None or not isinstance(predictions, dict):
            continue
        for scheme_name, value in predictions.items():
            row = dict(value) if isinstance(value, dict) and "label" in value \
                else {"label": value}
            row["id"] = str(item_id)
            row["schema"] = scheme_name
            if "annotator" in record and "annotator" not in row:
                row["annotator"] = record["annotator"]
            out.append(row)
    return out
