"""
Coded segments: every passage coded with a given code, across items.

This is the retrieval primitive of qualitative analysis (NVivo's "coded
references", ATLAS.ti's quotation manager, MAXQDA's Retrieved Segments).
Potato could only produce it as the ``quotation_report`` CSV export; this
module answers the same question live, for the coded-segments page and its
API.

Two kinds of segment are returned:

``span``
    A text span on a span scheme, with its covered text and a little context
    on each side, sliced from the field the span was drawn on.
``item``
    A whole-item code from a selection scheme (radio / multiselect / select)
    that is backed by the codebook. It covers the whole item, so it has no
    offsets.

Filters: code (``schema::name`` or bare name), scheme, coder(s), case, and a
case-or-item attribute. Results are read from live user state, so they
include work saved a second ago.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: Characters of context shown on each side of a span.
DEFAULT_CONTEXT_CHARS = 80

SELECTION_TYPES = {"radio", "multiselect", "select"}


def _schemes(config: dict) -> Dict[str, dict]:
    return {s.get("name"): s for s in (config.get("annotation_schemes") or [])
            if isinstance(s, dict) and s.get("name")}


def segment_schemes(config: dict) -> Tuple[set, set]:
    """``(span scheme names, whole-item scheme names)`` that carry codes.

    Every span scheme counts. A selection scheme counts only when it is
    codebook-backed: a project's ordinary radio question ("Is this
    spam?") is not a code, and listing its answers as coded segments would
    bury the real ones."""
    span, item = set(), set()
    for name, scheme in _schemes(config).items():
        atype = scheme.get("annotation_type")
        if atype == "span":
            span.add(name)
        elif atype in SELECTION_TYPES and scheme.get("codebook"):
            item.add(name)
    return span, item


def _split_code(code: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """``"schema::name"`` -> (schema, name); a bare name -> (None, name)."""
    if not code:
        return None, None
    if "::" in code:
        schema, name = code.split("::", 1)
        return schema or None, name
    return None, code


class _ItemText:
    """Item data and field text, looked up once per item."""

    def __init__(self, config: dict):
        from potato.export.base import ExportContext
        self._config = config
        self._items: Dict[str, dict] = {}
        self._ctx = ExportContext(config=config, annotations=[],
                                  items=self._items, schemas=[],
                                  output_dir="")
        self._text_key = (config.get("item_properties", {}) or {}).get(
            "text_key", "text")

    def item(self, instance_id: str) -> dict:
        if instance_id not in self._items:
            data: dict = {}
            try:
                from potato.item_state_management import get_item_state_manager
                ism = get_item_state_manager()
                if ism.has_item(instance_id):
                    data = ism.get_item(instance_id).get_data() or {}
            except Exception:  # noqa: BLE001 - an item we can't read has no text
                data = {}
            self._items[instance_id] = data if isinstance(data, dict) else {}
        return self._items[instance_id]

    def anchor(self, instance_id: str, field: Optional[str]) -> Optional[str]:
        """The string a span's offsets index: the span's own field, falling
        back to the text field, as the exporters resolve it."""
        item = self.item(instance_id)
        text = self._ctx._span_anchor_text(item, field or self._text_key)
        if text is None and field:
            text = self._ctx._span_anchor_text(item, self._text_key)
        return text if isinstance(text, str) else None

    def label(self, instance_id: str, limit: int = 120) -> str:
        """A short preview of the item, for whole-item segments."""
        text = self.anchor(instance_id, None) or ""
        text = " ".join(text.split())
        return text if len(text) <= limit else text[:limit - 1] + "…"


class _Cases:
    """Case and case attributes per item, looked up once per item."""

    def __init__(self, config: dict):
        self._task_dir = config.get("task_dir", ".")
        self._project = config.get("annotation_task_name") or "default"
        self._by_item: Dict[str, Optional[dict]] = {}
        self._attrs: Dict[str, dict] = {}

    def case(self, instance_id: str) -> Optional[dict]:
        if instance_id not in self._by_item:
            try:
                from potato.cases import service
                self._by_item[instance_id] = service.case_for_instance(
                    self._task_dir, self._project, instance_id)
            except Exception:  # noqa: BLE001 - no cases DB: no case
                self._by_item[instance_id] = None
        return self._by_item[instance_id]

    def attributes(self, case_id: str) -> dict:
        if case_id not in self._attrs:
            try:
                from potato.cases import service
                self._attrs[case_id] = service.attributes(
                    self._task_dir, case_id) or {}
            except Exception:  # noqa: BLE001
                self._attrs[case_id] = {}
        return self._attrs[case_id]

    def attribute(self, instance_id: str, item: dict, key: str,
                  item_fields: bool = True) -> Optional[str]:
        """An item's own metadata first, then its case's attribute -- the
        order the crosstab uses. ``item_fields=False`` reads the case only."""
        value = item.get(key) if item_fields and isinstance(item, dict) else None
        if value is None or value == "":
            case = self.case(instance_id)
            if case:
                value = self.attributes(case["id"]).get(key)
        if value is None or value == "":
            return None
        return str(value)


def _span_rows(username: str, instance_id: str, spans: dict,
               span_schemes: set) -> Iterable[dict]:
    for span in (spans or {}):
        schema = getattr(span, "schema", None)
        if schema not in span_schemes:
            continue
        name = getattr(span, "name", None)
        try:
            start, end = int(span.start), int(span.end)
        except (TypeError, ValueError, AttributeError):
            continue  # an image/time region has no text offsets
        if not name or end <= start:
            continue
        yield {
            "kind": "span", "schema": schema, "name": name,
            "instance_id": instance_id, "coder": username,
            "start": start, "end": end,
            "field": getattr(span, "target_field", None) or "",
            "span_id": span.get_id() if hasattr(span, "get_id") else None,
        }


def _item_rows(username: str, instance_id: str, labels: dict,
               item_schemes: set) -> Iterable[dict]:
    if not labels or not item_schemes:
        return
    from potato.admin import admin_dashboard
    for code in sorted(admin_dashboard._codes_applied({"labels": labels})):
        schema, name = code.split("::", 1)
        if schema in item_schemes:
            yield {
                "kind": "item", "schema": schema, "name": name,
                "instance_id": instance_id, "coder": username,
                "start": None, "end": None, "field": "",
            }


def _all_rows(config: dict, usernames: Sequence[str]) -> List[dict]:
    from potato.user_state_management import get_user_state_manager
    usm = get_user_state_manager()
    span_schemes, item_schemes = segment_schemes(config)
    rows: List[dict] = []
    for username in usernames:
        state = usm.get_user_state(username)
        if state is None:
            continue
        try:
            annotated = state.get_annotated_instance_ids()
        except Exception:  # noqa: BLE001
            continue
        for instance_id in sorted(annotated, key=str):
            rows.extend(_span_rows(username, instance_id,
                                   state.get_span_annotations(instance_id),
                                   span_schemes))
            rows.extend(_item_rows(username, instance_id,
                                   state.get_label_annotations(instance_id),
                                   item_schemes))
    return rows


def coded_segments(
    config: dict,
    *,
    usernames: Sequence[str],
    code: Optional[str] = None,
    schema: Optional[str] = None,
    coders: Optional[Sequence[str]] = None,
    case_id: Optional[str] = None,
    attribute: Optional[str] = None,
    attribute_value: Optional[str] = None,
    limit: int = 200,
    offset: int = 0,
    context_chars: int = DEFAULT_CONTEXT_CHARS,
    positions: Optional[Dict[str, int]] = None,
    item_fields: bool = True,
) -> Dict[str, Any]:
    """Segments matching the filters, plus per-code counts for the code list.

    ``usernames`` bounds whose work is visible at all (the caller decides:
    an annotator sees only their own). ``coders`` narrows within it.
    ``codes`` in the result counts segments per code under every filter
    except the code filter itself, so the code list shows what picking each
    code would return. ``positions`` maps item id to the viewer's queue
    index; matching segments get a ``position`` to jump to.
    """
    code_schema, code_name = _split_code(code)
    if code_schema and not schema:
        schema = code_schema
    visible = set(usernames)
    if coders:
        visible &= set(coders)

    texts = _ItemText(config)
    cases = _Cases(config)

    def keep(row: dict) -> bool:
        if row["coder"] not in visible:
            return False
        if schema and row["schema"] != schema:
            return False
        if case_id:
            case = cases.case(row["instance_id"])
            if not case or str(case.get("id")) != str(case_id):
                return False
        if attribute:
            value = cases.attribute(row["instance_id"],
                                    texts.item(row["instance_id"]), attribute,
                                    item_fields=item_fields)
            if attribute_value is None or attribute_value == "":
                if value is None:
                    return False
            elif value != str(attribute_value):
                return False
        return True

    all_rows = _all_rows(config, list(usernames))
    candidates = [r for r in all_rows if keep(r)]

    counts: Dict[Tuple[str, str], int] = {}
    for row in candidates:
        key = (row["schema"], row["name"])
        counts[key] = counts.get(key, 0) + 1
    code_counts = [{"code": f"{s}::{n}", "schema": s, "name": n, "count": c}
                   for (s, n), c in sorted(counts.items())]

    matches = [r for r in candidates
               if code_name is None or r["name"] == code_name]
    matches.sort(key=lambda r: (str(r["instance_id"]),
                                r["start"] if r["start"] is not None else -1,
                                r["coder"], r["schema"], r["name"]))
    total = len(matches)
    page = matches[offset:offset + limit] if limit else matches[offset:]

    out = []
    for row in page:
        seg = dict(row)
        seg["code"] = f"{row['schema']}::{row['name']}"
        iid = row["instance_id"]
        if row["kind"] == "span":
            source = texts.anchor(iid, row["field"] or None) or ""
            start, end = row["start"], row["end"]
            if end <= len(source):
                seg["text"] = source[start:end]
                seg["before"] = source[max(0, start - context_chars):start]
                seg["after"] = source[end:end + context_chars]
            else:
                # Offsets that no longer fit the text (the item changed):
                # say so rather than slicing the wrong words.
                seg["text"], seg["before"], seg["after"] = "", "", ""
                seg["stale_offsets"] = True
        else:
            seg["text"] = texts.label(iid)
            seg["before"] = seg["after"] = ""
        case = cases.case(iid)
        seg["case_id"] = case.get("id") if case else None
        seg["case_name"] = case.get("name") if case else None
        if positions is not None and str(iid) in positions:
            seg["position"] = positions[str(iid)]
        out.append(seg)

    return {
        "segments": out,
        "total": total,
        "offset": offset,
        "limit": limit,
        "codes": code_counts,
        # Everyone whose work is visible, not only the coders the filter
        # kept, so the coder picker still offers the others.
        "coders": sorted({r["coder"] for r in all_rows}),
    }
