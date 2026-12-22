"""
Spatial (3D) Annotation Layout

Annotates a point cloud with oriented 3D boxes, points, polylines, and
per-point segments. Rendered by ``potato/static/pointcloud/pc-viewer.js`` over
three.js.

## What is shared with image annotation, and what is not

**Shared on purpose:** the ``.label-btn`` / ``data-label`` / ``data-color``
convention. That is the exact markup ``label-visibility.js`` keys on, so
hide-by-class works here with no new wiring — the third modality to inherit it
after image and video. The hidden ``.annotation-data-input`` is the same too,
so the four save/restore functions in ``annotation.js`` need no special case.

**Deliberately not shared:** the coordinate contract. A cuboid is in metres in a
sensor frame with an orientation; there is no image to normalize against. See
``potato/export/spatial_utils.py`` for the full reasoning and the client shape.

## Tool names are the annotation types

``VALID_SPATIAL_TOOLS`` is ``SPATIAL_TYPES`` from the contract module, not a
second list that happens to agree with it. ``VALID_TOOLS`` for 2D was defined in
two places and drifted; there is no reason to make that mistake twice.
"""

import json
import logging
import math

from potato.export.spatial_utils import SPATIAL_TYPES

from potato.server_utils.i18n import ui_text

from .identifier_utils import escape_html_content, safe_generate_layout, generate_layout_attributes
from .image_annotation import DEFAULT_COLORS, _process_labels

logger = logging.getLogger(__name__)

#: The tools a spatial schema may enable. Same names as the stored annotation
#: types, and the same object — see the module docstring.
VALID_SPATIAL_TOOLS = SPATIAL_TYPES

#: Keyboard shortcuts. Chosen not to collide with the viewer's own navigation
#: (which uses the mouse) or with the shared `h` / `Shift+H` class-visibility
#: keys that label-visibility.js binds.
TOOL_KEYS = {
    "cuboid_3d": "c",
    "point_3d": "k",
    "polyline_3d": "n",
    "segment_3d": "g",
}

#: Keys pc-viewer.js `_bindKeys` handles before the class keys, with when it
#: does (None for always). A class bound to one of these loses the key then.
#: The viewer compares `event.key` exactly, so both cases of a letter count.
VIEWER_KEYS = {
    ",": None, ".": None, "h": None, "H": None,
    **dict.fromkeys(["q", "Q", "e", "E", "Delete", "Backspace", "Escape"],
                    "an annotation is selected"),
    **dict.fromkeys(["[", "]"], "the scan is a sequence"),
    **dict.fromkeys(["f", "F"], "an annotation in a sequence is selected"),
}
PAINT_KEYS = dict.fromkeys(["-", "_", "=", "+"], "the paint tool is armed")


def page_keys(annotation_scheme):
    """
    The keys pc-viewer.js handles anywhere on the page, at least while its
    condition in VIEWER_KEYS or PAINT_KEYS holds.
    """
    tools = annotation_scheme.get("tools") or []
    keys = [TOOL_KEYS[t] for t in tools if t in TOOL_KEYS] + list(VIEWER_KEYS)
    if "segment_3d" in tools:
        keys += list(PAINT_KEYS)
    return keys

TOOL_LABELS = {
    "cuboid_3d": ("3D box", "▧"),
    "point_3d": ("Point", "⬤"),
    "polyline_3d": ("Polyline", "⤳"),
    "segment_3d": ("Paint points", "▦"),
}

#: How a cloud is coloured when no per-point RGB is present.
VALID_COLOR_MODES = ("height", "intensity", "rgb", "uniform")

# What the attribute panel's hint calls the thing to select. The page renders
# it and pc-viewer.js reads it from the config each time it redraws the panel,
# so the hint does not change wording on the first selection.
ATTRIBUTE_NOUN = "box or point"

