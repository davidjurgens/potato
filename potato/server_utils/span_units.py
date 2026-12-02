"""Span units: selections that snap to pre-defined pieces of the text.

A span scheme with ``span_units`` makes a selection grow to cover every unit
it touches, and a click inside a unit select that whole unit, so annotators
pick tokens or clauses instead of dragging character ranges::

    span_units: words              # letters and digits, or a single symbol
    span_units:
      field: clauses               # the item's own units

The item field is a list of ``[start, end]`` pairs or ``{"start", "end"}``
objects (character offsets into the text the scheme marks, end exclusive, in
the same basis as span offsets), or a list of strings, which are found in the
text in order. The page resolves them against the text it shows
(static/span-core.js); this module checks the config and hands the item's
units to the page as ``data-span-units`` on the scheme's form.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = ["MODES", "config_problem", "item_units", "mark_span_units", "resolved_units",
           "save_problem"]

#: Unit modes the page can compute on its own.
MODES = ("words",)


def config_problem(value: Any) -> Optional[str]:
    """Why a ``span_units`` value is not usable, or None."""
    if value is None:
        return None
    if isinstance(value, str):
        return None if value in MODES else (
            f"must be one of {', '.join(MODES)} or {{field: <item field>}}, got {value!r}")
    if isinstance(value, dict):
        unknown = set(value) - {"field"}
        if unknown:
            return f"has unknown keys {sorted(unknown)}; the only key is 'field'"
        if not isinstance(value.get("field"), str) or not value["field"]:
            return "needs 'field', the item field that holds the units"
        return None
    return "must be a mode name or {field: <item field>}"


def _normalize(raw: Any) -> Optional[List[Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, list) or not raw:
        return None
    out: List[Any] = []
    for unit in raw:
        if isinstance(unit, str):
            if unit.strip():
                out.append(unit)
            continue
        if isinstance(unit, dict):
            unit = [unit.get("start"), unit.get("end")]
        if (isinstance(unit, (list, tuple)) and len(unit) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) for v in unit)
                and 0 <= unit[0] < unit[1]):
            out.append([unit[0], unit[1]])
            continue
        return None
    kinds = {type(u) for u in out}
    return out if out and len(kinds) == 1 else None


def item_units(scheme: Dict[str, Any], item_data: Dict[str, Any]) -> Any:
    """What the page needs to build this item's units: a mode name, a list of
    offset pairs or strings, or None when the scheme has none or the item's
    field is missing or malformed (logged; the scheme then works without
    snapping)."""
    spec = scheme.get("span_units")
    if isinstance(spec, str):
        return spec if spec in MODES else None
    if not isinstance(spec, dict):
        return None
    field = spec.get("field")
    units = _normalize((item_data or {}).get(field))
    if units is None:
        logger.warning("Span scheme %r: the item has no usable units in field %r; "
                       "selections on it are not snapped", scheme.get("name"), field)
    return units


def _item_text(scheme: Dict[str, Any], item_data: Dict[str, Any],
               config: Dict[str, Any], target_field: Optional[str] = None) -> Optional[str]:
    field = target_field or scheme.get("target_field") or \
        ((config or {}).get("item_properties") or {}).get("text_key", "text")
    text = (item_data or {}).get(field)
    return text if isinstance(text, str) else None


def resolved_units(scheme: Dict[str, Any], item_data: Dict[str, Any],
                   config: Dict[str, Any], target_field: Optional[str] = None,
                   warn: bool = False) -> Optional[List[List[int]]]:
    """The item's units as ``[start, end]`` code points into its raw text, or
    None when they cannot be placed on the server (``words`` mode, which the
    page computes on the text it shows, or units that do not fit; logged
    with ``warn``)."""
    units = item_units(scheme, item_data)
    if not isinstance(units, list):
        return None
    text = _item_text(scheme, item_data, config, target_field)
    if text is None:
        return None
    out: List[List[int]] = []
    cursor = 0
    for unit in units:
        if isinstance(unit, str):
            at = text.find(unit.strip(), cursor)
            if at < 0:
                if warn:
                    logger.warning("Span scheme %r: unit %r is not in the item's text after "
                                   "offset %d; this item's selections are not snapped",
                                   scheme.get("name"), unit[:40], cursor)
                return None
            out.append([at, at + len(unit.strip())])
            cursor = at + len(unit.strip())
        else:
            if unit[1] > len(text):
                if warn:
                    logger.warning("Span scheme %r: unit %s ends past the item's text (%d "
                                   "characters); this item's selections are not snapped",
                                   scheme.get("name"), unit, len(text))
                return None
            out.append(list(unit))
    return out


def save_problem(config: Dict[str, Any], item_data: Dict[str, Any],
                 span_entries: Any) -> Optional[str]:
    """Why a save's spans cannot be stored, or None.

    Every span needs offsets with ``0 <= start <= end``. On a scheme with
    ``span_units`` whose units can be placed on the item's text, a span must
    also start where a unit starts and end where a unit ends (the page
    snaps; this stops other writers storing a part of a unit).
    """
    schemes = {s.get("name"): s for s in (config or {}).get("annotation_schemes") or []
               if isinstance(s, dict)}
    for entry in span_entries if isinstance(span_entries, list) else []:
        if not isinstance(entry, dict) or "schema" not in entry or entry.get("value") is None:
            continue
        try:
            start, end = int(entry.get("start")), int(entry.get("end"))
        except (TypeError, ValueError):
            continue        # skipped by the writer as naming no span
        if start < 0 or end < start:
            return f"span offsets must satisfy 0 <= start <= end, got {start}..{end}"
        scheme = schemes.get(entry.get("schema"))
        if not scheme or scheme.get("span_units") is None:
            continue
        # Only units given as offsets are checked here: they are in the span
        # offset basis by definition. String units are placed by the page on
        # the text it shows, which can differ from the raw field (whitespace,
        # markup), and refusing on a mismatch would block the whole save.
        raw = item_units(scheme, item_data)
        if not (isinstance(raw, list) and raw and isinstance(raw[0], list)):
            continue
        units = resolved_units(scheme, item_data, config, entry.get("target_field"))
        if not units:
            continue
        if start not in {u[0] for u in units} or end not in {u[1] for u in units}:
            return (f"'{entry.get('schema')}' snaps to units: a span must start and end "
                    f"at unit boundaries, not {start}..{end}")
    return None


def mark_span_units(soup, config: Dict[str, Any], item_data: Dict[str, Any]) -> None:
    """Put each span scheme's units for this item on its form."""
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") != "span":
            continue
        if scheme.get("span_units") is None:
            continue
        units = item_units(scheme, item_data)
        if isinstance(units, list):
            resolved_units(scheme, item_data, config, warn=True)   # log units that do not fit
        form = soup.find("form", attrs={"data-schema-name": scheme.get("name")})
        if form is None:
            continue
        if units is None:
            if form.has_attr("data-span-units"):
                del form["data-span-units"]
            continue
        form["data-span-units"] = json.dumps(units, ensure_ascii=False)
