"""
volume_annotation: label 3D medical volumes (DICOM series, NIfTI) slice by slice.

Three linked views (axial, coronal, sagittal), window/level presets, and
per-label brush, eraser, box and polygon tools. Brush masks are stored per
axial slice in canonical voxel space (potato/media/volume_masks.py) and export
to a NIfTI label volume or a DICOM SEG; boxes and polygons are stored as voxel
coordinates. Masks between painted slices can be interpolated, and an
RTSTRUCT on the item can seed the masks.

The ``skeleton`` tool (opt in through ``tools``) traces branching structures
such as neurons: each click adds a node joined to the selected one, and
selecting an earlier node starts a branch. Nodes are stored in voxel
coordinates with a radius and a parent, and the ``swc`` export writes them as
SWC files (potato/export/swc_exporter.py). A label's optional ``swc_type``
sets the SWC structure type of its nodes.

DICOM headers carry patient information: only ``display_tags`` reach the
annotator, and identifying ones only if also in ``allow_identifying_tags``.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Tuple

from .identifier_utils import (escape_html_content, generate_layout_attributes,
                               safe_generate_layout)

logger = logging.getLogger(__name__)

VALID_TOOLS = ("navigate", "brush", "eraser", "box", "polygon", "skeleton", "point", "ruler",
               "threshold", "grow_cut")
DEFAULT_TOOLS = ["navigate", "brush", "eraser", "box", "polygon"]
TOOL_KEYS = {"navigate": "n", "brush": "b", "eraser": "e", "box": "x", "polygon": "p",
             "skeleton": "k", "point": "t", "ruler": "r", "threshold": "o", "grow_cut": "g"}
TOOL_LABELS = {"navigate": "Navigate", "brush": "Brush", "eraser": "Eraser",
               "box": "Box", "polygon": "Polygon", "skeleton": "Skeleton",
               "point": "Point", "ruler": "Ruler", "threshold": "Threshold", "grow_cut": "Grow"}
#: Tools that act once when chosen (a button), rather than on the next drag.
ACTION_TOOLS = ("grow_cut",)
#: The default views. ``oblique`` (a plane at any angle) is opt-in.
VIEWS = ("axial", "coronal", "sagittal")
VALID_VIEWS = VIEWS + ("oblique",)
#: Grow-cut's default margin around the strokes, in voxels (1 to 128).
DEFAULT_GROW_MARGIN = 16
#: Label values are stored in a uint16 label map; 0 is background.
MAX_LABEL_VALUE = 65535
#: Enough for a whole-brain parcellation (aparc+aseg has about 110 labels,
#: the Destrieux variant about 190).
MAX_LABELS = 1000
PALETTE = ["#e6553a", "#3a8ee6", "#2bb673", "#e6b93a", "#a35ce6", "#e63a9b",
           "#3ad4e6", "#8bc34a"]


#: Coded concepts a DICOM SEG segment and an SR finding carry when a label's
#: config gives none: SNOMED CT 85756007 "Tissue" for both the category and
#: the type. Generic on purpose; a label that means something specific should
#: say so under ``dicom:``.
DEFAULT_DICOM_CODES = {
    "category": {"code": "85756007", "scheme": "SCT", "meaning": "Tissue"},
    "type": {"code": "85756007", "scheme": "SCT", "meaning": "Tissue"},
}
_DICOM_CODE_KEYS = ("category", "type", "anatomic_region")


def _coded(value, where: str) -> Dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be a mapping with code, scheme and meaning")
    unknown = sorted(set(value) - {"code", "scheme", "meaning"})
    if unknown:
        raise ValueError(f"{where} has unknown keys {unknown}; use code, scheme and meaning")
    out = {}
    for key, limit in (("code", 64), ("scheme", 16), ("meaning", 64)):
        text = value.get(key)
        if isinstance(text, bool) or not isinstance(text, (str, int)) or not str(text).strip():
            raise ValueError(f"{where}.{key} is required (a SNOMED CT or DCM "
                             f"code, e.g. code: '52988006', scheme: SCT, meaning: Lesion)")
        text = str(text).strip()
        if len(text) > limit or "\\" in text:
            raise ValueError(f"{where}.{key} must be at most {limit} characters "
                             f"with no backslash")
        out[key] = text
    return out


def dicom_codes(label) -> Dict[str, Dict[str, str]]:
    """The coded concepts for one label's DICOM SEG segment and SR finding.

    A label may carry::

        dicom:
          category: {code: "49755003", scheme: SCT, meaning: Morphologically Altered Structure}
          type: {code: "52988006", scheme: SCT, meaning: Lesion}
          anatomic_region: {code: "39607008", scheme: SCT, meaning: Lung}   # optional

    ``category`` and ``type`` default to DEFAULT_DICOM_CODES each.
    """
    raw = label.get("dicom") if isinstance(label, dict) else None
    name = label.get("name") if isinstance(label, dict) else label
    where = f"label '{name}' dicom"
    if raw is None:
        return {k: dict(v) for k, v in DEFAULT_DICOM_CODES.items()}
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be a mapping of category, type and anatomic_region")
    unknown = sorted(set(raw) - set(_DICOM_CODE_KEYS))
    if unknown:
        raise ValueError(f"{where} has unknown keys {unknown}; valid: {', '.join(_DICOM_CODE_KEYS)}")
    out = {k: dict(v) for k, v in DEFAULT_DICOM_CODES.items()}
    for key in _DICOM_CODE_KEYS:
        if key in raw:
            out[key] = _coded(raw[key], f"{where}.{key}")
    return out


def label_dicom_codes(scheme) -> Dict[str, Dict[str, Dict[str, str]]]:
    """``{label name: dicom_codes(label)}`` for a volume_annotation scheme."""
    out = {}
    for item in scheme.get("labels") or []:
        name = item if isinstance(item, str) else (item or {}).get("name")
        if name:
            out[str(name)] = dicom_codes(item if isinstance(item, dict) else {"name": name})
    return out


def _labels(raw) -> List[Dict[str, Any]]:
    if not raw:
        raise ValueError("volume_annotation needs at least one label")
    out = []
    for index, item in enumerate(raw):
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict) or not item.get("name"):
            raise ValueError("each volume_annotation label needs a name")
        if "dicom" in item:
            dicom_codes(item)       # raises on a malformed code
        swc_type = item.get("swc_type")
        if swc_type is not None and (not isinstance(swc_type, int) or isinstance(swc_type, bool)
                                     or not 0 <= swc_type <= 255):
            raise ValueError(f"volume_annotation label '{item['name']}': swc_type must be a "
                             f"whole number from 0 to 255 (1 soma, 2 axon, 3 basal dendrite, "
                             f"4 apical dendrite)")
        value = item.get("value")
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)
                                  or not 1 <= value <= MAX_LABEL_VALUE):
            raise ValueError(f"volume_annotation label '{item['name']}': value must be a whole "
                             f"number from 1 to {MAX_LABEL_VALUE} (0 is background)")
        out.append({"name": str(item["name"]),
                    "color": item.get("color") or PALETTE[index % len(PALETTE)],
                    "key_value": item.get("key_value"), "value": value})
    names = [label["name"] for label in out]
    if len(set(names)) != len(names):
        raise ValueError("volume_annotation label names must be unique")
    if len(out) > MAX_LABELS:
        raise ValueError(f"volume_annotation supports at most {MAX_LABELS} labels; restrict a "
                         f"label table with label_lut_values")
    given = [label["value"] for label in out if label["value"] is not None]
    repeated = sorted({v for v in given if given.count(v) > 1})
    if repeated:
        raise ValueError(f"volume_annotation label values must be unique; {repeated} "
                         f"appear more than once")
    # A label without a value takes the smallest number no other label uses,
    # in order: with no values given, label n is n, as before values existed.
    used, candidate = set(given), 1
    for label in out:
        if label["value"] is None:
            while candidate in used:
                candidate += 1
            label["value"] = candidate
            used.add(candidate)
    return out


def label_values(scheme) -> Dict[str, int]:
    """``{label name: value}``: the integer a label map stores for each label."""
    return {label["name"]: label["value"] for label in _labels(scheme.get("labels"))}


def _window_presets(raw) -> List[Dict[str, Any]]:
    out = []
    for item in raw or []:
        try:
            out.append({"name": str(item["name"]), "center": float(item["center"]),
                        "width": float(item["width"])})
        except (KeyError, TypeError, ValueError):
            raise ValueError("volume_annotation window_presets entries need name, "
                             "center and width")
        if out[-1]["width"] <= 0:
            raise ValueError("volume_annotation window_presets width must be positive")
    return out


ENGINES = ("canvas", "niivue")


def _field(value, where: str):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"volume_annotation {where} must be an item field name")
    return value.strip()


def _overlays(raw) -> List[Dict[str, str]]:
    """``[{name, field, color}]``: surfaces and tractograms an item names,
    shown over the views (display only)."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw:
        raise ValueError("volume_annotation overlays must be a list of {name, field}")
    out = []
    for n, item in enumerate(raw):
        if not isinstance(item, dict) or not item.get("name") or not item.get("field"):
            raise ValueError("each volume_annotation overlay needs a name and a field (the item "
                             "field naming a surface or tractogram file)")
        unknown = sorted(set(item) - {"name", "field", "color"})
        if unknown:
            raise ValueError(f"volume_annotation overlay '{item['name']}' has unknown keys "
                             f"{unknown}; valid: name, field, color")
        out.append({"name": str(item["name"]), "field": _field(item["field"], "overlay field"),
                    "color": str(item.get("color") or ["#facc15", "#22d3ee", "#f472b6",
                                                        "#a3e635"][n % 4])})
    if len({o["name"] for o in out}) != len(out):
        raise ValueError("volume_annotation overlay names must be unique")
    return out