#: Brush radius for painting points, in screen pixels. The bounds match
#: BRUSH_MIN / BRUSH_MAX in pc-viewer.js.
DEFAULT_BRUSH_SIZE = 10
BRUSH_SIZE_RANGE = (2, 80)


def _check_texts():
    """The track-check strings in the configured ``ui_language``."""
    keys = ("running", "none", "failed", "item", "dim_length", "dim_width", "dim_height",
            "size_drift", "heading_flip", "jump", "fragment", "empty_box")
    return {k: ui_text("pc_check_" + k) for k in keys}


def generate_spatial_annotation_layout(annotation_scheme):
    """
    Generate HTML for a point cloud annotation interface.

    Args:
        annotation_scheme (dict): Configuration including:
            - name: Schema identifier
            - description: Display description
            - tools: Which of cuboid_3d / point_3d / polyline_3d / segment_3d
            - labels: Label definitions (strings or {name, color, key_value})
            - source_field: Item field holding the cloud path
              (default: "point_cloud")
            - calibration_field: Item field holding camera calibration, which
              turns on the 2D verification panels (default: "calibration")
            - pose_field: Item field holding a sequence's per-frame ego poses
              (also read from ``poses`` beside ``frames`` in the cloud field);
              with poses, frames are shown and annotated in world coordinates
            - accumulate_frames: With poses, also show this many earlier
              frames' points, dimmed (0 to 20; default 0)
            - color_mode: height | intensity | rgb | uniform
            - point_size: Rendered point size in pixels (default 1.5)
            - lod: Load the cloud as an octree, densifying where the camera
              looks (default true, or false when segment_3d is among the
              tools). Set false to fall back to one uniformly decimated buffer
              capped at ``max_points``.
            - brush_size: Starting brush radius for painting points, in screen
              pixels (default 10, 2 to 80); the annotator can change it
            - max_points: Decimation cap, used only when ``lod: false``
            - point_budget: Points held in memory at once under LOD
            - min_screen_size: Projected pixels below which a node is not
              fetched — lower means more detail and more requests
            - max_loaded_nodes: Cache size before least-recently-visible
              nodes are evicted
            - mpr: Show the three orthographic slab views (default: on when
              cuboid_3d is among the tools)
            - slab_thickness: Metres of depth each slab shows (default 2.0)
            - default_box_height: Height a new box starts at, in metres
              (default 1.7 — roughly a person, and a sane default for traffic)
            - fit_box_height: Snap a new box's vertical extent to the points
              inside its footprint (default true)
            - min_annotations / max_annotations

    Returns:
        tuple: (html_string, key_bindings)
    """
    return safe_generate_layout(annotation_scheme, _generate_internal)


