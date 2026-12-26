"""
Video Annotation Layout

Generates a form interface for video annotation with:
- Temporal segment marking (like audio annotation)
- Frame-level classification
- Keyframe annotation
- Object tracking across frames (basic support)

Uses Peaks.js for timeline visualization with synchronized video playback.

Features:
- Waveform/timeline visualization from video's audio track
- Video preview panel with frame counter
- Segment creation and labeling
- Frame-by-frame stepping (,/. keys)
- Multiple playback speeds (0.1x to 2.0x)
- Keyframe marking (K key)
"""

import logging
import math
import unicodedata
import json
from typing import List, Dict, Tuple, Any
from .identifier_utils import (
    safe_generate_layout,
    escape_html_content,
    generate_validation_attribute,
    generate_layout_attributes,
)

logger = logging.getLogger(__name__)

# Default colors for segment/frame labels
DEFAULT_COLORS = [
    "#4ECDC4",  # Teal
    "#FF6B6B",  # Red
    "#45B7D1",  # Blue
    "#96CEB4",  # Green
    "#FFEAA7",  # Yellow
    "#DDA0DD",  # Plum
    "#95A5A6",  # Gray
    "#F39C12",  # Orange
    "#9B59B6",  # Purple
    "#3498DB",  # Light Blue
]

# Valid annotation modes
VALID_MODES = ["segment", "frame", "keyframe", "tracking", "combined"]
# The cases tracking-interpolation.js switches on.
TRACKING_INTERPOLATIONS = ("linear", "cubic", "constant")

#: Single-character keys video-annotation.js takes on `document`, in every mode.
#: A label shortcut elsewhere on the page that uses one of them never fires.
VIEWER_KEYS = {
    " ": "play/pause", ",": "previous frame", ".": "next frame",
    "[": "selection start", "]": "selection end", "k": "mark keyframe",
    "c": "classify frame", "+": "zoom in", "=": "zoom in", "-": "zoom out",
    "0": "zoom to fit",
}
#: Added by tracking-ui.js in tracking and combined mode.
TRACKING_KEYS = {"t": "new track", "<": "previous keyframe", ">": "next keyframe"}


#: Shapes a tracking-mode scheme can draw (`tracking_options.tools`).
TRACKING_TOOLS = ("bbox", "rotated_bbox", "point")
#: Added by tracking-ui.js when rotated boxes are drawn: turn the selected box.
ROTATION_KEYS = {"q": "turn 5 degrees left (Shift: 1)",
                 "e": "turn 5 degrees right (Shift: 1)"}
#: Modes whose frame classifications or keyframes can carry a clicked point.
POINT_MARK_MODES = ("frame", "keyframe", "combined")
#: Modes that make segments, which the speech lane and the fit check work on.
SEGMENT_MODES = ("segment", "combined")
DEFAULT_POINT_FADE_FRAMES = 5
DEFAULT_WORDS_PER_SECOND = 2.5


def _scheme_name_of(sub_scheme: Any, index: int) -> str:
    """The name segment-questions.js keys `segment.annotations` by."""
    from .segment_questions import segment_scheme_names
    names = segment_scheme_names([sub_scheme])
    return names[0] if names else f"segment_question_{index}"


