"""
Label tables for volume_annotation: FreeSurfer colour LUTs and BIDS dseg.tsv.

Automated segmentations number their structures. FreeSurfer's ``aseg``
writes 17 for Left-Hippocampus, ``aparc+aseg`` 1035 for ctx-lh-insula, and a
BIDS derivative ships a ``dseg.tsv`` naming each integer in its ``_dseg``
image. ``label_lut`` points a volume_annotation scheme at one of those tables,
so its labels get the table's names, colours and values, and a label map
loaded as a starting point (``prefill_labelmap_field``) or written by an
export uses the same integers as the tool that made it.

Two formats, told apart by the file:

* **FreeSurfer** (``FreeSurferColorLUT.txt`` and its subsets): whitespace
  separated ``value name R G B A``, ``#`` comments.
* **BIDS** (``*.tsv``): a header row with ``index`` and ``name`` and an
  optional ``color`` (``#rrggbb``).

The scheme's own ``labels`` come first and win: an entry there with a
table's name takes the table's value unless it gives its own. The table's
other rows follow, restricted to ``label_lut_values`` when that is set.
Value 0 is background and is never a label.
"""

from __future__ import annotations

import csv
import os
from typing import Any, Dict, List, Optional, Sequence

#: The largest label value a label map stores (uint16).
MAX_LABEL_VALUE = 65535


class LabelTableError(ValueError):
    pass


def _hex(r, g, b) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(v))) for v in (r, g, b))


def read_label_lut(path: str) -> List[Dict[str, Any]]:
    """``[{value, name, color}]`` in file order, background left out."""
    if str(path).lower().endswith(".tsv"):
        return _read_bids(path)
    return _read_freesurfer(path)


def _read_freesurfer(path: str) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with open(path, encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, start=1):
            text = line.split("#", 1)[0].strip()
            if not text:
                continue
            parts = text.split()
            if len(parts) < 2:
                raise LabelTableError(f"{os.path.basename(path)} line {number}: expected "
                                      "'value name R G B A'")
            try:
                value = int(parts[0])
                rgb = [int(v) for v in parts[2:5]] if len(parts) >= 5 else None
            except ValueError:
                raise LabelTableError(f"{os.path.basename(path)} line {number}: the value and "
                                      "colour must be whole numbers") from None
            rows.append({"value": value, "name": parts[1],
                         "color": _hex(*rgb) if rgb else None})
    return _checked(rows, path)


def _read_bids(path: str) -> List[Dict[str, Any]]:
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not reader.fieldnames or not {"index", "name"} <= set(reader.fieldnames):
            raise LabelTableError(f"{os.path.basename(path)}: a BIDS dseg.tsv needs the "
                                  "columns index and name (color is optional)")
        rows = []
        for number, row in enumerate(reader, start=2):
            try:
                value = int(str(row.get("index") or "").strip())
            except ValueError:
                raise LabelTableError(f"{os.path.basename(path)} line {number}: index must be "
                                      "a whole number") from None
            color = str(row.get("color") or "").strip() or None
            if color and not (len(color) == 7 and color.startswith("#")):
                raise LabelTableError(f"{os.path.basename(path)} line {number}: color must "
                                      "be #rrggbb")
            rows.append({"value": value, "name": str(row.get("name") or "").strip(),
                         "color": color})
    return _checked(rows, path)


def _checked(rows: List[Dict[str, Any]], path: str) -> List[Dict[str, Any]]:
    name = os.path.basename(path)
    out, values, names = [], set(), set()
    for row in rows:
        if row["value"] == 0:
            continue                    # background
        if not 0 < row["value"] <= MAX_LABEL_VALUE:
            raise LabelTableError(f"{name}: value {row['value']} is outside 1..{MAX_LABEL_VALUE}")
        if not row["name"]:
            raise LabelTableError(f"{name}: value {row['value']} has no name")
        if row["value"] in values:
            raise LabelTableError(f"{name}: value {row['value']} appears twice")
        if row["name"] in names:
            raise LabelTableError(f"{name}: the name {row['name']} appears twice")
        values.add(row["value"])
        names.add(row["name"])
        out.append(row)
    if not out:
        raise LabelTableError(f"{name} holds no labels")
    return out


def merge_labels(own: Optional[Sequence[Any]], table: List[Dict[str, Any]],
                 only: Optional[Sequence[int]] = None) -> List[Dict[str, Any]]:
    """The scheme's labels, then the table's (restricted to ``only``)."""
    by_name = {row["name"]: row for row in table}
    out: List[Dict[str, Any]] = []
    for item in own or []:
        item = {"name": item} if isinstance(item, str) else dict(item or {})
        row = by_name.get(str(item.get("name")))
        if row is not None:
            item.setdefault("value", row["value"])
            if row["color"]:
                item.setdefault("color", row["color"])
        out.append(item)
    taken = {str(item.get("name")) for item in out}
    wanted = None if only is None else {int(v) for v in only}
    if wanted is not None:
        missing = sorted(wanted - {row["value"] for row in table})
        if missing:
            raise LabelTableError(f"label_lut_values {missing} are not in the table")
    for row in table:
        if row["name"] in taken or (wanted is not None and row["value"] not in wanted):
            continue
        entry = {"name": row["name"], "value": row["value"]}
        if row["color"]:
            entry["color"] = row["color"]
        out.append(entry)
    return out


def apply_label_luts(config_data: Dict[str, Any], config_file_dir: str) -> None:
    """Expand ``label_lut`` on every volume_annotation scheme into its labels."""
    from potato.server_utils.config_module import ConfigValidationError, validate_path_security
    task_dir = config_data.get("task_dir") or config_file_dir
    for idx, scheme in enumerate(config_data.get("annotation_schemes") or []):
        if not (isinstance(scheme, dict) and scheme.get("annotation_type") == "volume_annotation"
                and scheme.get("label_lut")):
            continue
        where = f"annotation_schemes[{idx}]"
        rel = scheme["label_lut"]
        if not isinstance(rel, str):
            raise ConfigValidationError(f"{where}.label_lut must be a path")
        candidates = [rel] if os.path.isabs(rel) else [os.path.join(b, rel)
                                                       for b in (task_dir, config_file_dir)]
        from potato.data_sources.credentials import outside_sealed_root
        path = next((p for p in candidates
                     if not outside_sealed_root(p) and os.path.isfile(p)), None)
        if path is None:
            raise ConfigValidationError(f"{where}.label_lut: file not found: {rel}")
        validate_path_security(os.path.abspath(path), task_dir)
        only = scheme.get("label_lut_values")
        if only is not None and not (isinstance(only, list) and only and all(
                isinstance(v, int) and not isinstance(v, bool) for v in only)):
            raise ConfigValidationError(f"{where}.label_lut_values must be a list of whole "
                                        "numbers from the table")
        try:
            scheme["labels"] = merge_labels(scheme.get("labels"), read_label_lut(path), only)
        except LabelTableError as e:
            raise ConfigValidationError(f"{where}.label_lut: {e}") from None
        # A second normalisation (validate, then serve) merges the table into
        # the already-merged list, where every row is taken by name: no change.