def _generate_internal(annotation_scheme):
    # The grid reads data-grid-columns; without this the scheme's
    # `layout:` block is silently discarded and it renders at one column.
    layout_attrs = generate_layout_attributes(annotation_scheme)
    schema_name = annotation_scheme.get("name", "spatial_annotation")
    logger.debug("Generating spatial annotation layout for schema: %s",
                 schema_name)

    if "labels" not in annotation_scheme:
        raise ValueError(f"Missing labels in schema: {schema_name}")
    if "tools" not in annotation_scheme:
        raise ValueError(f"Missing tools in schema: {schema_name}")

    tools = annotation_scheme["tools"]
    if not isinstance(tools, list) or not tools:
        raise ValueError(f"tools must be a non-empty list in schema: {schema_name}")

    invalid = [t for t in tools if t not in VALID_SPATIAL_TOOLS]
    if invalid:
        raise ValueError(
            f"Invalid tools: {invalid}. Valid tools are: "
            f"{list(VALID_SPATIAL_TOOLS)}")

    color_mode = annotation_scheme.get("color_mode", "height")
    if color_mode not in VALID_COLOR_MODES:
        raise ValueError(
            f"color_mode must be one of {list(VALID_COLOR_MODES)}, "
            f"got '{color_mode}'")

    labels = _process_labels(annotation_scheme["labels"])
    escaped_name = escape_html_content(schema_name)
    paints = "segment_3d" in tools
    brush_size = _brush_size(annotation_scheme.get("brush_size"), schema_name)

    # Per-object attributes (occlusion, truncation, ...) on cuboids and points.
    from .object_attributes import normalize_attributes, panel_html
    attributes = normalize_attributes(
        annotation_scheme.get("attributes"), [label["name"] for label in labels],
        f"annotation_schemes[{schema_name}]", keyframes=True)
    description = escape_html_content(annotation_scheme.get("description", ""))

    config = {
        "schema": schema_name,
        "tools": tools,
        "toolKeys": {t: TOOL_KEYS[t] for t in tools},
        "labels": labels,
        "sourceField": annotation_scheme.get("source_field", "point_cloud"),
        "calibrationField": annotation_scheme.get("calibration_field",
                                                  "calibration"),
        # A sequence's per-frame ego poses: `poses` beside `frames` in the
        # cloud field, or this item field (potato/media/poses.py).
        "poseField": annotation_scheme.get("pose_field"),
        "accumulateFrames": _accumulate_frames(annotation_scheme.get("accumulate_frames")),
        # The "Check tracks" panel's strings, in the page's language
        # (potato/spatial_checks.py findings fill the placeholders).
        "checkTexts": _check_texts(),
        "colorMode": color_mode,
        "pointSize": float(annotation_scheme.get("point_size", 1.5)),
        "maxPoints": annotation_scheme.get("max_points"),
        # Level of detail is on by default, and a cloud too small to subdivide
        # yields a single root node the viewer loads exactly as it loads a
        # non-LOD cloud. There is deliberately no size threshold: one path that
        # degenerates correctly beats two that have to agree with each other.
        #
        # Painting is the exception. A stroke labels the points on screen, and
        # under LOD the points not loaded at the current zoom are not on
        # screen, so a scan painted "completely" would still have gaps. A
        # painting scheme loads the whole cloud unless it asks for LOD.
        "lod": annotation_scheme.get("lod", not paints) is not False,
        "pointBudget": annotation_scheme.get("point_budget"),
        "minScreenSize": annotation_scheme.get("min_screen_size"),
        "maxLoadedNodes": annotation_scheme.get("max_loaded_nodes"),
        # Orthographic slab views. On by default when boxes are being drawn,
        # off when they are not — a project placing only points has nothing to
        # resize in a slab and the panels would be three empty rectangles.
        "mpr": annotation_scheme.get(
            "mpr", "cuboid_3d" in tools) is not False,
        "slabThickness": float(annotation_scheme.get("slab_thickness", 2.0)),
        "defaultBoxHeight": float(
            annotation_scheme.get("default_box_height", 1.7)),
        "fitBoxHeight": annotation_scheme.get("fit_box_height", True),
        "minAnnotations": annotation_scheme.get("min_annotations", 0),
        "maxAnnotations": annotation_scheme.get("max_annotations"),
        "attributes": attributes,
        "attributeNoun": ATTRIBUTE_NOUN,
        "brushSize": brush_size,
    }

    # Inside a <script>: "</script>" in a label or a translated string would
    # end it early, and "<!--" would stop the real end tag from ending it.
    # Every "<" is written as "\u003c", which JavaScript reads the same.
    config_json = json.dumps(config).replace("<", "\\u003c")
    html = f"""
    <div class="pointcloud-annotation-container annotation-form" data-schema="{escaped_name}" data-annotation-type="spatial_annotation" data-schema-name="{escaped_name}" {layout_attrs}>
        <fieldset>
            <legend>{description}</legend>

            <div class="pc-toolbar" role="toolbar"
                 aria-label="Point cloud annotation tools">
                {_tool_buttons(tools)}
            </div>

            <div class="pc-labels" role="group" aria-label="Annotation classes">
                {_label_buttons(labels)}
            </div>
            {_paint_controls(brush_size) if paints else ""}

            <div class="pc-viewport">
                <canvas id="pc-canvas-{escaped_name}" class="pc-canvas"
                        role="application" tabindex="0"
                        aria-label="Point cloud viewer. Drag to orbit, right-drag
                                    to pan, scroll to zoom. Use the tool buttons
                                    above, or their keyboard shortcuts, to
                                    annotate. Comma and period step through
                                    existing annotations; q and e rotate the
                                    selected box."></canvas>
                <!-- The viewer reports what it is showing here. A decimated
                     cloud presented without saying so is a cloud the annotator
                     believes is complete.

                     NOT a live region: level-of-detail loading rewrites this
                     line roughly every 120 ms while the camera moves, and an
                     aria-live element that changes eight times a second is a
                     screen reader that never stops talking. Discrete events go
                     to .pc-announce below instead. -->
                <p class="pc-status" id="pc-status-{escaped_name}"></p>
            </div>

            <!-- Shown by pc-viewer.js when the item's cloud field holds a list
                 of frames (a sequence). Boxes are stored at keyframes; the
                 frames between show them interpolated. -->
            <div class="pc-frames" role="group" aria-label="Sequence frames" hidden>
                <button type="button" class="tool-btn" data-frame-step="-1"
                        title="Previous frame ([)">&#8249; Prev</button>
                <input type="range" class="pc-frame-slider" min="0" max="0" value="0"
                       aria-label="Frame">
                <button type="button" class="tool-btn" data-frame-step="1"
                        title="Next frame (])">Next &#8250;</button>
                <span class="pc-frame-label" aria-live="polite">Frame 1 of 1</span>
                <button type="button" class="tool-btn" data-frame-action="copy-forward"
                        title="Copy the selected object to the next frame (f)">Copy to next frame</button>
                <button type="button" class="tool-btn" data-frame-action="delete-track"
                        title="Delete every keyframe of the selected object's track">Delete track</button>
                <button type="button" class="tool-btn" data-frame-action="check-tracks"
                        aria-controls="pc-checks-{escaped_name}">{escape_html_content(ui_text("pc_check_button"))}</button>
            </div>
            <!-- Findings of the automatic track checks; each one jumps to its
                 frame and selects its track. -->
            <div class="pc-checks" id="pc-checks-{escaped_name}" hidden>
                <p class="pc-checks-status" role="status" aria-live="polite"></p>
                <ul class="pc-checks-list"></ul>
            </div>

            <!-- Everything a screen reader needs to hear: errors, warnings,
                 and the result of any keyboard edit. The canvases are pixels,
                 so an edit that only redraws them is otherwise silent. -->
            <p class="pc-announce" id="pc-announce-{escaped_name}"
               role="status" aria-live="polite"></p>

            <!-- Orthographic slab views. A perspective projection compresses
                 the extent along the view axis, so boxes placed by eye come
                 out systematically short in depth and the error is invisible
                 from the camera that drew them. In a slab a metre is a metre
                 in both screen directions. -->
            <!-- Described once and referenced by all three panels rather than
                 repeated in each aria-label: the keys are identical, and a
                 screen reader reading the same paragraph three times as you
                 tab across is worse than not describing them at all.

                 Outside .pc-mpr because the viewer clears that container's
                 innerHTML when it builds the panels.

                 Visible rather than screen-reader-only: a sighted keyboard
                 user needs these keys just as much, and the modifier semantics
                 (shift grows, alt shrinks) are not guessable from the pointer
                 affordances. It hides itself when no panel is rendered. -->
            <div class="pc-mpr" data-schema="{escaped_name}"
                 role="group" aria-label="Orthographic slab views"></div>
            <p class="pc-mpr-help" id="pc-mpr-help-{escaped_name}">
                Arrow keys move the selected box within the focused plane.
                <kbd>Shift</kbd> + arrow moves the face on that side outward,
                <kbd>Alt</kbd> + arrow moves it inward.
                <kbd>[</kbd> and <kbd>]</kbd> change the slab thickness.
            </p>

            <!-- Camera verification panels, filled in only when the item
                 carries calibration. A box placed on a few dozen lidar returns
                 is close to a guess; the same box drawn on the photograph that
                 saw the object is checkable at a glance. -->
            <div class="pc-cameras" data-schema="{escaped_name}"
                 role="group" aria-label="Camera verification views"></div>
            {panel_html(escaped_name, attributes, ATTRIBUTE_NOUN)}

            <input type="hidden"
                   name="{escaped_name}"
                   id="input-{escaped_name}"
                   class="annotation-data-input"
                   value="">
        </fieldset>
    </div>

    <script>
        (function() {{
            function initWhenReady() {{
                if (typeof PointCloudAnnotationManager === 'undefined') {{
                    setTimeout(initWhenReady, 100);
                    return;
                }}
                var container = document.querySelector(
                    '.pointcloud-annotation-container[data-schema="{escaped_name}"]');
                if (!container || container.annotationManager) return;

                var manager = new PointCloudAnnotationManager(
                    'pc-canvas-{escaped_name}',
                    'input-{escaped_name}',
                    {config_json});
                container.annotationManager = manager;
                try {{
                    manager.init();
                }} catch (err) {{
                    // The manager is attached BEFORE init so a re-entrant call
                    // cannot build a second one -- which means a throw inside
                    // init leaves a half-built manager that every readiness
                    // check still accepts. Surfacing it here turns a viewer
                    // that is silently dead into one that says why; a missing
                    // sibling module cost an afternoon before this existed.
                    var status = document.getElementById(
                        'pc-status-{escaped_name}');
                    if (status) {{
                        status.textContent =
                            '3D viewer failed to start: ' + err.message;
                        // data-kind, not a class: that is what pc-viewer.css
                        // styles, in both the light and dark treatments.
                        status.setAttribute('data-kind', 'error');
                    }}
                    console.error('[pointcloud] init failed', err);
                }}
            }}
            if (document.readyState === 'loading') {{
                document.addEventListener('DOMContentLoaded', initWhenReady);
            }} else {{
                initWhenReady();
            }}
        }})();
    </script>
    """

    return html, _keybindings(labels, tools, schema_name)


