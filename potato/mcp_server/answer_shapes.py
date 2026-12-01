"""
What an answer to each scheme looks like, for an agent and for the store.

An agent answers in the natural shape (`{"sentiment": "positive"}`,
`{"topics": ["sports", "politics"]}`), and the browser saves in another one: a
flat `/updateinstance` payload keyed `schema:::label`, with a per-type rule for
what the label and the value are (`radio` stores the option name as both,
`likert` the point as a string, `text` uses the label `text_box`). This module
is the translation, in both directions, and the description of the natural
shape that `potato__get_task_spec` publishes.

Machine answers go through `_update_instance_core` with the payload built here,
so they are stored, graded and exported by exactly the code a browser save
goes through. Nothing here writes.

Only types whose stored shape has been checked against a real browser save
are writable. Anything else is described as `writable: false` with a link to
the annotation page, rather than guessed at: a guessed shape stores rows the UI
cannot restore and the exporters misread.
"""

from __future__ import annotations

import math

from typing import Any, Dict, List, Optional, Tuple

SEP = ":::"

#: The types an agent can answer over MCP, and the kind of answer each takes.
WRITABLE_KINDS = {
    "radio": "choice",
    "select": "choice",
    "likert": "scale",
    "multiselect": "choices",
    "text": "text",
    "number": "number",
    "slider": "number",
    "multirate": "matrix",
    "span": "spans",
}


def label_names(scheme: Dict[str, Any]) -> List[str]:
    """The label names a scheme declares, in order."""
    out: List[str] = []
    for label in scheme.get("labels") or []:
        if isinstance(label, dict):
            name = label.get("name")
            if name is not None:
                out.append(str(name))
        elif label is not None:
            out.append(str(label))
    return out


def _is_required(scheme: Dict[str, Any]) -> bool:
    requirement = scheme.get("label_requirement")
    if isinstance(requirement, dict) and requirement.get("required"):
        return True
    return scheme.get("required") is True


def _kind(scheme: Dict[str, Any]) -> Optional[str]:
    atype = scheme.get("annotation_type")
    if atype == "likert" and scheme.get("labels"):
        # A likert with its own labels renders as a radio row; the label is
        # the answer, not the point.
        return "choice"
    return WRITABLE_KINDS.get(atype)