def _compare(raw) -> Dict[str, str]:
    """``{name, field, transform_field}``: a second volume of the same
    patient (an earlier scan) shown beside the one being labelled."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not raw.get("field"):
        raise ValueError("volume_annotation compare needs a field (the item field naming the "
                         "volume to show beside this one)")
    unknown = sorted(set(raw) - {"name", "field", "transform_field"})
    if unknown:
        raise ValueError(f"volume_annotation compare has unknown keys {unknown}; valid: name, "
                         f"field, transform_field")
    out = {"name": str(raw.get("name") or "Comparison"),
           "field": _field(raw["field"], "compare.field")}
    if raw.get("transform_field") is not None:
        out["transform_field"] = _field(raw["transform_field"], "compare.transform_field")
    return out


def _grow_margin(raw) -> int:
    if raw is None:
        return DEFAULT_GROW_MARGIN
    if isinstance(raw, bool) or not isinstance(raw, int) or not 1 <= raw <= 128:
        raise ValueError("volume_annotation grow_cut_margin must be a whole number of voxels "
                         "from 1 to 128")
    return raw


def _flag(scheme, key: str, default: bool) -> bool:
    value = scheme.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"volume_annotation {key} must be true or false")
    return value


def _engine(raw) -> str:
    """``canvas`` (the slice views only) or ``niivue`` (adds a 3D panel)."""
    engine = raw or "canvas"
    if engine not in ENGINES:
        raise ValueError(f"volume_annotation engine must be one of {', '.join(ENGINES)}")
    return engine


def _sequences(raw, source_field: str) -> List[Dict[str, str]]:
    """``[{name, field}]``: the image sequences an item offers, the
    ``source_field`` volume first. Masks are painted on the first; the others
    must be on its grid (the viewer checks and disables any that is not)."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw:
        raise ValueError("volume_annotation sequences must be a list of {name, field}")
    out = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("name") or not item.get("field"):
            raise ValueError("each volume_annotation sequence needs a name and a field "
                             "(the item field naming that sequence's volume)")
        out.append({"name": str(item["name"]), "field": str(item["field"])})
    if source_field not in [s["field"] for s in out]:
        out.insert(0, {"name": "Primary", "field": source_field})
    names = [s["name"] for s in out]
    if len(set(names)) != len(names) or len({s["field"] for s in out}) != len(out):
        raise ValueError("volume_annotation sequence names and fields must be unique")
    return out


