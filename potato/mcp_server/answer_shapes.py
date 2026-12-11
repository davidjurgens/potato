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
    "affect_grid": "point2d",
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


def _max_selections(scheme: Dict[str, Any]) -> Optional[int]:
    """A multiselect's ``max_selections``, as the page and the save check read it."""
    from potato.server_utils.selection_caps import cap_of
    return cap_of(scheme)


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
    # "Nothing to mark here" (schemas/nothing_option.py), answered through
    # submit_annotation's `nothing_here`, writable or not.
    from potato.server_utils.schemas.nothing_option import offers_nothing_option
    if offers_nothing_option(scheme):
        spec["nothing_here"] = True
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
        if spec.get("nothing_here"):
            spec["note"] += (" An item with nothing to mark can be answered "
                             "with submit_annotation's nothing_here.")
        return spec

    spec["writable"] = True
    if kind == "choice":
        labels = label_names(scheme)
        spec["answer"] = {"kind": "one label", "labels": labels,
                          "example": labels[0] if labels else None}
    elif kind == "choices":
        labels = label_names(scheme)
        cap = _max_selections(scheme)
        spec["answer"] = {"kind": "list of labels", "labels": labels,
                          "example": labels[:min(2, cap or 2)]}
        if cap is not None:
            spec["answer"]["max_selections"] = cap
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
    elif kind == "point2d":
        from potato.server_utils.schemas.affect_grid import _axis, axis_ranges
        (x0, x1), (y0, y1) = axis_ranges(scheme)
        x_axis, y_axis = _axis(scheme, "x_axis"), _axis(scheme, "y_axis")
        shape = scheme.get("shape", "square")
        spec["answer"] = {
            "kind": "point", "shape": shape,
            "x": {"name": x_axis["name"], "min": x0, "max": x1,
                  "min_label": x_axis.get("min_label"), "max_label": x_axis.get("max_label")},
            "y": {"name": y_axis["name"], "min": y0, "max": y1,
                  "min_label": y_axis.get("min_label"), "max_label": y_axis.get("max_label")},
            "example": {"x": (x0 + x1) / 2, "y": (y0 + y1) / 2},
            "note": ("An object {x, y}, each within its axis range; y grows upwards. "
                     + ("On a circle the point must lie inside the disc. " if shape == "circle" else "")
                     + "The continuous trace, if the scheme records one, cannot be written over MCP."),
        }
    elif kind == "spans":
        labels = label_names(scheme)
        spec["answer"] = {
            "kind": "spans", "labels": labels,
            "example": [{"label": labels[0] if labels else "LABEL",
                         "start": 0, "end": 5}],
            "note": "Pass spans in the `spans` argument, not `answers`. "
                    "start/end are code-point offsets into the item text, end "
                    "exclusive."}
        from potato.server_utils.schemas.object_attributes import scheme_definitions
        definitions = scheme_definitions(scheme)
        if definitions:
            # Each span can carry these, as {"attributes": {name: value}}.
            spec["answer"]["attributes"] = definitions
            first = definitions[0]
            example_label = (first.get("labels") or labels or ["LABEL"])[0]
            spec["answer"]["example"] = [{"label": example_label, "start": 0, "end": 5,
                                          "attributes": {first["name"]: _example_value(first)}}]
            spec["answer"]["note"] += (
                " Each span may carry `attributes`, an object of attribute name "
                "to value; `attributes` lists them, with the labels each applies "
                "to. Resubmitting a span with new attributes updates it.")
    return spec


def _example_value(definition: Dict[str, Any]) -> Any:
    """A value that fits one attribute definition, for a spec's example."""
    if definition.get("default") is not None:
        return definition["default"]
    kind = definition["type"]
    if kind == "select":
        return definition["options"][0]
    if kind == "multi":
        return definition["options"][:1]
    if kind == "bool":
        return True
    if kind == "number":
        return definition.get("min", 0)
    return "..."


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


