"""
Affect grid schema (``annotation_type: affect_grid``).

A two-dimensional pad for rating two continuous dimensions at once, such as
valence and arousal on Russell's circumplex (Russell, Weiss & Mendelsohn
1989). The annotator clicks or drags a marker onto the pad, or moves it with
the arrow keys. The pad is square or, with ``shape: circle``, a disc whose
corners cannot be reached.

The answer is one hidden input holding JSON::

    {"x": 0.42, "y": -0.13}

``x`` is the horizontal axis and ``y`` the vertical one, each in its own
configured range (``-1`` to ``1`` by default), with ``y`` growing upwards. The
scheme is unanswered until the marker is placed.

With ``continuous: {display_field: <audio or video field>, sample_hz: 10}``
the marker position is also sampled while that media element plays, into a
second hidden input (the ``_data`` blob)::

    {"display_field": "clip", "sample_hz": 10,
     "trace": [[0.0, 0.1, 0.2], [0.1, 0.12, 0.2], ...],
     "final": {"x": 0.3, "y": 0.4}}

Each trace row is ``[media_time_seconds, x, y]``. Rows are kept sorted by
time. Playing a stretch again replaces the samples recorded for that stretch
the first time, so seeking back and re-rating leaves one sample per moment
rather than two interleaved passes. The ``affect_trace`` export writes the
rows as CSV.
"""

import json
import logging
import math
from typing import Any, Dict, List, Optional, Tuple

from .identifier_utils import (
    escape_html_content, generate_element_identifier, generate_layout_attributes,
    generate_validation_attribute, safe_generate_layout)

logger = logging.getLogger(__name__)

SHAPES = ("square", "circle")
QUADRANTS = ("top_left", "top_right", "bottom_left", "bottom_right")
AXIS_KEYS = ("name", "label", "min", "max", "min_label", "max_label", "step")
CONTINUOUS_KEYS = ("display_field", "sample_hz")
MEDIA_FIELD_TYPES = ("audio", "video")

DEFAULT_X = {"name": "valence", "label": "Valence", "min": -1, "max": 1,
             "min_label": "Unpleasant", "max_label": "Pleasant"}
DEFAULT_Y = {"name": "arousal", "label": "Arousal", "min": -1, "max": 1,
             "min_label": "Calm", "max_label": "Excited"}
DEFAULT_GRID_LINES = 4
DEFAULT_PRECISION = 3
DEFAULT_SIZE = 320
DEFAULT_SAMPLE_HZ = 10
#: Keyboard step as a fraction of an axis's range when ``step`` is not set.
DEFAULT_STEP_FRACTION = 0.05