def scheme_spec(scheme: Dict[str, Any]) -> Dict[str, Any]:
    """One scheme, described for an agent that has to answer it."""
    atype = scheme.get("annotation_type")
    spec: Dict[str, Any] = {
        "name": scheme.get("name"),
        "type": atype,
        "question": scheme.get("description", ""),
        "required": _is_required(scheme),
    }
    kind = _kind(scheme)
    if atype == "pure_display":
        spec["display_only"] = True
        text = scheme.get("labels") or scheme.get("description")
        spec["text"] = (" ".join(map(str, text)) if isinstance(text, list)
                        else str(text or ""))
        return spec
    if kind is None:
        spec["writable"] = False
        spec["note"] = (f"{atype} answers cannot be written over MCP yet. "
                        "A person can answer it on the annotation page.")
        return spec

    spec["writable"] = True
    if kind == "choice":
        labels = label_names(scheme)
        spec["answer"] = {"kind": "one label", "labels": labels,
                          "example": labels[0] if labels else None}
    elif kind == "choices":
        labels = label_names(scheme)
        spec["answer"] = {"kind": "list of labels", "labels": labels,
                          "example": labels[:2]}
    elif kind == "scale":
        size = int(scheme.get("size") or 5)
        spec["answer"] = {"kind": "integer", "min": 1, "max": size,
                          "min_label": scheme.get("min_label"),
                          "max_label": scheme.get("max_label"),
                          "example": (size + 1) // 2}
    elif kind == "text":
        boxes = [str(b).strip() for b in (scheme.get("labels") or [])]
        if boxes:
            spec["answer"] = {"kind": "object of text", "fields": boxes,
                              "example": {boxes[0]: "..."}}
        else:
            spec["answer"] = {"kind": "text", "example": "..."}
    elif kind == "number":
        answer: Dict[str, Any] = {"kind": "number"}
        for key in ("min_value", "max_value", "step"):
            if scheme.get(key) is not None:
                answer[key.replace("_value", "")] = scheme[key]
        answer["example"] = scheme.get("starting_value", scheme.get("min_value", 0))
        spec["answer"] = answer
    elif kind == "matrix":
        rows = [str(o) for o in (scheme.get("options") or [])]
        columns = label_names(scheme)
        spec["answer"] = {"kind": "object of row to column", "rows": rows,
                          "columns": columns,
                          "example": {rows[0]: columns[0]} if rows and columns else {}}
    elif kind == "spans":
        labels = label_names(scheme)
        spec["answer"] = {
            "kind": "spans", "labels": labels,
            "example": [{"label": labels[0] if labels else "LABEL",
                         "start": 0, "end": 5}],
            "note": "Pass spans in the `spans` argument, not `answers`. "
                    "start/end are code-point offsets into the item text, end "
                    "exclusive."}
    return spec


# --------------------------------------------------------------------- write --

class AnswerError(ValueError):
    """An answer that does not fit its scheme. The message says how to fix it."""


def _number(value: Any, scheme: Dict[str, Any], where: str) -> float:
    if isinstance(value, bool):
        raise AnswerError(f"{where} must be a number, not {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise AnswerError(f"{where} must be a number, not {value!r}")
    if not math.isfinite(number):
        # NaN passes both range comparisons and was stored as "nan".
        raise AnswerError(f"{where} must be a finite number, not {value!r}")
    low, high = scheme.get("min_value"), scheme.get("max_value")
    if low is not None and number < float(low):
        raise AnswerError(f"{where} is {value}, below the minimum {low}")
    if high is not None and number > float(high):
        raise AnswerError(f"{where} is {value}, above the maximum {high}")
    return number


def _num_text(number: float) -> str:
    return str(int(number)) if float(number).is_integer() else str(number)


def answer_to_payload(scheme: Dict[str, Any], value: Any) -> Dict[str, str]:
    """`{schema:::label: value}` entries for one scheme's answer.

    Raises AnswerError when the answer does not fit the scheme.
    """
    name = str(scheme.get("name"))
    kind = _kind(scheme)
    where = f"answers[{name!r}]"
    if kind is None or kind == "spans":
        if kind == "spans":
            raise AnswerError(f"{name!r} is a span scheme; pass its spans in "
                              f"`spans`, not `answers`")
        raise AnswerError(f"{name!r} is a {scheme.get('annotation_type')} "
                          f"scheme, which cannot be answered over MCP")

    if kind == "choice":
        labels = label_names(scheme)
        chosen = str(value)
        if chosen not in labels:
            raise AnswerError(f"{where} is {value!r}; it must be one of {labels}")
        return {f"{name}{SEP}{chosen}": chosen}

    if kind == "choices":
        labels = label_names(scheme)
        values = value if isinstance(value, list) else [value]
        bad = [v for v in values if str(v) not in labels]
        if bad:
            raise AnswerError(f"{where} has {bad}, which are not labels of "
                              f"{name!r}; choose from {labels}")
        return {f"{name}{SEP}{v}": str(v) for v in values}

    if kind == "scale":
        size = int(scheme.get("size") or 5)
        try:
            point = int(value)
        except (TypeError, ValueError):
            raise AnswerError(f"{where} must be an integer from 1 to {size}")
        if isinstance(value, bool) or not 1 <= point <= size or str(point) != str(value).strip():
            raise AnswerError(f"{where} must be an integer from 1 to {size}, "
                              f"not {value!r}")
        return {f"{name}{SEP}{point}": str(point)}

    if kind == "text":
        boxes = [str(b).strip() for b in (scheme.get("labels") or [])]
        if boxes:
            if not isinstance(value, dict):
                raise AnswerError(f"{where} must be an object with the fields "
                                  f"{boxes}")
            unknown = [k for k in value if k not in boxes]
            if unknown:
                raise AnswerError(f"{where} has fields {unknown}; {name!r} "
                                  f"has {boxes}")
            return {f"{name}{SEP}{k}": str(v) for k, v in value.items()}
        if isinstance(value, (dict, list)):
            raise AnswerError(f"{where} must be text")
        return {f"{name}{SEP}text_box": str(value)}

    if kind == "number":
        atype = scheme.get("annotation_type")
        return {f"{name}{SEP}{atype}": _num_text(_number(value, scheme, where))}

    if kind == "matrix":
        rows = [str(o) for o in (scheme.get("options") or [])]
        columns = label_names(scheme)
        if not isinstance(value, dict):
            raise AnswerError(f"{where} must be an object of row to column, "
                              f"rows {rows}, columns {columns}")
        out = {}
        for row, column in value.items():
            if str(row) not in rows:
                raise AnswerError(f"{where} has row {row!r}; rows are {rows}")
            if str(column) not in columns:
                raise AnswerError(f"{where}[{row!r}] is {column!r}; columns "
                                  f"are {columns}")
            out[f"{name}{SEP}{row}"] = str(column)
        return out

    raise AnswerError(f"{name!r} cannot be answered over MCP")  # pragma: no cover


def spans_to_payload(schemes: Dict[str, Dict[str, Any]], spans: Any,
                     text: Optional[str]) -> List[Dict[str, Any]]:
    """`span_annotations` entries in the browser's shape.

    Every bad span, and every bad field in a span, is named in one error, as
    label answers are: one round trip per mistake made an agent with three
    bad spans call three times.
    """
    if spans in (None, []):
        return []
    if not isinstance(spans, list):
        raise AnswerError("spans must be a list of {schema, label, start, end}")
    out = []
    problems: List[str] = []
    for index, span in enumerate(spans):
        where = f"spans[{index}]"
        if not isinstance(span, dict):
            problems.append(f"{where} must be an object")
            continue
        schema = span.get("schema")
        if schema is None:
            span_schemes = [n for n, s in schemes.items()
                            if s.get("annotation_type") == "span"]
            if len(span_schemes) == 1:
                schema = span_schemes[0]
            else:
                problems.append(f"{where} needs `schema`; span schemes are "
                                f"{span_schemes}")
                schema = None
        scheme = schemes.get(str(schema)) if schema is not None else None
        bad = len(problems)
        label = span.get("label", span.get("name"))
        if schema is not None and (scheme is None
                                   or scheme.get("annotation_type") != "span"):
            problems.append(f"{where}.schema {schema!r} is not a span scheme")
        elif scheme is not None:
            labels = label_names(scheme)
            if str(label) not in labels:
                problems.append(f"{where}.label {label!r} is not one of {labels}")
        try:
            start, end = int(span["start"]), int(span["end"])
        except (KeyError, TypeError, ValueError):
            problems.append(f"{where} needs integer start and end")
        else:
            if start < 0 or end <= start:
                problems.append(f"{where}: need 0 <= start < end, got {start}, {end}")
            elif text is not None and end > len(text):
                problems.append(f"{where} ends at {end}, past the item text "
                                f"({len(text)} code points)")
        if len(problems) == bad and scheme is not None:
            out.append({"schema": str(schema), "name": str(label),
                        "title": str(label), "start": start, "end": end,
                        "value": 1})
    if problems:
        raise AnswerError("; ".join(problems))
    return out


def build_payload(schemes: Dict[str, Dict[str, Any]], answers: Any,
                  spans: Any = None, text: Optional[str] = None,
                  ) -> Tuple[Dict[str, str], List[Dict[str, Any]]]:
    """The whole `/updateinstance` body for one item: (annotations, spans).

    Every problem is collected and raised together, so an agent fixes its
    answer once rather than one field per round trip.
    """
    problems: List[str] = []
    annotations: Dict[str, str] = {}
    if answers is not None and not isinstance(answers, dict):
        raise AnswerError("answers must be an object of scheme to answer")
    for name, value in (answers or {}).items():
        scheme = schemes.get(str(name))
        if scheme is None:
            problems.append(f"{name!r} is not a scheme of this task; schemes "
                            f"are {sorted(schemes)}")
            continue
        try:
            annotations.update(answer_to_payload(scheme, value))
        except AnswerError as e:
            problems.append(str(e))
    span_payload: List[Dict[str, Any]] = []
    try:
        span_payload = spans_to_payload(schemes, spans, text)
    except AnswerError as e:
        problems.append(str(e))
    if problems:
        raise AnswerError("; ".join(problems))
    return annotations, span_payload


def missing_required(schemes: Dict[str, Dict[str, Any]],
                     annotations: Dict[str, str],
                     spans: List[Dict[str, Any]]) -> List[str]:
    """Required schemes the payload leaves unanswered."""
    answered = {key.split(SEP, 1)[0] for key in annotations}
    answered |= {s["schema"] for s in spans}
    return [name for name, scheme in schemes.items()
            if _is_required(scheme) and _kind(scheme) is not None
            and name not in answered]


# ---------------------------------------------------------------------- read --

def stored_to_answers(schemes: Dict[str, Dict[str, Any]],
                      labels: Dict[Any, Any]) -> Dict[str, Any]:
    """Stored `{Label: value}` back into the shape an agent writes.

    The inverse of `answer_to_payload`, so `get_annotations` returns what
    `submit_annotation` accepts.
    """
    by_scheme: Dict[str, Dict[str, Any]] = {}
    for label, value in (labels or {}).items():
        schema = getattr(label, "get_schema", lambda: None)()
        name = getattr(label, "get_name", lambda: None)()
        if schema is None:
            continue
        by_scheme.setdefault(str(schema), {})[str(name)] = value

    out: Dict[str, Any] = {}
    for schema, entries in by_scheme.items():
        scheme = schemes.get(schema) or {}
        kind = _kind(scheme)
        if kind == "choice":
            chosen = [n for n, v in entries.items() if _truthy(v)]
            out[schema] = chosen[0] if len(chosen) == 1 else chosen
        elif kind == "choices":
            out[schema] = [n for n, v in entries.items() if _truthy(v)]
        elif kind == "scale":
            points = [n for n, v in entries.items() if _truthy(v)]
            out[schema] = int(points[0]) if len(points) == 1 and points[0].isdigit() else points
        elif kind == "text":
            if list(entries) == ["text_box"]:
                out[schema] = entries["text_box"]
            else:
                out[schema] = dict(entries)
        elif kind == "number":
            value = next(iter(entries.values()))
            try:
                number = float(value)
                out[schema] = int(number) if number.is_integer() else number
            except (TypeError, ValueError):
                out[schema] = value
        else:
            out[schema] = dict(entries)
    return out


def _truthy(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str) and value.strip().lower() in ("", "false", "off"):
        return False
    return True