def _point_text(scheme: Dict[str, Any], value: Any, where: str) -> str:
    """An affect_grid answer as the JSON the page stores: {"x":..,"y":..}."""
    import json

    from potato.server_utils.schemas.affect_grid import (
        DEFAULT_PRECISION, axis_names, point_problems)

    x_name, y_name = axis_names(scheme)
    if not isinstance(value, dict):
        raise AnswerError(f"{where} must be an object {{\"x\": .., \"y\": ..}} "
                          f"(x is {x_name}, y is {y_name})")
    # The axis names are accepted as well as x and y.
    raw_x = value.get("x", value.get(x_name))
    raw_y = value.get("y", value.get(y_name))
    if raw_x is None or raw_y is None:
        raise AnswerError(f"{where} needs both x ({x_name}) and y ({y_name})")
    unknown = sorted(set(value) - {"x", "y", x_name, y_name})
    if unknown:
        raise AnswerError(f"{where} has keys {unknown}; it takes x and y")
    point = {"x": _number(raw_x, {}, f"{where}.x"), "y": _number(raw_y, {}, f"{where}.y")}
    problems = point_problems(scheme, point)
    if problems:
        raise AnswerError(f"{where}: " + "; ".join(problems))
    # Rounded without leaving the pad: the save path checks the stored point.
    from potato.server_utils.schemas.affect_grid import round_on_pad
    point = round_on_pad(scheme, point)
    return json.dumps({"x": _plain(point["x"]), "y": _plain(point["y"])},
                      separators=(",", ":"))


def _plain(number: float):
    """1.0 as 1, as the page's JSON.stringify writes it."""
    return int(number) if float(number).is_integer() else number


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
        chosen = list(dict.fromkeys(str(v) for v in values))
        cap = _max_selections(scheme)
        if cap is not None and len(chosen) > cap:
            raise AnswerError(f"{where} has {len(chosen)} labels; {name!r} "
                              f"allows at most {cap}")
        return {f"{name}{SEP}{v}": v for v in chosen}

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

    if kind == "point2d":
        return {f"{name}{SEP}{name}": _point_text(scheme, value, where)}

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
        attributes = None
        # `attributes: null` says nothing, like leaving the key out: the span
        # keeps its stored values. `{}` is what clears them.
        if (span.get("attributes") is not None and len(problems) == bad
                and scheme is not None):
            from potato.server_utils.schemas.object_attributes import (
                clean_values, scheme_definitions)
            definitions = scheme_definitions(scheme)
            if not definitions and span.get("attributes"):
                problems.append(f"{where}.attributes: scheme {schema!r} declares "
                                f"no attributes")
            else:
                attributes, bad_values = clean_values(
                    definitions, str(label), span.get("attributes"),
                    f"{where}.attributes")
                problems.extend(bad_values)
        if len(problems) == bad and scheme is not None:
            entry = {"schema": str(schema), "name": str(label),
                     "title": str(label), "start": start, "end": end,
                     "value": 1}
            if attributes is not None:
                entry["attributes"] = attributes
            out.append(entry)
    if problems:
        raise AnswerError("; ".join(problems))
    return out


def nothing_to_payload(schemes: Dict[str, Dict[str, Any]],
                       nothing: Any) -> Optional[List[str]]:
    """`nothing_here` checked: the schemes answered "Nothing to mark here".

    None when it was not given, which leaves the stored answer alone; a list
    (possibly empty) replaces it, as the annotation page's save does.
    """
    if nothing is None:
        return None
    from potato.server_utils.schemas.nothing_option import offers_nothing_option
    if not isinstance(nothing, list) or not all(isinstance(n, str) for n in nothing):
        raise AnswerError("nothing_here must be a list of scheme names")
    wrong = [n for n in nothing
             if n not in schemes or not offers_nothing_option(schemes[n])]
    if wrong:
        offered = sorted(n for n, s in schemes.items() if offers_nothing_option(s))
        raise AnswerError(
            f"nothing_here: {wrong} do not offer 'Nothing to mark here'; the "
            f"schemes that do are {offered} (nothing_here: true in "
            f"potato__get_task_spec)")
    return sorted(set(nothing))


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
                     spans: List[Dict[str, Any]],
                     nothing: Optional[List[str]] = None) -> List[str]:
    """Required schemes the payload leaves unanswered."""
    answered = {key.split(SEP, 1)[0] for key in annotations}
    answered |= {s["schema"] for s in spans}
    answered |= set(nothing or ())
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
        elif kind == "point2d":
            from potato.server_utils.schemas.affect_grid import parse_point
            point = parse_point(entries.get(schema))
            out[schema] = point if point is not None else dict(entries)
        else:
            out[schema] = dict(entries)
    return out


def _truthy(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str) and value.strip().lower() in ("", "false", "off"):
        return False
    return True