def generate_volume_annotation_layout(annotation_scheme: Dict[str, Any]) -> Tuple[str, list]:
    """Rendered through safe_generate_layout so a config error shows on the page."""
    return safe_generate_layout(annotation_scheme, _generate)


def viewer_config(annotation_scheme: Dict[str, Any]) -> Dict[str, Any]:
    """The configuration volume-annotation.js is started with (also used by
    the adjudication page, which starts a viewer itself)."""
    schema_name = annotation_scheme["name"]
    labels = _labels(annotation_scheme.get("labels"))

    tools = annotation_scheme.get("tools") or DEFAULT_TOOLS
    invalid = [t for t in tools if t not in VALID_TOOLS]
    if invalid:
        raise ValueError(f"Invalid volume_annotation tools {invalid}; valid: {list(VALID_TOOLS)}")
    if "navigate" not in tools:
        tools = ["navigate"] + list(tools)
    if annotation_scheme.get("_read_only"):
        tools = ["navigate"]
    views = annotation_scheme.get("views") or list(VIEWS)
    bad_views = [v for v in views if v not in VALID_VIEWS]
    if bad_views:
        raise ValueError(f"Invalid volume_annotation views {bad_views}; valid: {list(VALID_VIEWS)}")

    display_tags = [str(t) for t in annotation_scheme.get("display_tags") or []]
    allowed = [str(t) for t in annotation_scheme.get("allow_identifying_tags") or []]
    from potato.media.volumes import IDENTIFYING_TAGS
    for tag in display_tags:
        if tag in IDENTIFYING_TAGS and tag not in allowed:
            logger.warning(
                "volume_annotation '%s': display tag %s identifies a patient and is "
                "not in allow_identifying_tags, so annotators will not see it",
                schema_name, tag)

    config = {
        "schema": schema_name,
        "labels": labels,
        "tools": list(tools),
        "toolKeys": {t: TOOL_KEYS[t] for t in tools},
        "views": list(views),
        "sourceField": annotation_scheme.get("source_field", "volume"),
        "prefillField": annotation_scheme.get("prefill_rtstruct_field"),
        "prefillLabelmapField": annotation_scheme.get("prefill_labelmap_field"),
        "prefillModel": bool(annotation_scheme.get("prefill_model")),
        "defaultWindow": annotation_scheme.get("default_window"),
        "windowPresets": _window_presets(annotation_scheme.get("window_presets")),
        "brushSize": float(annotation_scheme.get("brush_size", 2.0)),
        "sequences": _sequences(annotation_scheme.get("sequences"),
                                annotation_scheme.get("source_field", "volume")),
        "readOnly": bool(annotation_scheme.get("_read_only")),
        "engine": _engine(annotation_scheme.get("engine")),
        "linkZoom": _flag(annotation_scheme, "link_zoom", True),
        "exclusive": _flag(annotation_scheme, "exclusive_labels", False),
        "growMargin": _grow_margin(annotation_scheme.get("grow_cut_margin")),
        "overlays": _overlays(annotation_scheme.get("overlays")),
        "compare": _compare(annotation_scheme.get("compare")),
        "frameField": _field(annotation_scheme.get("frame_field"), "frame_field"),
    }
    return config