def _is_number(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _validate_axis(axis: Any, which: str) -> None:
    if not isinstance(axis, dict):
        raise ValueError(f"{which} must be a mapping with name, min, max, min_label and max_label")
    unknown = sorted(set(axis) - set(AXIS_KEYS))
    if unknown:
        raise ValueError(f"{which} has unknown keys {unknown}; allowed: {', '.join(AXIS_KEYS)}")
    if "name" in axis and not (isinstance(axis["name"], str) and axis["name"].strip()):
        raise ValueError(f"{which}.name must be a non-empty string")
    for key in ("label", "min_label", "max_label"):
        if key in axis and not isinstance(axis[key], str):
            raise ValueError(f"{which}.{key} must be text (quote it in YAML)")
    for key in ("min", "max"):
        if key in axis and not _is_number(axis[key]):
            raise ValueError(f"{which}.{key} must be a number")
    low = axis.get("min", -1)
    high = axis.get("max", 1)
    if low >= high:
        raise ValueError(f"{which}.min ({low}) must be less than {which}.max ({high})")
    if "step" in axis:
        step = axis["step"]
        if not _is_number(step) or step <= 0:
            raise ValueError(f"{which}.step must be a number above 0")
        if step > high - low:
            raise ValueError(f"{which}.step ({step}) is larger than the axis range ({high - low})")


def validate_scheme(scheme: Dict[str, Any]) -> None:
    """Raise ValueError for an affect_grid scheme that cannot work as configured.

    Whether ``continuous.display_field`` names an audio or video field of
    ``instance_display`` is checked with the whole config, in
    :func:`validate_binding`.
    """
    for which in ("x_axis", "y_axis"):
        if which in scheme:
            _validate_axis(scheme[which], which)
    x_name = _axis(scheme, "x_axis")["name"]
    y_name = _axis(scheme, "y_axis")["name"]
    if x_name == y_name:
        raise ValueError(f"x_axis and y_axis need different names (both are {x_name!r})")

    shape = scheme.get("shape", "square")
    if shape not in SHAPES:
        raise ValueError(f"shape must be one of {', '.join(SHAPES)}, not {shape!r}")

    quadrants = scheme.get("quadrant_labels")
    if quadrants is not None:
        if not isinstance(quadrants, dict):
            raise ValueError("quadrant_labels must be a mapping of "
                             f"{', '.join(QUADRANTS)} to text")
        unknown = sorted(set(quadrants) - set(QUADRANTS))
        if unknown:
            raise ValueError(f"quadrant_labels has unknown keys {unknown}; "
                             f"allowed: {', '.join(QUADRANTS)}")
        for key, text in quadrants.items():
            if not isinstance(text, str):
                raise ValueError(f"quadrant_labels.{key} must be text (quote it in YAML)")

    grid = scheme.get("grid_lines")
    if grid is not None and not isinstance(grid, bool):
        if not isinstance(grid, int) or not 2 <= grid <= 20:
            raise ValueError("grid_lines must be true, false, or a whole number of "
                             "divisions from 2 to 20")

    center = scheme.get("center_marker")
    if center is not None and not isinstance(center, bool):
        if not (isinstance(center, str) and center.strip()):
            raise ValueError("center_marker must be true, false, or the text to show "
                             "at the centre")

    precision = scheme.get("precision")
    if precision is not None and (isinstance(precision, bool) or not isinstance(precision, int)
                                  or not 0 <= precision <= 6):
        raise ValueError("precision must be a whole number of decimal places from 0 to 6")
    if grid_centre(scheme) is None:
        places = scheme.get("precision", DEFAULT_PRECISION)
        raise ValueError(
            f"with precision {places}, no point that can be stored lies on the "
            f"pad near its centre, so most clicks could not be saved. Set a "
            f"larger precision, or axis ranges whose centre is a multiple of "
            f"{10 ** -places:g}")

    size = scheme.get("size")
    if size is not None and (isinstance(size, bool) or not isinstance(size, int)
                             or not 160 <= size <= 800):
        raise ValueError("size must be a whole number of pixels from 160 to 800")

    show_value = scheme.get("show_value")
    if show_value is not None and not isinstance(show_value, bool):
        raise ValueError("show_value must be true or false")

    continuous = scheme.get("continuous")
    if continuous is not None:
        if not isinstance(continuous, dict):
            raise ValueError("continuous must be a mapping with display_field "
                             "(and optionally sample_hz)")
        unknown = sorted(set(continuous) - set(CONTINUOUS_KEYS))
        if unknown:
            raise ValueError(f"continuous has unknown keys {unknown}; "
                             f"allowed: {', '.join(CONTINUOUS_KEYS)}")
        field = continuous.get("display_field")
        if not (isinstance(field, str) and field.strip()):
            raise ValueError("continuous.display_field must name the instance_display "
                             "audio or video field whose playback is traced")
        hz = continuous.get("sample_hz", DEFAULT_SAMPLE_HZ)
        if not _is_number(hz) or not 1 <= hz <= 60:
            raise ValueError("continuous.sample_hz must be a number from 1 to 60")


def validate_binding(config: Dict[str, Any]) -> List[str]:
    """Each continuous affect_grid's display_field names an audio or video field."""
    fields = ((config or {}).get("instance_display") or {}).get("fields") or []
    by_key = {str(f.get("key")): f for f in fields if isinstance(f, dict)}
    errors = []
    schemes = (config or {}).get("annotation_schemes") or []
    for i, scheme in enumerate(schemes if isinstance(schemes, list) else []):
        if not isinstance(scheme, dict) or scheme.get("annotation_type") != "affect_grid":
            continue
        continuous = scheme.get("continuous")
        if not isinstance(continuous, dict):
            continue
        target = continuous.get("display_field")
        if not isinstance(target, str) or not target:
            continue
        field = by_key.get(target)
        if field is None or field.get("type") not in MEDIA_FIELD_TYPES:
            known = ", ".join(sorted(k for k, f in by_key.items()
                                     if f.get("type") in MEDIA_FIELD_TYPES))
            errors.append(f"annotation_schemes[{i}].continuous.display_field '{target}' does not "
                          f"name an audio or video field in instance_display "
                          f"(audio/video fields: {known or 'none'})")
    return errors


def _axis(scheme: Dict[str, Any], which: str) -> Dict[str, Any]:
    """The axis with its defaults filled in."""
    base = dict(DEFAULT_X if which == "x_axis" else DEFAULT_Y)
    given = scheme.get(which) or {}
    if isinstance(given, dict):
        # An axis given without its own end labels must not inherit valence's.
        if "name" in given:
            base.update({"label": given["name"], "min_label": "", "max_label": ""})
        base.update(given)
    low, high = base["min"], base["max"]
    base.setdefault("step", (high - low) * DEFAULT_STEP_FRACTION)
    return base


def parse_point(value: Any) -> Optional[Dict[str, float]]:
    """A stored answer as ``{"x": float, "y": float}``, or None."""
    if isinstance(value, str):
        if not value.strip():
            return None
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, dict):
        return None
    try:
        x, y = float(value["x"]), float(value["y"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return {"x": x, "y": y}


def parse_trace(value: Any) -> List[Tuple[float, float, float]]:
    """The ``[t, x, y]`` rows of a stored ``_data`` blob, sorted by time."""
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else {}
        except ValueError:
            return []
    if not isinstance(value, dict):
        return []
    rows = []
    for row in value.get("trace") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 3:
            continue
        try:
            t, x, y = float(row[0]), float(row[1]), float(row[2])
        except (TypeError, ValueError):
            continue
        if all(math.isfinite(v) for v in (t, x, y)):
            rows.append((t, x, y))
    rows.sort(key=lambda r: r[0])
    return rows


def axis_names(scheme: Dict[str, Any]) -> Tuple[str, str]:
    """The configured names of the x and y axes."""
    return str(_axis(scheme, "x_axis")["name"]), str(_axis(scheme, "y_axis")["name"])


def axis_ranges(scheme: Dict[str, Any]) -> Tuple[Tuple[float, float], Tuple[float, float]]:
    x, y = _axis(scheme, "x_axis"), _axis(scheme, "y_axis")
    return (float(x["min"]), float(x["max"])), (float(y["min"]), float(y["max"]))


def point_problems(scheme: Dict[str, Any], point: Dict[str, float]) -> List[str]:
    """Why ``point`` could not have come from this scheme's pad (empty if it could)."""
    (x0, x1), (y0, y1) = axis_ranges(scheme)
    x_name, y_name = axis_names(scheme)
    problems = []
    eps = 1e-9
    if not x0 - eps <= point["x"] <= x1 + eps:
        problems.append(f"x ({x_name}) is {point['x']}, outside {x0} to {x1}")
    if not y0 - eps <= point["y"] <= y1 + eps:
        problems.append(f"y ({y_name}) is {point['y']}, outside {y0} to {y1}")
    if not problems and scheme.get("shape") == "circle":
        u = 2 * (point["x"] - x0) / (x1 - x0) - 1
        v = 2 * (point["y"] - y0) / (y1 - y0) - 1
        if math.hypot(u, v) > 1 + 1e-6:
            problems.append(f"({point['x']}, {point['y']}) lies outside the circle")
    return problems


def _grid_candidates(value: float, places: int) -> List[float]:
    f = 10 ** places
    return sorted({round(math.floor(value * f) / f, places) + 0.0,
                   round(math.ceil(value * f) / f, places) + 0.0})


def grid_centre(scheme: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """The point on the scheme's precision grid nearest the pad's centre that
    lies on the pad, or None when no grid point near the centre does (a
    circle on 0..1 at precision 0, whose nearest grid points are corners)."""
    (x0, x1), (y0, y1) = axis_ranges(scheme)
    places = scheme.get("precision", DEFAULT_PRECISION)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    inside = [{"x": x, "y": y}
              for x in _grid_candidates(cx, places) for y in _grid_candidates(cy, places)
              if not point_problems(scheme, {"x": x, "y": y})]
    if not inside:
        return None
    return min(inside, key=lambda p: (p["x"] - cx) ** 2 + (p["y"] - cy) ** 2)


def round_on_pad(scheme: Dict[str, Any], point: Dict[str, float]) -> Dict[str, float]:
    """``point``, which lies on the pad, rounded to the scheme's precision
    without leaving it. Plain rounding can carry a point near a circle's rim,
    or near an axis end that is off the grid, just outside, and the save path
    refuses that. The nearest of the four surrounding grid points that is on
    the pad is used instead, and failing that the grid point nearest the
    centre. affect-grid.js roundPoint does the same."""
    places = scheme.get("precision", DEFAULT_PRECISION)
    rounded = {k: round(v, places) + 0.0 for k, v in point.items()}
    if not point_problems(scheme, rounded):
        return rounded
    (x0, x1), (y0, y1) = axis_ranges(scheme)
    sx, sy = (x1 - x0) or 1.0, (y1 - y0) or 1.0
    inside = [{"x": x, "y": y}
              for x in _grid_candidates(point["x"], places)
              for y in _grid_candidates(point["y"], places)
              if not point_problems(scheme, {"x": x, "y": y})]
    if inside:
        return min(inside, key=lambda p: ((p["x"] - point["x"]) / sx) ** 2
                   + ((p["y"] - point["y"]) / sy) ** 2)
    return grid_centre(scheme) or rounded


def answer_problem(scheme: Dict[str, Any], label: str, value: Any) -> Optional[str]:
    """Why a value saved for this scheme cannot be kept, or None.

    ``label`` is ``_data`` for the continuous trace blob; any other label is
    the marker's point. The web save path runs this as MCP's answer check
    does, so a point off the pad or a value that is not a point is refused
    rather than stored and dropped by the exports."""
    if label == "_data":
        blob = value
        if isinstance(blob, str):
            try:
                blob = json.loads(blob)
            except ValueError:
                return "the trace is not JSON"
        if not isinstance(blob, dict):
            return "the trace must be an object with a \"trace\" list"
        rows = blob.get("trace") or []
        if not isinstance(rows, list):
            return "\"trace\" must be a list of [time, x, y] rows"
        for row in rows:
            if (not isinstance(row, (list, tuple)) or len(row) != 3
                    or any(isinstance(v, bool) or not isinstance(v, (int, float))
                           or not math.isfinite(v) for v in row)):
                return "each trace row must be [time, x, y] with three numbers"
            problems = point_problems(scheme, {"x": float(row[1]), "y": float(row[2])})
            if problems:
                return "a trace row is off the pad: " + "; ".join(problems)
        return None
    point = parse_point(value)
    raw = value
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    # parse_point casts, so it reads true as 1 and "0.5" as 0.5; the page
    # and MCP store numbers, and a save must too.
    if point is None or not isinstance(raw, dict) or any(
            isinstance(raw.get(k), bool) or not isinstance(raw.get(k), (int, float))
            for k in ("x", "y")):
        return 'the answer must be a point {"x": number, "y": number}'
    problems = point_problems(scheme, point)
    return "; ".join(problems) if problems else None


def generate_affect_grid_layout(annotation_scheme: Dict[str, Any]) -> Tuple[str, List[Tuple[str, str]]]:
    return safe_generate_layout(annotation_scheme, _generate_internal)


def _grid_svg(divisions: int, shape: str) -> str:
    """The pad's background: boundary, optional grid lines, and the two axes."""
    parts = []
    if shape == "circle":
        parts.append('<circle class="ag-bg" cx="50" cy="50" r="50"/>')
    else:
        parts.append('<rect class="ag-bg" x="0" y="0" width="100" height="100"/>')
    if divisions:
        for k in range(1, divisions):
            p = round(100 * k / divisions, 4)
            if abs(p - 50) < 1e-6:
                continue
            if shape == "circle":
                # Chord of the circle at this offset, so lines stop at the edge.
                half = math.sqrt(max(0.0, 50 ** 2 - (p - 50) ** 2))
                a, b = round(50 - half, 4), round(50 + half, 4)
                parts.append(f'<line class="ag-grid" x1="{p}" y1="{a}" x2="{p}" y2="{b}"/>')
                parts.append(f'<line class="ag-grid" x1="{a}" y1="{p}" x2="{b}" y2="{p}"/>')
            else:
                parts.append(f'<line class="ag-grid" x1="{p}" y1="0" x2="{p}" y2="100"/>')
                parts.append(f'<line class="ag-grid" x1="0" y1="{p}" x2="100" y2="{p}"/>')
    parts.append('<line class="ag-axis" x1="50" y1="0" x2="50" y2="100"/>')
    parts.append('<line class="ag-axis" x1="0" y1="50" x2="100" y2="50"/>')
    return ('<svg class="ag-svg" viewBox="0 0 100 100" preserveAspectRatio="none" '
            'aria-hidden="true" focusable="false">' + "".join(parts) + "</svg>")


def _generate_internal(annotation_scheme: Dict[str, Any]) -> Tuple[str, List[Tuple[str, str]]]:
    schema_name = annotation_scheme["name"]
    try:
        validate_scheme(annotation_scheme)
    except ValueError as e:
        raise ValueError(f"affect_grid '{schema_name}': {e}")
    x_axis = _axis(annotation_scheme, "x_axis")
    y_axis = _axis(annotation_scheme, "y_axis")
    shape = annotation_scheme.get("shape", "square")
    grid = annotation_scheme.get("grid_lines", True)
    divisions = DEFAULT_GRID_LINES if grid is True else (int(grid) if grid else 0)
    center = annotation_scheme.get("center_marker", False)
    center_text = center if isinstance(center, str) else ("Neutral" if center else "")
    quadrants = annotation_scheme.get("quadrant_labels") or {}
    precision = annotation_scheme.get("precision", DEFAULT_PRECISION)
    size = annotation_scheme.get("size", DEFAULT_SIZE)
    show_value = annotation_scheme.get("show_value", True)
    continuous = annotation_scheme.get("continuous")
    instructions = annotation_scheme.get("instructions", "")

    esc = escape_html_content(schema_name)
    identifiers = generate_element_identifier(schema_name, schema_name, "hidden")
    validation = generate_validation_attribute(annotation_scheme)
    layout_attrs = generate_layout_attributes(annotation_scheme)

    def axis_cfg(axis):
        return {"name": str(axis["name"]), "label": str(axis.get("label") or axis["name"]),
                "min": axis["min"], "max": axis["max"], "step": axis["step"]}

    cfg = {
        "schema": schema_name,
        "x": axis_cfg(x_axis),
        "y": axis_cfg(y_axis),
        "shape": shape,
        "precision": precision,
        "show_value": bool(show_value),
    }
    if continuous:
        cfg["continuous"] = {
            "display_field": continuous["display_field"],
            "sample_hz": continuous.get("sample_hz", DEFAULT_SAMPLE_HZ),
        }

    def label(cls, text):
        return f'<span class="{cls}">{escape_html_content(text)}</span>' if text else ""

    quadrant_html = "".join(
        f'<span class="ag-quadrant ag-q-{q.replace("_", "-")}" aria-hidden="true">'
        f'{escape_html_content(quadrants[q])}</span>'
        for q in QUADRANTS if quadrants.get(q))
    center_html = ""
    if center:
        center_html = ('<span class="ag-center" aria-hidden="true"></span>'
                       f'<span class="ag-center-label" aria-hidden="true">'
                       f'{escape_html_content(center_text)}</span>')
    x_title = escape_html_content(cfg["x"]["label"])
    y_title = escape_html_content(cfg["y"]["label"])
    pad_label = escape_html_content(
        f"{cfg['x']['label']} (left to right) and {cfg['y']['label']} (bottom to top)")

    trace_html = ""
    if continuous:
        trace_html = (
            '<p class="ag-trace-status" aria-live="polite"></p>'
            f'<input type="hidden" class="annotation-data-input affect-grid-trace" '
            f'name="{esc}" schema="{esc}" label_name="_data" value="">')

    html = f"""
    <form id="{esc}" class="annotation-form affect-grid" action="javascript:void(0)"
          data-annotation-type="affect_grid" data-schema-name="{esc}"
          data-affect-config='{escape_html_content(json.dumps(cfg))}' {layout_attrs}>
        <fieldset schema="{esc}">
            <legend class="ag-title">{escape_html_content(annotation_scheme["description"])}</legend>
            {f'<p class="ag-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
            <div class="ag-body" style="--ag-size: {int(size)}px">
                <div class="ag-axis-title" aria-hidden="true">{x_title} left to right &middot; {y_title} bottom to top</div>
                {label("ag-end ag-y-max", y_axis.get("max_label", ""))}
                <div class="ag-row">
                    {label("ag-end ag-x-min", x_axis.get("min_label", ""))}
                    <div class="ag-pad ag-shape-{shape}" tabindex="0" role="slider"
                         aria-roledescription="two-dimensional rating pad"
                         aria-label="{pad_label}" aria-valuetext="Not placed">
                        {_grid_svg(divisions, shape)}
                        {quadrant_html}
                        {center_html}
                        <span class="ag-marker" hidden></span>
                    </div>
                    {label("ag-end ag-x-max", x_axis.get("max_label", ""))}
                </div>
                {label("ag-end ag-y-min", y_axis.get("min_label", ""))}
                <div class="ag-footer">
                    <span class="ag-readout" aria-live="polite"{'' if show_value else ' hidden'}></span>
                    <button type="button" class="ag-clear" disabled>Clear</button>
                </div>
                <p class="ag-keys">Click or drag on the grid. Arrow keys move the marker
                    (Shift moves further); Delete clears it.</p>
                {trace_html}
            </div>
            <input type="hidden" class="annotation-input affect-grid-input"
                   id="{identifiers['id']}" name="{identifiers['name']}"
                   schema="{identifiers['schema']}" label_name="{identifiers['label_name']}"
                   validation="{validation}" value="">
        </fieldset>
    </form>
    """
    logger.debug("Generated affect_grid layout for %s", schema_name)
    return html, []
