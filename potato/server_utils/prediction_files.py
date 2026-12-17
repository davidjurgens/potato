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
which lets one file hold a whole panel of raters, and ``rationale`` (or
``reasoning``), the rater's explanation.

Spreadsheets (``.csv``, ``.tsv``, ``.xlsx``) come in two layouts:

* long: an ``id`` column plus ``schema`` and ``label``, and optionally
  ``annotator``, ``confidence`` and ``rationale``, one label per row;
* wide: an ``id`` column plus one column per coder. A header ``gpt_a`` holds
  that coder's label on the study's only scheme (``scheme`` names it when
  there are several); ``gpt_a:stance`` names the scheme; ``gpt_a:rationale``
  or ``gpt_a:stance:rationale`` holds the coder's explanation. Columns that
  are not coders (the item text, notes) are left for the caller to drop,
  since only it knows the study's item fields.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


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


def read_prediction_records(path: str, field: Optional[str] = None,
                            scheme: Optional[str] = None
                            ) -> List[Dict[str, Any]]:
    """Every label in the file as ``{"id", "schema", "label", ...}`` rows.

    Rows keep their other keys (``confidence``, ``annotator``). ``scheme``
    is the scheme a wide spreadsheet's bare ``coder`` headers label. Raises
    ``FileNotFoundError`` for a missing file and ``ValueError`` for one that
    is neither JSON nor JSON Lines.
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    if os.path.splitext(path)[1].lower() in TABLE_EXTENSIONS:
        return read_table_records(path, scheme)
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


#: Spreadsheet extensions read as tables.
TABLE_EXTENSIONS = (".csv", ".tsv", ".xlsx")

#: Column names that hold an item id, in the order they are looked for.
ID_COLUMNS = ("id", "instance_id", "item_id")

def _cell(value: Any) -> Any:
    """A spreadsheet cell as a label: 3.0 is 3, blank is None."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _table_rows(path: str) -> List[Dict[str, Any]]:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".xlsx":
        try:
            from openpyxl import load_workbook
        except ImportError as e:  # pragma: no cover - a core requirement
            raise ValueError(f"{path}: reading .xlsx needs openpyxl") from e
        sheet = load_workbook(path, read_only=True, data_only=True).worksheets[0]
        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            return []
        # A formula is read as the value Excel last calculated. A sheet
        # written by a script and never opened in Excel has none, and the
        # cell reads as blank: say so rather than drop the answer silently.
        formulas = load_workbook(path, read_only=True).worksheets[0]
        uncached = sum(
            1 for written, cached in zip(formulas.iter_rows(values_only=True), rows)
            for f, v in zip(written, cached)
            if isinstance(f, str) and f.startswith("=") and v is None)
        if uncached:
            logger.warning(
                "%s: %d formula cell(s) have no calculated value and read as "
                "blank. Open and save the file in Excel, or write values "
                "rather than formulas.", path, uncached)
        header = [str(h).strip() if h is not None else "" for h in rows[0]]
        return [dict(zip(header, r)) for r in rows[1:]
                if any(c not in (None, "") for c in r)]
    import csv
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter="\t" if ext == ".tsv" else ",")
        return [{(k or "").strip(): v for k, v in row.items()} for row in reader]


def read_table_records(path: str, scheme: Optional[str] = None
                       ) -> List[Dict[str, Any]]:
    """A spreadsheet's labels as ``{"id", "schema", "label", ...}`` rows."""
    table = _table_rows(path)
    if not table:
        return []
    columns = list(table[0])
    id_column = next((c for c in ID_COLUMNS if c in columns), None)
    if id_column is None:
        raise ValueError(f"{path}: no item id column; name one "
                         f"{' or '.join(ID_COLUMNS)}")
    # A row with answers but no id (a merged id cell leaves the rows under it
    # blank) cannot be placed on an item.
    orphaned = sum(1 for row in table if _cell(row.get(id_column)) is None
                   and any(_cell(v) is not None for k, v in row.items()
                           if k != id_column))
    if orphaned:
        logger.warning("%s: %d row(s) have answers but no %s and were skipped "
                       "(a merged %s cell leaves the rows under it blank)",
                       path, orphaned, id_column, id_column)
    out: List[Dict[str, Any]] = []
    if "label" in columns and ("schema" in columns or scheme):
        for row in table:
            label = _cell(row.get("label"))
            item = _cell(row.get(id_column))
            if label is None or item is None:
                continue
            record = {"id": str(item),
                      "schema": str(_cell(row.get("schema")) or scheme),
                      "label": label}
            for key in ("annotator", "confidence", "rationale", "reasoning"):
                if _cell(row.get(key)) is not None:
                    record[key] = _cell(row.get(key))
            out.append(record)
        return out

    rationales: Dict[tuple, str] = {}
    for column in columns:
        if column == id_column or not column:
            continue
        parts = [p.strip() for p in column.split(":")]
        if parts[-1] in ("rationale", "reasoning"):
            parts = parts[:-1]
            target = rationales
        else:
            target = None
        coder = parts[0]
        schema = parts[1] if len(parts) > 1 else scheme
        for row in table:
            item, value = _cell(row.get(id_column)), _cell(row.get(column))
            if item is None or value is None:
                continue
            if target is not None:
                target[(str(item), coder, schema)] = str(value)
                continue
            record = {"id": str(item), "schema": schema, "label": value,
                      "annotator": coder}
            if schema is None:
                record["unscoped_column"] = column
            out.append(record)
    for record in out:
        text = rationales.get((record["id"], record["annotator"], record["schema"]))
        if text is not None:
            record["rationale"] = text
    return out