def _generate(annotation_scheme: Dict[str, Any]) -> Tuple[str, list]:
    schema_name = annotation_scheme["name"]
    escaped_name = escape_html_content(schema_name)
    config = viewer_config(annotation_scheme)
    labels, tools, views = config["labels"], config["tools"], config["views"]
    layout_attrs = generate_layout_attributes(annotation_scheme)
    description = escape_html_content(annotation_scheme.get("description", ""))
    # The skeleton tool takes its node radius from the same slider.
    size_caption, size_aria = (("Size", "Brush size and skeleton node radius in voxels")
                               if "skeleton" in tools else ("Brush", "Brush size in voxels"))

    tool_buttons = "".join(
        f'<button type="button" class="tool-btn" data-tool="{t}" aria-pressed="false" '
        f'title="{TOOL_LABELS[t]} ({TOOL_KEYS[t]})">{TOOL_LABELS[t]}</button>'
        for t in tools if t not in ACTION_TOOLS)
    if "grow_cut" in tools:
        tool_buttons += ('<button type="button" class="tool-btn" data-action="grow-cut" '
                         'title="Grow the selected label from its strokes; other labels and '
                         'the edges of the region stop it (g)">Grow</button>')
    label_buttons = "".join(
        f'<span class="vol-label-item">'
        f'<button type="button" class="vol-label-btn" data-label="{escape_html_content(l["name"])}" '
        f'aria-pressed="false" style="--vol-label-color: {escape_html_content(l["color"])}">'
        f'<span class="vol-label-dot" aria-hidden="true"></span>{escape_html_content(l["name"])}'
        f'</button><button type="button" class="vol-label-eye" '
        f'data-label="{escape_html_content(l["name"])}" aria-pressed="true" '
        f'aria-label="Show {escape_html_content(l["name"])}" title="Show or hide this label">'
        f'<span aria-hidden="true">&#9673;</span></button></span>' for l in labels)
    sequences = config["sequences"]
    sequence_picker = ""
    if sequences:
        options = "".join(f'<option value="{n}">{escape_html_content(seq["name"])}</option>'
                          for n, seq in enumerate(sequences))
        sequence_picker = (f'<label class="vol-window">Sequence <select class="vol-sequence-select" '
                           f'aria-label="Image sequence">{options}</select></label>')
    def tilt_inputs(v):
        if v != "oblique":
            return ""
        return ('<div class="vol-tilts" role="group" aria-label="Oblique plane angle">'
                '<label class="vol-tilt">Tilt front-back <input type="range" class="vol-tilt-i" '
                'min="-90" max="90" step="1" value="0" aria-label="Tilt about the left-right '
                'axis, degrees"></label>'
                '<label class="vol-tilt">Tilt left-right <input type="range" class="vol-tilt-j" '
                'min="-90" max="90" step="1" value="0" aria-label="Tilt about the front-back '
                'axis, degrees"></label></div>')

    view_panels = "".join(
        f'<div class="vol-view" data-axis="{v}">'
        f'<div class="vol-view-head"><span class="vol-view-name">{v.capitalize()}</span>'
        f'<span class="vol-slice-label" data-slice-label="{v}"></span></div>'
        f'<div class="vol-stage" tabindex="0" role="application" '
        f'aria-label="{v.capitalize()} view. Scroll or use Up and Down arrows to change '
        f'slice; draw with the selected tool.">'
        f'<canvas class="vol-image"></canvas><canvas class="vol-overlay"></canvas></div>'
        f'<input type="range" class="vol-slider" data-axis="{v}" min="0" max="0" value="0" '
        f'aria-label="{v.capitalize()} {"plane position" if v == "oblique" else "slice"}">'
        f'{tilt_inputs(v)}</div>'
        for v in views)
    compare = config["compare"]
    compare_panel = ""
    if compare:
        compare_views = "".join(
            f'<div class="vol-view" data-axis="{v}" data-compare="true">'
            f'<div class="vol-view-head"><span class="vol-view-name">{v.capitalize()}</span>'
            f'<span class="vol-slice-label"></span></div>'
            f'<div class="vol-stage" tabindex="0" role="application" '
            f'aria-label="{escape_html_content(compare["name"])}, {v} view. A click moves the '
            f'other views to that point.">'
            f'<canvas class="vol-image"></canvas><canvas class="vol-overlay"></canvas></div></div>'
            for v in views if v != "oblique")
        compare_panel = (f'<section class="vol-compare" hidden aria-label="'
                         f'{escape_html_content(compare["name"])}">'
                         f'<h4 class="vol-compare-name">{escape_html_content(compare["name"])}'
                         f'<span class="vol-compare-note"></span></h4>'
                         f'<div class="vol-views vol-compare-views">{compare_views}</div></section>')
    overlay_toggles = "".join(
        f'<label class="vol-overlay-toggle" style="--vol-label-color: '
        f'{escape_html_content(o["color"])}"><input type="checkbox" class="vol-overlay-input" '
        f'data-overlay="{escape_html_content(o["name"])}" checked>'
        f'<span class="vol-label-dot" aria-hidden="true"></span>{escape_html_content(o["name"])}'
        f'</label>' for o in config["overlays"])
    frame_control = ('<label class="vol-frame" hidden>Frame <input type="range" '
                     'class="vol-frame-input" min="0" max="0" value="0" aria-label="Frame">'
                     '<span class="vol-frame-label"></span></label>')
    link_control = ('<label class="vol-link"><input type="checkbox" class="vol-link-input"'
                    f'{" checked" if config["linkZoom"] else ""}> Link zoom</label>')

    paint_toggle = ""
    if not config["readOnly"] and "brush" in tools:
        paint_toggle = ('<label class="vol-3d-paint"><input type="checkbox" class="vol-3d-paint-input"> '
                        'Paint in these planes</label>')
    niivue_panel = "" if config["engine"] != "niivue" else """
            <div class="vol-3d" data-vol-engine="niivue">
                <div class="vol-view-head"><span class="vol-view-name">3D</span>
                    <label class="vol-window">Show
                        <select class="vol-3d-mode" aria-label="3D view">
                            <option value="render">Volume rendering</option>
                            <option value="multiplanar">Three planes</option>
                        </select></label></div>
                {paint_toggle}
                <div class="vol-3d-stage"><canvas class="vol-3d-canvas"
                    aria-label="3D view of the volume and its labels; drag to rotate"></canvas></div>
                <p class="vol-3d-status" role="status" aria-live="polite"></p>
            </div>""".replace("{paint_toggle}", paint_toggle)
    read_only = config["readOnly"]
    if read_only:
        # The read-only display (instance_display type `volume`): look and
        # navigate only. No paint tools, no answer input, and not an
        # annotation form, so the page's save code never reads it.
        label_buttons = "".join(
            f'<span class="vol-label-item vol-label-key" '
            f'style="--vol-label-color: {escape_html_content(l["color"])}">'
            f'<span class="vol-label-dot" aria-hidden="true"></span>{escape_html_content(l["name"])}'
            f'<button type="button" class="vol-label-eye" data-label="{escape_html_content(l["name"])}" '
            f'aria-pressed="true" aria-label="Show {escape_html_content(l["name"])}" '
            f'title="Show or hide this label"><span aria-hidden="true">&#9673;</span></button></span>'
            for l in labels) if config.get("prefillLabelmapField") else ""
        wrapper = (f'<div class="volume-annotation-container volume-display" data-schema="{escaped_name}" '
                   f'data-read-only="true">')
        toolbar = f"""<div class="vol-toolbar" role="toolbar" aria-label="Volume viewer">
                <label class="vol-window">Window
                    <select class="vol-window-select" aria-label="Window preset"></select>
                </label>
                {sequence_picker}
                {frame_control}
                {link_control}
                <button type="button" class="tool-btn" data-action="fit"
                        title="Undo zoom and pan in every view (0)">Fit</button>
            </div>"""
        display_controls = f"""<div class="vol-display" role="group" aria-label="Overlay display">
                <label class="vol-opacity">Opacity
                    <input type="range" class="vol-opacity-input" min="0.1" max="1" step="0.05"
                           value="0.45" aria-label="Label opacity">
                </label>
                <label class="vol-outline"><input type="checkbox" class="vol-outline-input">
                    Outlines only</label>
                {overlay_toggles}
            </div>""" if (label_buttons or overlay_toggles) else ""
        answer_input = ""
        help_text = """<p class="vol-help">Scroll or <kbd>&uarr;</kbd>/<kbd>&darr;</kbd> to change
               slice. <kbd>Ctrl</kbd>+scroll or <kbd>+</kbd>/<kbd>-</kbd> zooms, a drag pans,
               <kbd>0</kbd> or Fit resets, a click moves the other views to that point.
               Right-drag adjusts the window.</p>"""
    else:
        wrapper = (f'<div class="volume-annotation-container annotation-form" data-schema="{escaped_name}" '
                   f'data-annotation-type="volume_annotation" data-schema-name="{escaped_name}" '
                   f'{layout_attrs}>')
        toolbar = f"""<div class="vol-toolbar" role="toolbar" aria-label="Volume tools">
                {tool_buttons}
                <label class="vol-brush">{size_caption}
                    <input type="range" class="vol-brush-size" min="1" max="15" step="0.5"
                           value="{config['brushSize']}" aria-label="{size_aria}">
                </label>
                <label class="vol-window">Window
                    <select class="vol-window-select" aria-label="Window preset"></select>
                </label>
                {sequence_picker}
                {frame_control}
                {link_control}
                <button type="button" class="tool-btn" data-action="fit"
                        title="Undo zoom and pan in every view (0)">Fit</button>
                <button type="button" class="tool-btn" data-action="interpolate"
                        title="Fill the slices between painted slices of the selected label (i)">
                    Interpolate</button>
                <button type="button" class="tool-btn" data-action="undo"
                        title="Undo the last edit (Ctrl+Z)">Undo</button>
            </div>"""
        display_controls = f"""<div class="vol-display" role="group" aria-label="Overlay display">
                <label class="vol-opacity">Opacity
                    <input type="range" class="vol-opacity-input" min="0.1" max="1" step="0.05"
                           value="0.45" aria-label="Label opacity">
                </label>
                <label class="vol-outline"><input type="checkbox" class="vol-outline-input">
                    Outlines only</label>
                {overlay_toggles}
                <label class="vol-limit"><input type="checkbox" class="vol-limit-input">
                    Brush only on intensities from</label>
                <input type="number" class="vol-limit-low" step="any" aria-label="Lowest intensity the brush paints">
                <span aria-hidden="true">to</span>
                <input type="number" class="vol-limit-high" step="any" aria-label="Highest intensity the brush paints">
            </div>"""
        answer_input = (f'<input type="hidden" name="{escaped_name}" id="input-{escaped_name}" '
                        f'class="annotation-data-input" value="">')
        help_text = """<p class="vol-help">Scroll or <kbd>&uarr;</kbd>/<kbd>&darr;</kbd> to change slice.
               <kbd>Ctrl</kbd>+scroll or <kbd>+</kbd>/<kbd>-</kbd> zooms, middle-drag (or a
               drag in Navigate mode) pans, <kbd>0</kbd> or Fit resets.
               Right-drag on an image adjusts the window. In Navigate mode a click moves the
               other views to that point. Polygon: click points, double-click or <kbd>Enter</kbd>
               to close, <kbd>Esc</kbd> to cancel.</p>"""

    html = f"""
    {wrapper}
        <fieldset>
            {"" if read_only else f"<legend>{description}</legend>"}
            {toolbar}
            <div class="vol-labels" role="group" aria-label="Labels">{label_buttons}</div>
            {display_controls}
            <div class="vol-views">{view_panels}</div>
            {compare_panel}
            {niivue_panel}
            <dl class="vol-tags" hidden></dl>
            <ul class="vol-shapes" aria-label="Boxes and polygons"></ul>
            <p class="vol-readout" aria-live="off"></p>
            <p class="vol-status" role="status" aria-live="polite"></p>
            {help_text}
            {answer_input}
        </fieldset>
    </div>
    <script>
        (function() {{
            function initWhenReady() {{
                if (typeof VolumeAnnotationManager === 'undefined') {{
                    setTimeout(initWhenReady, 100);
                    return;
                }}
                var container = document.querySelector(
                    '.volume-annotation-container[data-schema="{escaped_name}"]');
                if (!container || container.annotationManager) return;
                var manager = new VolumeAnnotationManager(container,
                    'input-{escaped_name}', {json.dumps(config)});
                container.annotationManager = manager;
                manager.init().catch(function (err) {{
                    var status = container.querySelector('.vol-status');
                    if (status) {{
                        status.textContent = 'Volume viewer failed to start: ' + err.message;
                        status.setAttribute('data-kind', 'error');
                    }}
                    console.error('[volume] init failed', err);
                }});
            }}
            if (document.readyState === 'loading') {{
                document.addEventListener('DOMContentLoaded', initWhenReady);
            }} else {{
                initWhenReady();
            }}
        }})();
    </script>
    """

    if read_only:
        return html, []
    keybindings = [{"key": TOOL_KEYS[t], "description": TOOL_LABELS[t]} for t in tools]
    if "grow_cut" in tools:
        keybindings.append({"key": TOOL_KEYS["grow_cut"],
                            "description": "Grow the selected label from its strokes"})
    keybindings = [k for k in keybindings if not (k["key"] == TOOL_KEYS["grow_cut"]
                                                  and k["description"] == TOOL_LABELS["grow_cut"])]
    keybindings += [{"key": "Up / Down", "description": "Next / previous slice"},
                    {"key": "i", "description": "Interpolate the selected label"},
                    {"key": "Ctrl+Z", "description": "Undo"}]
    for label in labels:
        if label.get("key_value"):
            keybindings.append({"key": str(label["key_value"]),
                                "description": f"Select {label['name']}"})
    return html, keybindings