def point_and_fit_options(annotation_scheme: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the point, speech-lane and description-fit keys.

    Returns ``{point_marks, point_fade_frames, tracking_tools,
    speech_activity_key, description_fit}`` with defaults filled in, or raises
    ValueError naming the key. Shared by the generator and the config
    validator so the two cannot disagree about what a config means.
    """
    name = annotation_scheme.get("name", "video_annotation")
    where = f"annotation_schemes[{name}]"
    mode = annotation_scheme.get("mode", "segment")

    point_marks = annotation_scheme.get("point_marks", False)
    if not isinstance(point_marks, bool):
        raise ValueError(f"{where}.point_marks must be true or false (got {point_marks!r})")
    if point_marks and mode not in POINT_MARK_MODES:
        raise ValueError(
            f"{where}.point_marks needs mode frame, keyframe or combined (got {mode!r}); "
            f"in tracking mode, add point to tracking_options.tools instead")

    tracking_options = annotation_scheme.get("tracking_options") or {}
    tools = tracking_options.get("tools", ["bbox"]) if isinstance(tracking_options, dict) \
        else ["bbox"]
    if isinstance(tools, str):
        tools = [tools]
    if (not isinstance(tools, list) or not tools
            or any(t not in TRACKING_TOOLS for t in tools)):
        raise ValueError(
            f"{where}.tracking_options.tools must be a non-empty list drawn from "
            f"{list(TRACKING_TOOLS)} (got {tools!r})")
    tools = list(dict.fromkeys(tools))
    if "point" in tools and mode not in ("tracking", "combined"):
        raise ValueError(
            f"{where}.tracking_options.tools: point tracks need mode tracking or combined "
            f"(got {mode!r}); for points on single frames use point_marks")

    fade = annotation_scheme.get("point_fade_frames", DEFAULT_POINT_FADE_FRAMES)
    if isinstance(fade, bool) or not isinstance(fade, int) or fade < 0:
        raise ValueError(
            f"{where}.point_fade_frames must be a whole number of frames, 0 or more "
            f"(got {fade!r})")

    speech_key = annotation_scheme.get("speech_activity_key")
    if speech_key is not None:
        if not isinstance(speech_key, str) or not speech_key.strip():
            raise ValueError(f"{where}.speech_activity_key must name an item field")
        if mode not in SEGMENT_MODES:
            raise ValueError(
                f"{where}.speech_activity_key needs mode segment or combined (got {mode!r}): "
                f"the lane is for placing segments")
        speech_key = speech_key.strip()

    fit = annotation_scheme.get("description_fit")
    if fit is not None:
        if not isinstance(fit, dict):
            raise ValueError(f"{where}.description_fit must be a mapping")
        unknown = set(fit) - {"scheme", "words_per_second", "block_on_overflow"}
        if unknown:
            raise ValueError(
                f"{where}.description_fit: unknown key(s) {sorted(unknown)}; expected "
                f"scheme, words_per_second and block_on_overflow")
        if mode not in SEGMENT_MODES:
            raise ValueError(
                f"{where}.description_fit needs mode segment or combined (got {mode!r})")
        sub_names = [_scheme_name_of(s, i) for i, s in
                     enumerate(annotation_scheme.get("segment_schemes") or [])
                     if isinstance(s, dict)]
        target = fit.get("scheme")
        if not isinstance(target, str) or target not in sub_names:
            raise ValueError(
                f"{where}.description_fit.scheme must name one of this scheme's "
                f"segment_schemes {sub_names} (got {target!r})")
        target_type = next(s.get("annotation_type") for i, s in
                           enumerate(annotation_scheme["segment_schemes"])
                           if isinstance(s, dict) and _scheme_name_of(s, i) == target)
        if target_type != "text":
            raise ValueError(
                f"{where}.description_fit.scheme {target!r} is a {target_type!r} question; "
                f"the fit check counts the words of a text question")
        wps = fit.get("words_per_second", DEFAULT_WORDS_PER_SECOND)
        if isinstance(wps, bool) or not isinstance(wps, (int, float)) or not wps > 0:
            raise ValueError(
                f"{where}.description_fit.words_per_second must be a positive number "
                f"(got {wps!r})")
        block = fit.get("block_on_overflow", False)
        if not isinstance(block, bool):
            raise ValueError(
                f"{where}.description_fit.block_on_overflow must be true or false")
        # The page checks a widget's own shortfall (data-incomplete-reason)
        # only on a required question, as it does for min_segments. Without
        # it the flag would be accepted and block nothing.
        if block and "required" not in generate_validation_attribute(annotation_scheme):
            raise ValueError(
                f"{where}.description_fit.block_on_overflow needs "
                f"label_requirement: {{required: true}} on the scheme: only a required "
                f"question is checked before Next")
        fit = {"scheme": target, "words_per_second": float(wps), "block_on_overflow": block}

    return {
        "point_marks": point_marks,
        "point_fade_frames": fade,
        "tracking_tools": tools,
        "speech_activity_key": speech_key,
        "description_fit": fit,
    }


# A Chinese or Japanese character is about half a spoken English word at
# reading pace (some 4 to 5 characters a second against 2.5 words); a Thai,
# Lao, Khmer or Burmese letter about a third. The table is
# unicode_names.UNSPACED_RANGES. Approximate by design: words_per_second is
# the setting to tune.
from potato.server_utils.unicode_names import unspaced_weight as _unspaced_weight  # noqa: E402


def spoken_words(text: str) -> float:
    """How many English-word equivalents ``text`` takes to say.

    Each whitespace-separated token is a word, as before, unless it holds
    letters of a script written without spaces (Chinese, Japanese, Thai, Lao,
    Khmer, Burmese): those count by ``unicode_names.UNSPACED_RANGES``, plus one word for
    any other letters or digits in the token ("iPhone手机" is 1 + 2 x 0.5).
    Combining marks (Thai vowel and tone marks) do not count. A Chinese
    sentence used to be one word. video-annotation.js ``spokenWords`` is the
    same count."""
    total = 0.0
    for token in str(text or "").split():
        weighted = sum(_unspaced_weight(ch) for ch in token
                       if unicodedata.category(ch)[0] == "L")
        if not weighted:
            total += 1
            continue
        other = any(not _unspaced_weight(ch) and unicodedata.category(ch)[0] in "LN"
                    for ch in token)
        total += weighted + (1 if other else 0)
    return total


def description_fit(text: str, duration: float, words_per_second: float) -> Dict[str, Any]:
    """How long a description takes to say, against the gap it has to fit.

    The same sum video-annotation.js shows in each segment header, here so a
    reader of the saved answer (an export, a check script) gets the number the
    annotator saw. ``words`` is :func:`spoken_words`, rounded half up as the
    page rounds it; the speaking time uses the unrounded count.
    """
    spoken = spoken_words(text)
    words = math.floor(spoken + 0.5)
    speaking = spoken / words_per_second if words_per_second > 0 else 0.0
    duration = max(0.0, float(duration or 0.0))
    return {"words": words, "speaking_seconds": speaking, "segment_seconds": duration,
            "overflow_seconds": max(0.0, speaking - duration),
            "fits": speaking <= duration}


def page_keys(annotation_scheme: Dict[str, Any]) -> List[str]:
    """The keys this scheme's player handles anywhere on the page."""
    keys = list(VIEWER_KEYS)
    if annotation_scheme.get("mode", "segment") in ("tracking", "combined"):
        keys += list(TRACKING_KEYS)
        options = annotation_scheme.get("tracking_options")
        tools = options.get("tools") if isinstance(options, dict) else None
        if "rotated_bbox" in (tools if isinstance(tools, list) else [tools]):
            keys += list(ROTATION_KEYS)
    return keys


def generate_video_annotation_layout(annotation_scheme: Dict[str, Any]) -> Tuple[str, List[Tuple[str, str]]]:
    """
    Generate HTML for a video annotation interface.

    Args:
        annotation_scheme (dict): Configuration including:
            - name: Schema identifier
            - description: Display description
            - mode: "segment" | "frame" | "keyframe" | "tracking" | "combined"
            - labels: List of labels (for segment/frame/keyframe modes)
            - segment_schemes: List of annotation schemes per segment (optional)
            - min_segments: Minimum required segments (default: 0)
            - max_segments: Maximum allowed segments (default: null/unlimited)
            - timeline_height: Height of timeline in pixels (default: 70)
            - overview_height: Height of overview bar (default: 40)
            - zoom_enabled: Whether to enable zoom (default: True)
            - playback_rate_control: Show playback speed controls (default: True)
            - frame_stepping: Enable frame-by-frame navigation (default: True)
            - show_timecode: Show timecode display (default: True)
            - video_fps: Frames per second for frame calculations (default: 30)

    Returns:
        tuple: (html_string, key_bindings)
            html_string: Complete HTML for the video annotation interface
            key_bindings: List of keyboard shortcuts

    Raises:
        ValueError: If required fields are missing or invalid
    """
    return safe_generate_layout(annotation_scheme, _generate_video_annotation_layout_internal)


def _generate_video_annotation_layout_internal(annotation_scheme: Dict[str, Any]) -> Tuple[str, List[Tuple[str, str]]]:
    """
    Internal function to generate video annotation layout after validation.
    """
    schema_name = annotation_scheme.get('name', 'video_annotation')
    logger.debug(f"Generating video annotation layout for schema: {schema_name}")

    # Get mode (default to "segment")
    mode = annotation_scheme.get('mode', 'segment')
    if mode not in VALID_MODES:
        error_msg = f"Invalid mode '{mode}' in schema: {schema_name}. Must be one of: {VALID_MODES}"
        logger.error(error_msg)
        raise ValueError(error_msg)

    # Validate labels for segment/frame/keyframe/tracking/combined modes
    labels = []
    if mode in ['segment', 'frame', 'keyframe', 'tracking', 'combined']:
        if 'labels' not in annotation_scheme:
            error_msg = f"Missing labels in schema: {schema_name} (required for mode '{mode}')"
            logger.error(error_msg)
            raise ValueError(error_msg)
        labels = _process_labels(annotation_scheme['labels'])

    # Per-segment questions, in either mode that makes segments. Segment mode
    # used to drop them: the config validated, the browser got an empty list,
    # and every segment was saved with no answers.
    segment_schemes = []
    if mode in SEGMENT_MODES and 'segment_schemes' in annotation_scheme:
        segment_schemes = annotation_scheme['segment_schemes']
        if not isinstance(segment_schemes, list):
            error_msg = f"segment_schemes must be a list in schema: {schema_name}"
            logger.error(error_msg)
            raise ValueError(error_msg)

    # Get configuration options
    min_segments = annotation_scheme.get('min_segments', 0)
    max_segments = annotation_scheme.get('max_segments', None)
    timeline_height = annotation_scheme.get('timeline_height', 70)
    overview_height = annotation_scheme.get('overview_height', 40)
    zoom_enabled = annotation_scheme.get('zoom_enabled', True)
    playback_rate_control = annotation_scheme.get('playback_rate_control', True)
    frame_stepping = annotation_scheme.get('frame_stepping', True)
    show_timecode = annotation_scheme.get('show_timecode', True)
    video_fps = annotation_scheme.get('video_fps', 30)

    # tracking_options was declared and documented but never reached the page:
    # interpolation was hard-coded to linear and auto-advance was never applied.
    tracking_options = annotation_scheme.get('tracking_options') or {}
    if not isinstance(tracking_options, dict):
        raise ValueError(
            f"annotation_schemes[{schema_name}].tracking_options must be a mapping")
    unknown = set(tracking_options) - {'interpolation', 'auto_advance_frames', 'tools'}
    if unknown:
        raise ValueError(
            f"annotation_schemes[{schema_name}].tracking_options: unknown key(s) "
            f"{sorted(unknown)}; expected interpolation, auto_advance_frames and tools")
    extras = point_and_fit_options(annotation_scheme)
    interpolation = tracking_options.get('interpolation', 'linear')
    if interpolation not in TRACKING_INTERPOLATIONS:
        raise ValueError(
            f"annotation_schemes[{schema_name}].tracking_options.interpolation must be "
            f"one of {list(TRACKING_INTERPOLATIONS)} (got {interpolation!r})")
    auto_advance_frames = tracking_options.get('auto_advance_frames', 0)
    if (isinstance(auto_advance_frames, bool) or not isinstance(auto_advance_frames, int)
            or auto_advance_frames < 0):
        raise ValueError(
            f"annotation_schemes[{schema_name}].tracking_options.auto_advance_frames "
            f"must be a whole number of frames, 0 or more (got {auto_advance_frames!r})")

    # AI support configuration
    ai_support = annotation_scheme.get("ai_support", {})
    ai_enabled = ai_support.get("enabled", False)

    # source_field: Links this annotation schema to a display field from instance_display
    source_field = annotation_scheme.get("source_field", "")

    # Per-track attributes (occlusion, truncation, ...), tracking modes only.
    from .object_attributes import normalize_attributes
    attributes = normalize_attributes(
        annotation_scheme.get("attributes"), [label["name"] for label in labels],
        f"annotation_schemes[{schema_name}]", keyframes=True)
    if attributes and mode not in ("tracking", "combined"):
        raise ValueError(
            f"annotation_schemes[{schema_name}].attributes: attributes belong to object "
            f"tracks, so they need mode 'tracking' or 'combined' (got {mode!r})")

    # Relations between two tracks (scene graphs), tracking modes only.
    from .track_relations import normalize_relations
    relations = normalize_relations(annotation_scheme.get("relations"),
                                    [label["name"] for label in labels],
                                    f"annotation_schemes[{schema_name}]")
    if relations and mode not in ("tracking", "combined"):
        raise ValueError(
            f"annotation_schemes[{schema_name}].relations: relations join object tracks, "
            f"so they need mode 'tracking' or 'combined' (got {mode!r})")

    # Build config object for JavaScript
    js_config = {
        "schemaName": schema_name,
        "mode": mode,
        "labels": labels,
        "segmentSchemes": segment_schemes,
        "minSegments": min_segments,
        "maxSegments": max_segments,
        "timelineHeight": timeline_height,
        "overviewHeight": overview_height,
        "zoomEnabled": zoom_enabled,
        "playbackRateControl": playback_rate_control,
        "frameStepping": frame_stepping,
        "showTimecode": show_timecode,
        "videoFps": video_fps,
        "interpolation": interpolation,
        "autoAdvanceFrames": auto_advance_frames,
        "aiSupport": ai_enabled,
        "aiFeatures": ai_support.get("features", {}) if ai_enabled else {},
        "sourceField": source_field,
        "attributes": attributes,
        "relations": relations,
        "pointMarks": extras["point_marks"],
        "pointFadeFrames": extras["point_fade_frames"],
        "trackingTools": extras["tracking_tools"],
        "speechActivityKey": extras["speech_activity_key"],
        "descriptionFit": ({
            "scheme": extras["description_fit"]["scheme"],
            "wordsPerSecond": extras["description_fit"]["words_per_second"],
            "blockOnOverflow": extras["description_fit"]["block_on_overflow"],
        } if extras["description_fit"] else None),
    }

    # Generate HTML
    html = _generate_html(annotation_scheme, js_config, schema_name, labels, mode, ai_enabled, ai_support)

    # Generate keybindings
    keybindings = _generate_keybindings(labels, mode, frame_stepping)

    logger.info(f"Successfully generated video annotation layout for {schema_name}")
    return html, keybindings


def _process_labels(labels_config: List) -> List[Dict[str, Any]]:
    """
    Process label configuration and assign colors.

    Args:
        labels_config: List of label configs (strings or dicts)

    Returns:
        List of processed label dicts with name, color, and optional key_value
    """
    processed = []
    for i, label in enumerate(labels_config):
        if isinstance(label, str):
            processed.append({
                "name": label,
                "color": DEFAULT_COLORS[i % len(DEFAULT_COLORS)],
            })
        elif isinstance(label, dict):
            processed.append({
                "name": label.get("name", f"label_{i}"),
                "color": label.get("color", DEFAULT_COLORS[i % len(DEFAULT_COLORS)]),
                "key_value": label.get("key_value"),
            })
        else:
            processed.append({
                "name": str(label),
                "color": DEFAULT_COLORS[i % len(DEFAULT_COLORS)],
            })
    return processed


def _generate_html(
    annotation_scheme: Dict[str, Any],
    js_config: Dict[str, Any],
    schema_name: str,
    labels: List[Dict[str, Any]],
    mode: str,
    ai_enabled: bool = False,
    ai_support: Dict[str, Any] = None
) -> str:
    """
    Generate the HTML for the video annotation interface.
    """
    # The grid reads data-grid-columns; without this the scheme's
    # `layout:` block is silently discarded and it renders at one column.
    layout_attrs = generate_layout_attributes(annotation_scheme)
    escaped_name = escape_html_content(schema_name)
    validation = generate_validation_attribute(annotation_scheme)
    description = escape_html_content(annotation_scheme.get('description', ''))
    config_json = json.dumps(js_config)
    from .object_attributes import panel_html
    attribute_panel = panel_html(escaped_name, js_config.get("attributes") or [], "track")

    # Per-segment question forms. See audio_annotation for the same wiring;
    # video had not even a placeholder, so `segmentSchemes` was inert.
    from potato.server_utils.schemas.segment_questions import (
        render_segment_question_template)
    segment_questions_template, _ = render_segment_question_template(
        js_config.get('segmentSchemes') or [], schema_name)

    timeline_height = js_config.get('timelineHeight', 70)
    overview_height = js_config.get('overviewHeight', 40)

    # Generate label buttons
    label_selector = ""
    if labels:
        label_selector = _generate_label_selector(labels)

    # Generate AI toolbar if enabled
    ai_toolbar_html = ""
    ai_init_script = ""
    if ai_enabled:
        ai_features = ai_support.get("features", {}) if ai_support else {}
        from .image_annotation import visual_endpoint_capabilities_from_project_config
        ai_toolbar_html = _generate_video_ai_toolbar(
            ai_features, mode, visual_endpoint_capabilities_from_project_config())
        ai_init_script = _generate_video_ai_init_script(escaped_name)

    # Generate playback rate control
    playback_rate_html = ""
    if js_config.get('playbackRateControl'):
        playback_rate_html = '''
            <div class="playback-rate-group">
                <span class="tool-group-label">Speed:</span>
                <select class="playback-rate-select">
                    <option value="0.1">0.1x</option>
                    <option value="0.25">0.25x</option>
                    <option value="0.5">0.5x</option>
                    <option value="0.75">0.75x</option>
                    <option value="1" selected>1x</option>
                    <option value="1.25">1.25x</option>
                    <option value="1.5">1.5x</option>
                    <option value="2">2x</option>
                </select>
            </div>
        '''

    # Generate frame stepping controls
    frame_stepping_html = ""
    if js_config.get('frameStepping'):
        frame_stepping_html = '''
            <div class="frame-stepping-group">
                <button type="button" class="frame-btn" data-action="frame-back" title="Step back one frame for precise positioning (Keyboard: ,)">|&lt;</button>
                <button type="button" class="frame-btn" data-action="frame-forward" title="Step forward one frame for precise positioning (Keyboard: .)">|&gt;</button>
            </div>
        '''

    # Generate mode-specific controls
    point_marks = bool(js_config.get('pointMarks'))
    # With point_marks a mark is placed by clicking the video, so the buttons
    # say that. In frame or keyframe mode a click on the picture is enough on
    # its own; in combined mode the button (or key) says which kind the next
    # click makes, since a click there otherwise draws a track.
    if point_marks and mode == 'combined':
        keyframe_title = "Mark a keyframe: then click the video where it applies (K)"
        frame_title = "Classify this frame: then click the video where it applies (C)"
    elif point_marks:
        keyframe_title = "Click the video to mark a keyframe point here (K shows how)"
        frame_title = "Click the video to mark a point on this frame (C shows how)"
    else:
        keyframe_title = "Mark Keyframe (K)"
        frame_title = "Classify Current Frame (C)"
    mode_controls_html = ""
    if mode in ['keyframe', 'combined']:
        mode_controls_html += f'''
            <div class="keyframe-group">
                <button type="button" class="keyframe-btn" data-action="mark-keyframe" title="{keyframe_title}">Mark Keyframe</button>
            </div>
        '''
    if mode in ['frame', 'combined']:
        mode_controls_html += f'''
            <div class="frame-classify-group">
                <button type="button" class="frame-classify-btn" data-action="classify-frame" title="{frame_title}">Classify Frame</button>
            </div>
        '''
    tools = js_config.get('trackingTools') or ['bbox']
    tool_toggle_html = ""
    if mode in ['tracking', 'combined'] and len(tools) > 1:
        names = {"bbox": "Box", "rotated_bbox": "Rotated box", "point": "Point"}
        tips = {"bbox": "Draw boxes on the active track",
                "rotated_bbox": "Draw rotated boxes on the active track: drag the round "
                                "handle to turn one, or press Q and E",
                "point": "Click points on the active track"}
        tool_toggle_html = (
            '<div class="tracking-tool-group" role="group" aria-label="Track shape">'
            + "".join(
                f'<button type="button" class="tracking-tool-btn{" active" if i == 0 else ""}" '
                f'data-tool="{tool}" aria-pressed="{"true" if i == 0 else "false"}" '
                f'title="{tips[tool]}">{names[tool]}</button>'
                for i, tool in enumerate(tools))
            + '</div>')
    if mode in ['tracking', 'combined']:
        mode_controls_html += '''
            <div class="tracking-controls-group">
                <button type="button" class="tracking-btn" data-action="create-track" title="Create a new object track (T)">+ Track</button>
                <button type="button" class="tracking-btn delete-btn" data-action="delete-track" title="Delete selected track" disabled>Delete Track</button>
                __TOOL_TOGGLE__
                <select class="interpolation-select" title="Interpolation method between keyframes">
                    <option value="linear"__SEL_linear__>Linear</option>
                    <option value="cubic"__SEL_cubic__>Cubic (smooth)</option>
                    <option value="constant"__SEL_constant__>Constant (hold)</option>
                </select>
                <button type="button" class="tracking-btn tracking-propagate-btn"
                        data-action="propagate"
                        title="Track this object through the following frames">Track forward</button>
                <span class="tracking-propagate-status" role="status"
                      aria-live="polite" aria-atomic="true"></span>
            </div>
        '''
    mode_controls_html = mode_controls_html.replace("__TOOL_TOGGLE__", tool_toggle_html)
    # The selector opens on tracking_options.interpolation, which new tracks use.
    for method in TRACKING_INTERPOLATIONS:
        mode_controls_html = mode_controls_html.replace(
            f"__SEL_{method}__",
            " selected" if method == js_config.get("interpolation") else "")

    # Generate timecode display
    timecode_html = ""
    if js_config.get('showTimecode'):
        timecode_html = '''
            <div class="timecode-display">
                <span class="frame-number">Frame: <span class="frame-value">0</span></span>
                <span class="timecode">00:00:00.000</span>
            </div>
        '''

    if tools == ['point']:
        tracking_instructions = ('Click "+ Track" to create a track, then click the object on the '
                                 'video. Points move in a straight line between keyframes.')
    elif 'point' in tools:
        tracking_instructions = ('Click "+ Track" to create a track, pick Box or Point, then draw '
                                 'on the video. Shapes are interpolated between keyframes.')
    else:
        tracking_instructions = ('Click "+ Track" to create a track, then draw bounding boxes on '
                                 'the video. Boxes are interpolated between keyframes.')

    speech_legend_html = ""
    if js_config.get('speechActivityKey'):
        speech_legend_html = (
            '<div class="speech-lane-legend" style="font-size: 0.8em; '
            'color: light-dark(#555, #c2c2c2); margin-top: 4px;">'
            '<span class="speech-lane-swatch" aria-hidden="true"></span> '
            'Shaded: speech. Double-click a gap between speech on the timeline '
            'to make a segment that fills it.'
            '<span class="speech-lane-status" role="status" aria-live="polite"></span></div>')

    # source_field attribute for linking to display fields
    source_field = annotation_scheme.get("source_field", "")
    source_field_attr = f' data-source-field="{escape_html_content(source_field)}"' if source_field else ""

    html = f'''
    <form id="{escaped_name}" class="annotation-form video-annotation" action="javascript:void(0)" data-annotation-type="video_annotation" data-schema-name="{escaped_name}" {layout_attrs}
          data-schema-name="{escaped_name}"{source_field_attr}>
        <fieldset schema="{escaped_name}">
            <legend>{description}</legend>

            <!-- Video Annotation Container -->
            <div class="video-annotation-container" data-schema="{escaped_name}" data-mode="{mode}">
                <!-- Video Preview Panel -->
                <div class="video-preview-panel">
                    <video id="video-{escaped_name}" class="video-element" controls></video>
                    <div class="video-overlay">
                        {timecode_html}
                    </div>
                    <!-- Tracking canvas overlay (for tracking mode) -->
                    <canvas id="tracking-canvas-{escaped_name}" class="tracking-overlay{' point-marks' if point_marks else ''}" style="display: none;"
                            {'aria-label="Video frame: click to mark a point"' if point_marks else ''}></canvas>
                </div>

                <!-- Instructions panel (collapsible) -->
                <details class="video-instructions" style="margin-bottom: 0.75rem; padding: 0.5rem 0.75rem; background: light-dark(#f0f9ff, #0e212f); border: 1px solid light-dark(#bae6fd, #305669); border-radius: 0.375rem; font-size: 0.8rem;">
                    <summary style="cursor: pointer; font-weight: 600; color: light-dark(#0369a1, #9bd1ef);">How to annotate video segments (click to expand)</summary>
                    <div style="margin-top: 0.5rem; color: light-dark(#475569, #bac1cb); line-height: 1.5;">
                        <p style="margin: 0.25rem 0;"><strong>To create a segment:</strong></p>
                        <ol style="margin: 0.25rem 0 0.5rem 1.25rem; padding: 0;">
                            <li>Select a label (colored buttons below)</li>
                            <li>Play/scrub video to the start point, then click <kbd>[</kbd> or press the [ key</li>
                            <li>Move to the end point, then click <kbd>]</kbd> or press the ] key</li>
                            <li>Click <kbd>+ Segment</kbd> or press Enter to create the segment</li>
                        </ol>
                        <p style="margin: 0.25rem 0;"><strong>Timeline controls:</strong> <kbd>+</kbd> zoom in, <kbd>-</kbd> zoom out, <kbd>Fit</kbd> show entire video</p>
                        <p style="margin: 0.25rem 0;"><strong>Playback:</strong> <kbd>Space</kbd> play/pause, <kbd>&#9664;&#9654;</kbd> frame step, change speed with dropdown</p>
                    </div>
                </details>

                <!-- Toolbar -->
                <div class="video-annotation-toolbar">
                    <!-- Playback controls -->
                    <div class="playback-group">
                        <button type="button" class="playback-btn" data-action="play" title="Play or pause the video (Keyboard: Space)">
                            <span class="play-icon">&#9654;</span>
                            <span class="pause-icon" style="display:none;">&#9208;</span>
                        </button>
                        <button type="button" class="playback-btn" data-action="stop" title="Stop playback and return to start">&#9209;</button>
                        {frame_stepping_html}
                        <span class="time-display">
                            <span class="current-time">0:00</span> / <span class="total-time">0:00</span>
                        </span>
                    </div>

                    {playback_rate_html}

                    <!-- Label selector -->
                    {label_selector}

                    <!-- Mode-specific controls -->
                    {mode_controls_html}

                    <!-- Zoom controls -->
                    <div class="zoom-group" title="Timeline zoom controls">
                        <button type="button" class="zoom-btn" data-action="zoom-in" title="Zoom in on timeline to see more detail (Keyboard: +)">+</button>
                        <button type="button" class="zoom-btn" data-action="zoom-out" title="Zoom out on timeline to see more of the video (Keyboard: -)">-</button>
                        <button type="button" class="zoom-btn" data-action="zoom-fit" title="Fit entire video duration in timeline view (Keyboard: 0)">Fit</button>
                    </div>

                    <!-- Segment controls -->
                    <div class="segment-group" title="Segment creation controls">
                        <button type="button" class="segment-btn" data-action="set-start" title="Mark the START of a new segment at current video position (Keyboard: [)">[</button>
                        <button type="button" class="segment-btn" data-action="set-end" title="Mark the END of a new segment at current video position (Keyboard: ])">]</button>
                        <button type="button" class="segment-btn" data-action="create-segment" title="Create a segment from marked start/end points with selected label (Keyboard: Enter)">+ Segment</button>
                        <button type="button" class="segment-btn delete-btn" data-action="delete-segment" title="Delete the currently selected segment (Keyboard: Delete)" disabled>Delete</button>
                    </div>

                    <!-- Annotation count -->
                    <div class="count-group">
                        <span class="segment-count">Segments: <span class="count-value">0</span></span>
                    </div>
                </div>

                {ai_toolbar_html}

                <!-- Timeline (Peaks.js) -->
                <div class="timeline-wrapper">
                    <div class="zoomview-label" style="font-size: 0.85em; color: light-dark(#666, #c2c2c2); margin-bottom: 4px;">Timeline <span class="zoomview-hint">(right-click drag to annotate · drag past the edge to keep scrolling)</span></div>
                    <div id="zoomview-{escaped_name}" class="timeline-container" style="height: {timeline_height}px;"></div>
                    <div class="overview-label" style="font-size: 0.85em; color: light-dark(#666, #c2c2c2); margin: 8px 0 4px;">Full Video Overview <span class="overview-hint">(left-click to navigate · right-click drag to annotate)</span></div>
                    <div id="overview-{escaped_name}" class="overview-container" style="height: {overview_height}px;"></div>
                    {speech_legend_html}
                </div>

                <!-- Annotation list -->
                <div class="annotation-list-container">
                    <h4>Annotations</h4>
                    <div id="annotation-list-{escaped_name}" class="annotation-list"></div>
                </div>

                <!-- Segment questions panel (for combined mode) -->
                <div id="segment-questions-{escaped_name}" class="segment-questions-panel" style="display: none;">
                    <h4>Segment Details</h4>
                    <div class="segment-questions-content"></div>
                </div>
                {segment_questions_template}

                <!-- Tracking panel (for tracking mode) -->
                <div id="tracking-panel-{escaped_name}" class="tracking-panel" style="display: {'block' if mode in ['tracking', 'combined'] else 'none'};">
                    <h4>Object Tracks</h4>
                    <div class="tracking-instructions" style="font-size: 0.8rem; color: light-dark(#666, #c2c2c2); margin-bottom: 0.5rem;">
                        {tracking_instructions}
                    </div>
                    <div class="tracking-track-list"></div>
                    {attribute_panel}
                </div>

                <!-- Hidden input for storing annotation data -->
                <!-- autocomplete="off" prevents Firefox from restoring old values on reload -->
                <!-- `validation` is what puts this schema in front of
                     validateRequiredFields at all. Without it
                     `label_requirement.required: true` was inert on this
                     scheme, and `min_segments` -- which does reach the browser
                     -- had nothing to report a shortfall to. The manager sets
                     `data-incomplete-reason` on the form above; that is where
                     "1 of 2 segments marked" comes from. -->
                <input type="hidden"
                       name="{escaped_name}"
                       id="input-{escaped_name}"
                       class="annotation-data-input"
                       validation="{validation}"
                       autocomplete="off"
                       value="">

            </div>

            <!-- Initialize the annotation manager -->
            <script>
                (function() {{
                    // Guard against multiple initializations
                    var initKey = '__videoAnnotationInit_{escaped_name}';
                    if (window[initKey]) {{
                        console.log('[VideoAnnotation INIT] Already initialized, skipping');
                        return;
                    }}
                    window[initKey] = true;

                    console.log('[VideoAnnotation INIT] Script starting for schema: {escaped_name}');

                    function initWhenReady() {{
                        // Only wait for VideoAnnotationManager - Peaks is optional
                        if (typeof VideoAnnotationManager === 'undefined') {{
                            setTimeout(initWhenReady, 100);
                            return;
                        }}

                        console.log('[VideoAnnotation INIT] VideoAnnotationManager ready, Peaks available:', typeof Peaks !== 'undefined');

                        var container = document.querySelector('.video-annotation-container[data-schema="{escaped_name}"]');
                        if (!container) {{
                            console.error('[VideoAnnotation INIT] Container not found!');
                            return;
                        }}

                        // Check if already initialized on this container
                        if (container.videoAnnotationManager) {{
                            console.log('[VideoAnnotation INIT] Container already has manager, skipping');
                            return;
                        }}

                        console.log('[VideoAnnotation INIT] Initializing video annotation...');

                        var config = {config_json};
                        var videoId = 'video-{escaped_name}';
                        var zoomviewId = 'zoomview-{escaped_name}';
                        var overviewId = 'overview-{escaped_name}';
                        var inputId = 'input-{escaped_name}';
                        var annotationListId = 'annotation-list-{escaped_name}';
                        var questionsId = 'segment-questions-{escaped_name}';
                        var trackingCanvasId = 'tracking-canvas-{escaped_name}';

                        // Get video URL from the instance display
                        console.log('[VideoAnnotation DEBUG] Looking for video URL...');
                        console.log('[VideoAnnotation DEBUG] config.sourceField:', config.sourceField);

                        var videoUrl = null;

                        // Method 1: Use sourceField to find video element by data-field-key
                        if (config.sourceField) {{
                            var videoContainer = document.querySelector('.video-container[data-field-key="' + config.sourceField + '"]');
                            console.log('[VideoAnnotation DEBUG] Looking for video-container with data-field-key:', config.sourceField, videoContainer);
                            if (videoContainer) {{
                                var videoEl = videoContainer.querySelector('video');
                                if (videoEl) {{
                                    videoUrl = videoEl.getAttribute('data-source-url') ||
                                               (videoEl.querySelector('source') && videoEl.querySelector('source').src) ||
                                               videoEl.src;
                                    console.log('[VideoAnnotation DEBUG] Found video via sourceField:', videoUrl);
                                }}
                            }}
                        }}

                        // Method 1b: the item's own field, read straight off
                        // the page. Method 1 needs an `instance_display` block
                        // to have emitted a `.video-container[data-field-key]`;
                        // this is what makes `source_field` work on its own,
                        // and it comes before the "any video on the page"
                        // steps because a named field is an explicit choice.
                        if (!videoUrl && config.sourceField
                                && window.potatoInstanceField) {{
                            videoUrl = window.potatoInstanceField(config.sourceField);
                            if (videoUrl) {{
                                console.log('[VideoAnnotation DEBUG] Found video via instance data:', videoUrl);
                            }}
                        }}

                        // Method 2: Find any video element with data-source-url
                        if (!videoUrl) {{
                            var anyVideo = document.querySelector('video[data-source-url]');
                            if (anyVideo) {{
                                videoUrl = anyVideo.getAttribute('data-source-url');
                                console.log('[VideoAnnotation DEBUG] Found video via data-source-url attribute:', videoUrl);
                            }}
                        }}

                        // Method 3: Find any video element with source child
                        if (!videoUrl) {{
                            var anyVideo = document.querySelector('video source');
                            if (anyVideo && anyVideo.src) {{
                                videoUrl = anyVideo.src;
                                console.log('[VideoAnnotation DEBUG] Found video via source element:', videoUrl);
                            }}
                        }}

                        // Method 4: Search in instance text containers
                        if (!videoUrl) {{
                            var textContent = document.getElementById('text-content');
                            var instanceText = document.getElementById('instance-text');
                            var instanceTextUnderscore = document.getElementById('instance_text');
                            var instanceContainer = textContent || instanceText || instanceTextUnderscore;

                            if (instanceContainer) {{
                                var text = instanceContainer.textContent || instanceContainer.innerText;
                                if (text && (text.trim().startsWith('http') || text.trim().endsWith('.mp4') || text.trim().endsWith('.webm') || text.trim().endsWith('.ogg'))) {{
                                    videoUrl = text.trim();
                                    console.log('[VideoAnnotation DEBUG] Found video URL in text content:', videoUrl);
                                }}
                            }}
                        }}

                        // A bare file name (`clip.webm`) resolves against the page
                        // and 404s; the server maps the ones under media_directory
                        // to their /media/ URL (instance-fields.js).
                        if (videoUrl && window.potatoMediaUrl) {{
                            videoUrl = window.potatoMediaUrl(videoUrl);
                        }}

                        // Debug: Log if video URL not found
                        if (!videoUrl) {{
                            console.error('[VideoAnnotation ERROR] Could not find video URL!');
                            // Show visible error message
                            var errorDiv = document.createElement('div');
                            errorDiv.style.cssText = 'background: light-dark(#fee2e2, #341111); border: 2px solid #ef4444; color: light-dark(#dc2626, #e3a1a1); padding: 1rem; margin: 1rem 0; border-radius: 0.5rem;';
                            errorDiv.innerHTML = '<strong>Video URL not found!</strong><br>Check browser console for details.';
                            container.insertBefore(errorDiv, container.firstChild);
                        }} else {{
                            console.log('[VideoAnnotation DEBUG] Video URL found:', videoUrl);
                        }}

                        // Check if video element exists
                        var videoElement = document.getElementById(videoId);
                        console.log('[VideoAnnotation DEBUG] Video element ID:', videoId);
                        console.log('[VideoAnnotation DEBUG] Video element found:', videoElement);

                        if (!videoElement) {{
                            console.error('[VideoAnnotation ERROR] Video element not found!');
                            var errorDiv = document.createElement('div');
                            errorDiv.style.cssText = 'background: light-dark(#fee2e2, #341111); border: 2px solid #ef4444; color: light-dark(#dc2626, #e3a1a1); padding: 1rem; margin: 1rem 0; border-radius: 0.5rem;';
                            errorDiv.innerHTML = '<strong>Video element not found!</strong><br>Expected element with ID: ' + videoId;
                            container.insertBefore(errorDiv, container.firstChild);
                            return;
                        }}

                        // Initialize manager
                        var manager = new VideoAnnotationManager({{
                            container: container,
                            videoId: videoId,
                            zoomviewId: zoomviewId,
                            overviewId: overviewId,
                            inputId: inputId,
                            annotationListId: annotationListId,
                            questionsId: questionsId,
                            trackingCanvasId: trackingCanvasId,
                            config: config
                        }});

                        // Store reference on container
                        container.videoAnnotationManager = manager;

                        // Load video if available
                        if (videoUrl) {{
                            console.log('[VideoAnnotation DEBUG] Calling manager.loadVideo with URL:', videoUrl);
                            manager.loadVideo(videoUrl);
                        }} else {{
                            console.error('[VideoAnnotation ERROR] No video URL to load!');
                        }}

                        // Wire up toolbar buttons
                        container.querySelectorAll('.playback-btn').forEach(function(btn) {{
                            btn.addEventListener('click', function() {{
                                var action = this.dataset.action;
                                if (action === 'play') manager.togglePlayPause();
                                else if (action === 'stop') manager.stop();
                            }});
                        }});

                        container.querySelectorAll('.frame-btn').forEach(function(btn) {{
                            btn.addEventListener('click', function() {{
                                var action = this.dataset.action;
                                if (action === 'frame-back') manager.stepFrameBackward();
                                else if (action === 'frame-forward') manager.stepFrameForward();
                            }});
                        }});

                        container.querySelectorAll('.label-btn').forEach(function(btn) {{
                            btn.addEventListener('click', function() {{
                                var label = this.dataset.label;
                                var color = this.dataset.color;
                                manager.setActiveLabel(label, color);
                                container.querySelectorAll('.label-btn').forEach(function(b) {{
                                    b.classList.remove('active');
                                }});
                                this.classList.add('active');
                            }});
                        }});

                        container.querySelectorAll('.zoom-btn').forEach(function(btn) {{
                            btn.addEventListener('click', function() {{
                                var action = this.dataset.action;
                                if (action === 'zoom-in') manager.zoomIn();
                                else if (action === 'zoom-out') manager.zoomOut();
                                else if (action === 'zoom-fit') manager.zoomToFit();
                            }});
                        }});

                        container.querySelectorAll('.segment-btn').forEach(function(btn) {{
                            btn.addEventListener('click', function() {{
                                var action = this.dataset.action;
                                if (action === 'set-start') manager.setSelectionStart();
                                else if (action === 'set-end') manager.setSelectionEnd();
                                else if (action === 'create-segment') manager.createSegmentFromSelection();
                                else if (action === 'delete-segment') manager.deleteSelectedAnnotation();
                            }});
                        }});

                        container.querySelectorAll('.keyframe-btn').forEach(function(btn) {{
                            btn.addEventListener('click', function() {{
                                manager.markKeyframe(manager.activeLabel);
                            }});
                        }});

                        container.querySelectorAll('.frame-classify-btn').forEach(function(btn) {{
                            btn.addEventListener('click', function() {{
                                manager.classifyCurrentFrame(manager.activeLabel, manager.activeLabelColor);
                            }});
                        }});

                        // Playback rate control
                        var rateSelect = container.querySelector('.playback-rate-select');
                        if (rateSelect) {{
                            rateSelect.addEventListener('change', function() {{
                                manager.setPlaybackRate(parseFloat(this.value));
                            }});
                        }}

                        // Tracking mode initialization
                        var trackingMode = container.dataset.mode;
                        if ((trackingMode === 'tracking' || trackingMode === 'combined') && typeof TrackingUIManager !== 'undefined') {{
                            console.log('[VideoAnnotation] Initializing TrackingUIManager for mode:', trackingMode);

                            // Get tracking canvas and video element
                            var trackingCanvas = document.getElementById(trackingCanvasId);
                            var videoEl = document.getElementById(videoId);

                            if (trackingCanvas && videoEl) {{
                                // Show tracking canvas
                                trackingCanvas.style.display = 'block';

                                // Initialize tracking UI manager
                                var trackingManager = new TrackingUIManager({{
                                    canvas: trackingCanvas,
                                    video: videoEl,
                                    annotationManager: manager,
                                    // Every change to the tracks is saved with the annotation.
                                    onChange: function() {{ manager._saveData(); }},
                                    attributePanel: container.querySelector('.object-attribute-panel'),
                                    form: container.closest('.annotation-form'),
                                    // Combined mode with point_marks: an armed
                                    // frame/keyframe point needs the canvas
                                    // to take the click with no track active.
                                    wantsPointer: function() {{
                                        return !!(manager.pointMarks && manager.pointMarks.armed);
                                    }},
                                    config: {{
                                        videoFps: config.videoFps || 30,
                                        interpolation: config.interpolation || 'linear',
                                        autoAdvanceFrames: config.autoAdvanceFrames || 0,
                                        attributes: config.attributes || [],
                                        tools: config.trackingTools || ['bbox'],
                                        schemaName: config.schemaName
                                    }}
                                }});

                                // Store reference on manager
                                manager.trackingManager = trackingManager;
                                // Relations between tracks (scene graphs).
                                if (config.relations && config.relations.length && window.TrackRelations) {{
                                    window.TrackRelations.attach(manager, container, config.relations);
                                }}
                                // Frame and keyframe points share this canvas;
                                // the tracker clears it, so they draw after it.
                                if (manager.pointMarks) {{
                                    trackingManager.afterRender = function(ctx) {{
                                        manager.pointMarks.draw(ctx);
                                    }};
                                }}

                                // Box / Point, when tracking_options.tools has both.
                                container.querySelectorAll('.tracking-tool-btn').forEach(function(btn) {{
                                    btn.addEventListener('click', function() {{
                                        trackingManager.setTool(this.dataset.tool);
                                        container.querySelectorAll('.tracking-tool-btn').forEach(function(b) {{
                                            var on = b === btn;
                                            b.classList.toggle('active', on);
                                            b.setAttribute('aria-pressed', on ? 'true' : 'false');
                                        }});
                                    }});
                                }});

                                // Sync canvas size with video
                                function syncTrackingCanvasSize() {{
                                    // The backing store has to match the
                                    // canvas's OWN displayed box, not the
                                    // video's.
                                    //
                                    // The stylesheet insets the overlay by
                                    // 45px to clear the native video controls,
                                    // so sizing the backing to the video's
                                    // height made a 400-tall buffer display in
                                    // a 355-tall box: everything drawn on it,
                                    // including boxes drawn by hand, appeared
                                    // squashed by 11% and sat above the object
                                    // it belonged to.
                                    var w = trackingCanvas.clientWidth
                                        || videoEl.clientWidth || videoEl.offsetWidth || 640;
                                    var h = trackingCanvas.clientHeight
                                        || videoEl.clientHeight || videoEl.offsetHeight || 360;
                                    if (w > 0 && h > 0) {{
                                        trackingCanvas.width = w;
                                        trackingCanvas.height = h;
                                        console.log('[VideoAnnotation] Tracking canvas sized to:', w, 'x', h);
                                        trackingManager.renderOverlay();
                                    }}
                                }}
                                videoEl.addEventListener('loadedmetadata', syncTrackingCanvasSize);
                                videoEl.addEventListener('loadeddata', syncTrackingCanvasSize);
                                videoEl.addEventListener('canplay', syncTrackingCanvasSize);
                                videoEl.addEventListener('resize', syncTrackingCanvasSize);
                                window.addEventListener('resize', syncTrackingCanvasSize);
                                // Also sync immediately in case video already loaded
                                setTimeout(syncTrackingCanvasSize, 100);
                                setTimeout(syncTrackingCanvasSize, 500);

                                // Re-render tracking overlay on time update
                                videoEl.addEventListener('timeupdate', function() {{
                                    trackingManager.renderOverlay();
                                }});

                                // Wire up tracking toolbar buttons
                                container.querySelectorAll('.tracking-btn').forEach(function(btn) {{
                                    btn.addEventListener('click', function() {{
                                        var action = this.dataset.action;
                                        if (action === 'create-track') {{
                                            var label = manager.activeLabel || 'object';
                                            var color = manager.activeLabelColor || '#FF6B6B';
                                            trackingManager.createTrack(label, color);
                                            // Enable delete button
                                            var deleteBtn = container.querySelector('[data-action="delete-track"]');
                                            if (deleteBtn) deleteBtn.disabled = false;
                                        }} else if (action === 'delete-track') {{
                                            if (trackingManager.activeTrackId) {{
                                                trackingManager.deleteTrack(trackingManager.activeTrackId);
                                                // Disable delete button if no more tracks
                                                if (Object.keys(trackingManager.tracks).length === 0) {{
                                                    this.disabled = true;
                                                }}
                                            }}
                                        }} else if (action === 'propagate') {{
                                            // Disabled for the duration: the
                                            // request takes seconds per frame,
                                            // and a second press would start a
                                            // second run over the same frames.
                                            var button = this;
                                            button.disabled = true;
                                            Promise.resolve(
                                                trackingManager.propagateForward()
                                            ).finally(function() {{
                                                button.disabled = false;
                                            }});
                                        }}
                                    }});
                                }});

                                // Interpolation method selector
                                var interpSelect = container.querySelector('.interpolation-select');
                                if (interpSelect) {{
                                    interpSelect.addEventListener('change', function() {{
                                        if (trackingManager.activeTrackId) {{
                                            trackingManager.setInterpolation(trackingManager.activeTrackId, this.value);
                                        }}
                                    }});
                                }}

                                // Tracks the item was saved with. This used to
                                // override a save() nothing called and read a
                                // getAnnotationData() that does not exist, so
                                // tracks were neither saved nor restored.
                                if (manager.loadedTracks) {{
                                    trackingManager.loadTrackingData(manager.loadedTracks);
                                }} else {{
                                    trackingManager._renderAttributePanel(true);
                                }}

                                console.log('[VideoAnnotation] TrackingUIManager initialized successfully');
                            }} else {{
                                console.warn('[VideoAnnotation] Tracking canvas or video element not found');
                            }}
                        }} else if (trackingMode === 'tracking' || trackingMode === 'combined') {{
                            console.warn('[VideoAnnotation] TrackingUIManager not loaded, tracking features unavailable');
                        }}

                        // Per-class show/hide, shared with image annotation.
                        // A timeline of stacked segments is as unreadable as an
                        // image of stacked boxes; the shared manager owns the
                        // state and this only applies it to the timeline.
                        if (typeof LabelVisibilityManager !== 'undefined') {{
                            manager.labelVisibility = new LabelVisibilityManager({{
                                schemaName: config.schemaName || '{escaped_name}',
                                projectKey: (window.config || {{}}).annotation_task_name,
                                container: container,
                                onChange: function(hidden) {{
                                    manager.applyLabelVisibility(hidden);
                                }},
                            }});
                        }}

                        // Set default label
                        var firstLabelBtn = container.querySelector('.label-btn');
                        if (firstLabelBtn) firstLabelBtn.click();

                        {ai_init_script}
                    }}

                    if (document.readyState === 'loading') {{
                        document.addEventListener('DOMContentLoaded', initWhenReady);
                    }} else {{
                        initWhenReady();
                    }}
                }})();
            </script>
        </fieldset>
    </form>
    '''

    return html


def _generate_video_ai_toolbar(ai_features: Dict[str, Any], mode: str,
                               capabilities: Any = None) -> str:
    """
    Generate HTML for the video AI assistance toolbar.

    ``capabilities`` is the ModelCapabilities of the endpoint that will answer
    video requests (read from config; the template is built before the AI
    cache manager exists). A button whose assistant that endpoint cannot run
    on a video is left out. Each button's data-action is the assistant name
    /api/get_ai_suggestion checks. None keeps every button the features enable.
    """
    def _supported(assistant: str) -> bool:
        if capabilities is None:
            return True
        return capabilities.supports_assistant(assistant, has_video_input=True)

    scene_detection_enabled = (ai_features.get("scene_detection", True)
                               and _supported("scene_detection"))
    frame_classification_enabled = (ai_features.get("frame_classification", False)
                                    and _supported("frame_classification"))
    keyframe_detection_enabled = (ai_features.get("keyframe_detection", False)
                                  and _supported("keyframe_detection"))
    tracking_enabled = (ai_features.get("tracking", False)
                        and _supported("tracking_suggestion"))
    pre_annotate_enabled = (ai_features.get("pre_annotate", True)
                            and _supported("pre_annotate"))
    hint_enabled = ai_features.get("hint", True) and _supported("hint")

    buttons = []

    if scene_detection_enabled and mode in ['segment', 'combined']:
        buttons.append(
            '<button type="button" class="ai-btn" data-action="scene_detection" title="Detect scene boundaries">'
            '<span class="ai-btn-icon">🎬</span> Scenes</button>'
        )

    if pre_annotate_enabled:
        buttons.append(
            '<button type="button" class="ai-btn" data-action="pre_annotate" title="Auto-segment the entire video">'
            '<span class="ai-btn-icon">⚡</span> Auto</button>'
        )

    if frame_classification_enabled and mode in ['frame', 'combined']:
        buttons.append(
            '<button type="button" class="ai-btn" data-action="frame_classification" title="Classify current frame">'
            '<span class="ai-btn-icon">🏷️</span> Classify</button>'
        )

    if keyframe_detection_enabled and mode in ['keyframe', 'combined']:
        buttons.append(
            '<button type="button" class="ai-btn" data-action="keyframe_detection" title="Detect keyframes">'
            '<span class="ai-btn-icon">📍</span> Keyframes</button>'
        )

    # The tracking UI (tracking-ui.js) runs in both tracking and combined mode.
    if tracking_enabled and mode in ['tracking', 'combined']:
        buttons.append(
            '<button type="button" class="ai-btn" data-action="tracking_suggestion" title="Get tracking suggestions">'
            '<span class="ai-btn-icon">👁️</span> Track</button>'
        )

    if hint_enabled:
        buttons.append(
            '<button type="button" class="ai-btn" data-action="hint" title="Get a hint for annotation">'
            '<span class="ai-btn-icon">💡</span> Hint</button>'
        )

    # With no buttons the toolbar shell is still rendered, without the button
    # group. VisualAIAssistantManager adopts a server-rendered toolbar; when
    # there is none it builds its own with Detect, Auto and Hint, which on a
    # video are the wrong buttons and put back the ones ruled out here.
    # The empty shell starts hidden; VisualAIAssistantManager's
    # _syncToolbarVisibility shows it while suggestions or the loading
    # indicator are on screen.
    button_group = ""
    toolbar_style = ' style="display: none;"'
    if buttons:
        toolbar_style = ""
        button_group = f'''<div class="ai-toolbar-group">
                        <span class="ai-toolbar-label">AI Assist:</span>
                        {" ".join(buttons)}
                    </div>'''

    return f'''
                <!-- AI Assistance Toolbar -->
                <div class="ai-toolbar"{toolbar_style}>
                    {button_group}
                    <div class="ai-suggestion-controls" style="display: none;">
                        <span class="suggestion-count">0 suggestions</span>
                        <button type="button" class="ai-btn ai-btn-accept" data-action="accept-all" title="Accept all suggestions">
                            Accept All
                        </button>
                        <button type="button" class="ai-btn ai-btn-clear" data-action="clear" title="Clear all suggestions">
                            Clear
                        </button>
                    </div>
                    <div class="ai-loading-indicator" style="display: none;">
                        <span class="spinner"></span> Loading...
                    </div>
                </div>
                <!-- AI Tooltip Container -->
                <div class="ai-tooltip-container" style="display: none;"></div>
    '''


def _generate_video_ai_init_script(escaped_name: str) -> str:
    """
    Generate JavaScript initialization code for video AI assistant.
    """
    return f'''
                        // Initialize AI assistant if enabled and VisualAIAssistantManager is available
                        if (config.aiSupport && typeof VisualAIAssistantManager !== 'undefined') {{
                            var annotationId = Array.from(document.querySelectorAll('.annotation-form')).indexOf(
                                document.getElementById('{escaped_name}')
                            );
                            container.aiAssistant = new VisualAIAssistantManager({{
                                annotationType: 'video_annotation',
                                annotationId: annotationId >= 0 ? annotationId : 0,
                                annotationManager: manager
                            }});
                        }}
    '''


def _generate_label_selector(labels: List[Dict[str, Any]]) -> str:
    """
    Generate HTML for label selection buttons.
    """
    import html
    buttons = []
    for label in labels:
        # Escape for both content and attributes
        name_escaped = escape_html_content(label["name"])
        name_attr = html.escape(label["name"], quote=True)
        color = label["color"]
        key_hint = f' ({label["key_value"]})' if label.get("key_value") else ""
        key_hint_escaped = html.escape(key_hint, quote=True)
        buttons.append(
            f'<button type="button" class="label-btn" data-label="{name_attr}" data-color="{color}" '
            f'title="{name_attr}{key_hint_escaped}" style="--label-color: {color};">'
            f'<span class="label-color-dot" style="background-color: {color};"></span>'
            f'{name_escaped}</button>'
        )

    return f'''
        <div class="label-group">
            <span class="tool-group-label">Label:</span>
            {"".join(buttons)}
        </div>
    '''


def _generate_keybindings(labels: List[Dict[str, Any]], mode: str, frame_stepping: bool) -> List[Tuple[str, str]]:
    """
    Generate keybinding list for the schema.
    """
    keybindings = []

    # Playback shortcuts
    keybindings.append(("Space", "Play/Pause"))
    keybindings.append(("Left/Right", "Seek 5 seconds"))

    # Frame stepping
    if frame_stepping:
        keybindings.append((",", "Previous frame"))
        keybindings.append((".", "Next frame"))

    # Label shortcuts
    for label in labels:
        if label.get("key_value"):
            keybindings.append((label["key_value"], f"Select: {label['name']}"))

    # Segment shortcuts
    if mode in ['segment', 'combined']:
        keybindings.append(("[", "Set segment start"))
        keybindings.append(("]", "Set segment end"))
        keybindings.append(("Enter", "Create segment"))

    # Keyframe shortcut
    if mode in ['keyframe', 'combined']:
        keybindings.append(("K", "Mark keyframe"))

    # Frame classification
    if mode in ['frame', 'combined']:
        keybindings.append(("C", "Classify current frame"))

    # Delete shortcut
    keybindings.append(("Del", "Delete selected"))

    # Zoom shortcuts
    keybindings.append(("+/-", "Zoom in/out"))
    keybindings.append(("0", "Fit to view"))

    return keybindings