def _accumulate_frames(value):
    """``accumulate_frames`` as 0-20 (the config check refuses anything else;
    this keeps a page rendering when a config skipped it)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, min(20, value))


def _brush_size(value, schema_name):
    """``brush_size`` as a whole number of pixels, clamped to the range."""
    if value is None:
        return DEFAULT_BRUSH_SIZE
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value)):
        raise ValueError(
            f"brush_size must be a number of pixels in schema: {schema_name}, "
            f"got {value!r}")
    lo, hi = BRUSH_SIZE_RANGE
    size = int(round(value))
    if not lo <= size <= hi:
        logger.warning(
            "Schema '%s': brush_size %s is outside %d-%d px; using %d.",
            schema_name, value, lo, hi, min(hi, max(lo, size)))
    return min(hi, max(lo, size))


def _paint_controls(brush_size):
    """
    Brush, lasso, erase and brush size, shown by the viewer while the paint
    tool is armed. Rendered only for a scheme that paints, so a box-only
    project has no hidden controls for a screen reader to find.
    """
    lo, hi = BRUSH_SIZE_RANGE
    return f"""
            <div class="pc-paint" role="group" aria-label="Paint points" hidden>
                <button type="button" class="tool-btn" data-paint-mode="brush"
                        aria-pressed="true"
                        title="Paint every point under the circle">Brush</button>
                <button type="button" class="tool-btn" data-paint-mode="lasso"
                        aria-pressed="false"
                        title="Draw around points to paint them">Lasso</button>
                <button type="button" class="tool-btn" data-paint-erase
                        aria-pressed="false"
                        title="Unlabel points instead of painting them (or hold Shift while dragging)">Erase</button>
                <label class="pc-brush-size">Brush size
                    <input type="range" class="pc-brush-slider" min="{lo}" max="{hi}"
                           step="1" value="{brush_size}">
                    <output class="pc-brush-value">{brush_size} px</output>
                </label>
            </div>"""


def _tool_buttons(tools):
    out = []
    for tool in tools:
        label, icon = TOOL_LABELS[tool]
        key = TOOL_KEYS[tool]
        out.append(
            f'<button type="button" class="tool-btn" data-tool="{tool}" '
            f'aria-pressed="false" title="{label} ({key})">'
            f'<span aria-hidden="true">{icon}</span> {label}</button>')
    return "\n".join(out)


def _label_buttons(labels):
    """
    The same markup image and video annotation render.

    Not a coincidence and not worth "improving": ``label-visibility.js`` is
    gated on the ``label-btn`` marker, so matching it is what gives this schema
    per-class show/hide for free.
    """
    out = []
    for label in labels:
        name = escape_html_content(label["name"])
        color = label["color"]
        key_hint = f' ({label["key_value"]})' if _has_key(label) else ""
        out.append(
            f'<button type="button" class="label-btn" data-label="{name}" '
            f'data-color="{color}" aria-pressed="false" '
            f'title="{name}{key_hint}" style="--label-color: {color};">'
            f'<span class="label-color-dot" aria-hidden="true" '
            f'style="background-color: {color};"></span>{name}</button>')
    return "\n".join(out)


def _has_key(label):
    """A YAML ``key_value: 0`` is an int, so truthiness would drop the 0 key."""
    return label.get("key_value") not in (None, "")


def _keybindings(labels, tools, schema_name):
    """
    Shortcuts, with tool keys taking precedence over label keys.

    A label whose ``key_value`` collides with a tool key or one of
    ``VIEWER_KEYS`` is still rendered and the collision is logged; its key does
    nothing in the viewer, or nothing while the viewer's condition holds. The
    project convention is to warn and continue rather than silently drop one
    binding, because a dropped shortcut is discovered by an annotator mid-task.
    """
    bindings = []
    taken = dict(VIEWER_KEYS)
    if "segment_3d" in tools:
        taken.update(PAINT_KEYS)
    for tool in tools:
        key = TOOL_KEYS[tool]
        taken[key] = None
        bindings.append({"key": key, "description": TOOL_LABELS[tool][0]})
    bindings.append({"key": "h / Shift+H", "description": "Hide the armed class / show only it"})

    by_label = {}
    for label in labels:
        if not _has_key(label):
            continue
        key = str(label["key_value"])
        if key in by_label:
            logger.warning(
                "Schema '%s': labels '%s' and '%s' both use key '%s'. The "
                "first keeps it; click the class button for the other.",
                schema_name, by_label[key], label["name"], key)
        elif key in taken:
            when = taken[key]
            logger.warning(
                "Schema '%s': label '%s' uses key '%s', which is already a "
                "viewer shortcut. The viewer keeps the key%s; click the class "
                "button instead.", schema_name, label["name"], key,
                f" while {when}" if when else "")
            if when:                        # the class has it the rest of the time
                by_label[key] = label["name"]
        else:
            by_label[key] = label["name"]
        bindings.append({"key": key, "description": f'Select {label["name"]}'})

    # Published so they appear in the instructions panel with everything else.
    # Selection cycling in particular is not discoverable — nothing on screen
    # suggests the annotations form an ordered list you can step through — and
    # it is the only route to an existing box without a mouse.
    bindings.append({"key": ", / .", "description": "Previous / next annotation"})
    bindings.append({"key": "q / e", "description": "Rotate selected box"})
    if "segment_3d" in tools:
        bindings.append({"key": "Shift + drag", "description": "Erase painted points"})
        bindings.append({"key": "Alt + drag", "description": "Orbit while painting"})
        bindings.append({"key": "- / =", "description": "Smaller / larger brush"})

    return bindings
