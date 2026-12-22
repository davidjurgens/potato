"""
Tiered Annotation Schema

Generates a multi-tier timeline annotation interface for audio/video content.
This schema supports ELAN-style hierarchical annotation with independent and
dependent tiers, where dependent tiers can have various constraint relationships
to their parent tiers.

Features:
- Multi-row timeline visualization with waveform (via Peaks.js)
- Independent tiers for direct time alignment
- Dependent tiers with parent-child constraints
- Tier selection with dynamic label buttons
- Constraint validation in real-time
- EAF and TextGrid export support

Example configuration:
    annotation_schemes:
      - annotation_type: tiered_annotation
        name: linguistic_tiers
        description: "Multi-tier linguistic annotation"
        source_field: audio_url
        media_type: audio
        tiers:
          - name: utterance
            tier_type: independent
            labels:
              - name: Speaker_A
                color: "#4ECDC4"
              - name: Speaker_B
                color: "#FF6B6B"
          - name: word
            tier_type: dependent
            parent_tier: utterance
            constraint_type: time_subdivision
            labels:
              - name: Word
                color: "#95E1D3"
          - name: tones
            point: true          # instants, not intervals (Praat TextTier)
            labels: ["H*", "L*", "L-L%"]
"""

import json
import logging
from typing import Dict, Any, Tuple, List, Optional

from .identifier_utils import safe_generate_layout, escape_html_content, generate_layout_attributes

logger = logging.getLogger(__name__)

# Default colors for tier labels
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

# Valid constraint types
VALID_CONSTRAINT_TYPES = [
    "time_subdivision",
    "included_in",
    "symbolic_association",
    "symbolic_subdivision",
    "none"
]


def generate_tiered_annotation_layout(
    annotation_scheme: Dict[str, Any]
) -> Tuple[str, List[Tuple[str, str]]]:
    """
    Generate HTML for a tiered annotation interface.

    Args:
        annotation_scheme: Configuration dictionary including:
            - name: Schema identifier
            - description: Display description
            - source_field: Field name containing media URL
            - media_type: "audio" or "video"
            - tiers: List of tier definitions
            - tier_height: Height per tier row in pixels (default: 50)
            - show_tier_labels: Show tier name labels (default: True)
            - collapsed_tiers: List of tier names to start collapsed
            - zoom_enabled: Enable zoom controls (default: True)
            - playback_rate_control: Show playback speed controls (default: True)

    Returns:
        Tuple of (html_string, keybindings_list)
    """
    return safe_generate_layout(annotation_scheme, _generate_tiered_annotation_layout_internal)


def _generate_tiered_annotation_layout_internal(
    annotation_scheme: Dict[str, Any]
) -> Tuple[str, List[Tuple[str, str]]]:
    """Internal implementation of tiered annotation layout generation."""
    # The grid reads data-grid-columns; without this the scheme's
    # `layout:` block is silently discarded and it renders at one column.
    layout_attrs = generate_layout_attributes(annotation_scheme)

    schema_name = annotation_scheme.get("name", "tiered_annotation")
    description = annotation_scheme.get("description", "")
    source_field = annotation_scheme.get("source_field", "audio_url")
    media_type = annotation_scheme.get("media_type", "audio").lower()

    # Validate media type
    if media_type not in ("audio", "video"):
        raise ValueError(f"Invalid media_type '{media_type}'. Must be 'audio' or 'video'.")

    # Get tier definitions
    tiers = annotation_scheme.get("tiers", [])
    if not tiers:
        raise ValueError("tiered_annotation requires at least one tier definition")

    # Validate and process tiers
    processed_tiers = _process_tiers(tiers)

    # Validate tier structure
    _validate_tier_structure(processed_tiers)

    # Configuration options
    tier_height = annotation_scheme.get("tier_height", 50)
    show_tier_labels = annotation_scheme.get("show_tier_labels", True)
    collapsed_tiers = annotation_scheme.get("collapsed_tiers", [])
    zoom_enabled = annotation_scheme.get("zoom_enabled", True)
    playback_rate_control = annotation_scheme.get("playback_rate_control", True)
    overview_height = annotation_scheme.get("overview_height", 40)

    # Optional transcript seeding: pre-populate a tier with one annotation per
    # transcript turn, so annotators correct and enrich an existing alignment
    # instead of re-segmenting speech that ASR already segmented. Opt-in — the
    # field is only read when named. Defaults to the first tier.
    transcript_field = annotation_scheme.get("transcript_field")
    transcript_tier = annotation_scheme.get("transcript_tier") or (
        processed_tiers[0]["name"] if processed_tiers else None
    )
    if transcript_field and transcript_tier:
        known = {tier["name"] for tier in processed_tiers}
        if transcript_tier not in known:
            raise ValueError(
                f"transcript_tier '{transcript_tier}' is not a defined tier. "
                f"Available tiers: {', '.join(sorted(known))}"
            )

    # Build tier rows HTML
    tier_rows_html = _generate_tier_rows_html(
        schema_name, processed_tiers, tier_height, show_tier_labels, collapsed_tiers
    )

    # Build tier selector options
    tier_selector_html = _generate_tier_selector_html(processed_tiers)

    # Build JavaScript configuration
    js_config = {
        "schemaName": schema_name,
        "mediaType": media_type,
        "sourceField": source_field,
        "tiers": processed_tiers,
        "tierHeight": tier_height,
        "showTierLabels": show_tier_labels,
        "collapsedTiers": collapsed_tiers,
        "zoomEnabled": zoom_enabled,
        "playbackRateControl": playback_rate_control,
        "overviewHeight": overview_height,
        "transcriptField": transcript_field,
        "transcriptTier": transcript_tier if transcript_field else None,
    }
    config_json = json.dumps(js_config)

    # Generate media element
    media_element = _generate_media_element(schema_name, media_type)

    # Generate playback controls
    playback_controls = _generate_point_controls(schema_name, processed_tiers) \
        + _generate_playback_controls(schema_name, playback_rate_control, zoom_enabled)

    # Generate the complete HTML
    html = f'''
<form id="{escape_html_content(schema_name)}" class="annotation-form tiered-annotation-container" data-annotation-type="tiered_annotation" data-schema-name="{escape_html_content(schema_name)}" {layout_attrs}
      action="javascript:void(0)"
      data-annotation-type="tiered_annotation"
      data-schema-name="{escape_html_content(schema_name)}"
      data-config='{escape_html_content(config_json)}'>

    <fieldset schema="{escape_html_content(schema_name)}">
        <legend>{escape_html_content(description)}</legend>

        <!-- Media Player Panel -->
        <div class="tiered-media-panel" id="media-panel-{escape_html_content(schema_name)}">
            {media_element}
        </div>

        <!-- Tier Toolbar -->
        <div class="tier-toolbar" id="tier-toolbar-{escape_html_content(schema_name)}">
            <div class="tier-toolbar-left">
                <label for="tier-select-{escape_html_content(schema_name)}" class="tier-select-label">Active Tier:</label>
                <select class="tier-select" id="tier-select-{escape_html_content(schema_name)}">
                    {tier_selector_html}
                </select>
            </div>

            <div class="tier-toolbar-center">
                <div class="label-buttons-container" id="labels-{escape_html_content(schema_name)}">
                    <!-- Label buttons populated by JavaScript -->
                </div>
                <div class="tier-value-editor" id="value-{escape_html_content(schema_name)}" hidden>
                    <label for="value-input-{escape_html_content(schema_name)}">Value</label>
                    <input type="text" class="tier-value-input" id="value-input-{escape_html_content(schema_name)}"
                           list="value-options-{escape_html_content(schema_name)}" autocomplete="off" disabled>
                    <datalist id="value-options-{escape_html_content(schema_name)}"></datalist>
                    <span class="tier-value-message" role="status" aria-live="polite"></span>
                </div>
            </div>

            <div class="tier-toolbar-right">
                {playback_controls}
            </div>
        </div>

        <!-- Timeline Container -->
        <div class="tiered-timeline-container" id="timeline-container-{escape_html_content(schema_name)}">
            <!-- Waveform Overview (full media) -->
            <div class="waveform-overview-container">
                <div class="waveform-overview" id="overview-{escape_html_content(schema_name)}"></div>
            </div>

            <!-- Zoomed Timeline View (for fine-grained editing) -->
            <div class="zoomed-timeline-container" id="zoomed-container-{escape_html_content(schema_name)}">
                <div class="zoomed-timeline-header">
                    <span class="zoomed-timeline-label">Zoomed View</span>
                    <span class="zoomed-timeline-range" id="zoomed-range-{escape_html_content(schema_name)}">0:00 - 0:10</span>
                </div>
                <!-- Peaks.js zoomview waveform -->
                <div class="zoomed-waveform" id="zoomview-{escape_html_content(schema_name)}"></div>
                <!-- Canvas for annotations overlay -->
                <div class="zoomed-timeline-scroll" id="zoomed-scroll-{escape_html_content(schema_name)}">
                    <canvas class="zoomed-timeline-canvas" id="zoomed-canvas-{escape_html_content(schema_name)}"></canvas>
                </div>
                <div class="zoomed-timeline-controls">
                    <button type="button" class="btn btn-sm btn-outline-secondary" id="zoomed-left-{escape_html_content(schema_name)}" title="Scroll left">
                        <i class="fas fa-chevron-left"></i>
                    </button>
                    <input type="range" class="zoomed-timeline-slider" id="zoomed-slider-{escape_html_content(schema_name)}" min="0" max="100" value="0">
                    <button type="button" class="btn btn-sm btn-outline-secondary" id="zoomed-right-{escape_html_content(schema_name)}" title="Scroll right">
                        <i class="fas fa-chevron-right"></i>
                    </button>
                </div>
            </div>

            <!-- Tier Rows -->
            <div class="tier-rows-container" id="tier-rows-{escape_html_content(schema_name)}">
                {tier_rows_html}
            </div>

            <!-- Time Axis -->
            <div class="time-axis" id="time-axis-{escape_html_content(schema_name)}"></div>
        </div>

        <!-- Annotation List Panel -->
        <div class="tiered-annotation-list-panel">
            <div class="annotation-list-header">
                <span class="annotation-list-title">Annotations</span>
                <button type="button" class="btn btn-sm btn-outline-secondary annotation-list-toggle"
                        id="list-toggle-{escape_html_content(schema_name)}">
                    <i class="fas fa-chevron-down"></i>
                </button>
            </div>
            <div class="annotation-list" id="annotation-list-{escape_html_content(schema_name)}">
                <!-- Annotation list populated by JavaScript -->
            </div>
        </div>

        <!-- Hidden input for form submission -->
        <input type="hidden" name="{escape_html_content(schema_name)}"
               id="input-{escape_html_content(schema_name)}"
               class="annotation-data-input" value="">
    </fieldset>

    <!-- Initialization Script -->
    <script>
    (function() {{
        var initKey = '__tieredAnnotationInit_{escape_html_content(schema_name)}';
        if (window[initKey]) return;
        window[initKey] = true;

        var config = {config_json};

        function initTieredAnnotation() {{
            if (typeof TieredAnnotationManager === 'undefined') {{
                console.warn('TieredAnnotationManager not loaded yet, retrying...');
                setTimeout(initTieredAnnotation, 100);
                return;
            }}

            var container = document.getElementById('{escape_html_content(schema_name)}');
            if (!container) {{
                console.error('Container not found for tiered annotation: {escape_html_content(schema_name)}');
                return;
            }}

            try {{
                var manager = new TieredAnnotationManager(container, config);
                container._tieredManager = manager;
                manager.initialize().then(function() {{
                    console.log('TieredAnnotationManager initialized:', '{escape_html_content(schema_name)}');
                }}).catch(function(err) {{
                    console.error('Failed to initialize TieredAnnotationManager:', err);
                }});
            }} catch (e) {{
                console.error('Error creating TieredAnnotationManager:', e);
            }}
        }}

        if (document.readyState === 'loading') {{
            document.addEventListener('DOMContentLoaded', initTieredAnnotation);
        }} else {{
            initTieredAnnotation();
        }}
    }})();
    </script>
</form>
'''

    # Define keybindings
    keybindings = [
        ("Space", "Play/Pause"),
        (",", "Step back 1 frame"),
        (".", "Step forward 1 frame"),
        ("Delete/Backspace", "Delete selected annotation"),
        ("Esc", "Deselect annotation"),
    ] + [(label["key"], f"Place a '{label['name']}' point on {tier['name']} at the playhead")
         for tier in processed_tiers for label in tier.get("labels") or [] if label.get("key")]

    return html, keybindings


def _process_tiers(tiers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Process tier definitions, assigning colors and normalizing fields.

    Args:
        tiers: Raw tier configuration list

    Returns:
        Processed tier list with normalized fields
    """
    processed = []
    color_index = 0

    for tier in tiers:
        tier_data = {
            "name": tier.get("name", f"tier_{len(processed)}"),
            "tier_type": tier.get("tier_type", "independent").lower(),
            "parent_tier": tier.get("parent_tier", None),
            "constraint_type": tier.get("constraint_type", "none").lower(),
            "description": tier.get("description", ""),
            "linguistic_type": tier.get("linguistic_type"),
            # A point tier marks instants (Praat's TextTier: ToBI tones, break
            # indices) instead of intervals. Its annotations have
            # start_time == end_time.
            "point": tier.get("point", False),
            "labels": [],
        }
        if not isinstance(tier_data["point"], bool):
            raise ValueError(
                f"Tier '{tier_data['name']}' has point: {tier_data['point']!r}; "
                f"use true or false")

        # Validate tier_type
        if tier_data["tier_type"] not in ("independent", "dependent"):
            raise ValueError(
                f"Tier '{tier_data['name']}' has invalid tier_type: {tier_data['tier_type']}"
            )

        # Validate constraint_type
        if tier_data["constraint_type"] not in VALID_CONSTRAINT_TYPES:
            raise ValueError(
                f"Tier '{tier_data['name']}' has invalid constraint_type: {tier_data['constraint_type']}"
            )

        # Process labels
        raw_labels = tier.get("labels", [])
        for label in raw_labels:
            if isinstance(label, str):
                label_data = {
                    "name": label,
                    "color": DEFAULT_COLORS[color_index % len(DEFAULT_COLORS)],
                }
                color_index += 1
            elif isinstance(label, dict):
                label_data = {
                    "name": label.get("name", ""),
                    "color": label.get("color", DEFAULT_COLORS[color_index % len(DEFAULT_COLORS)]),
                    "description": label.get("description", ""),
                    "tooltip": label.get("tooltip", ""),
                }
                if not label.get("color"):
                    color_index += 1
            else:
                continue

            if label_data["name"]:
                tier_data["labels"].append(label_data)

        # value_type: text -- each annotation's content is typed text (a
        # gloss, a HamNoSys string), entered in a box for the selected
        # annotation, with optional suggestions from a lexicon. Labels are
        # optional; a text tier without them gets one, named after the tier,
        # so the annotation still has a colour and a label to export.
        value_type = tier.get("value_type", "text" if tier.get("music_role") in ("chord", "key")
                              else "label")
        if value_type not in ("label", "text"):
            raise ValueError(
                f"Tier '{tier_data['name']}' has value_type: {value_type!r}; use label or text")
        tier_data["value_type"] = value_type
        suggestions = tier.get("suggestions")
        if suggestions is not None:
            if value_type != "text":
                raise ValueError(f"Tier '{tier_data['name']}': suggestions need value_type: text")
            if not isinstance(suggestions, list) or not all(
                    isinstance(v, (str, int, float)) and not isinstance(v, bool) for v in suggestions):
                raise ValueError(f"Tier '{tier_data['name']}': suggestions must be a list of strings")
            tier_data["suggestions"] = [str(v) for v in suggestions]
        only = tier.get("suggestions_only", False)
        if not isinstance(only, bool):
            raise ValueError(f"Tier '{tier_data['name']}': suggestions_only must be true or false")
        if only and not tier_data.get("suggestions"):
            raise ValueError(f"Tier '{tier_data['name']}': suggestions_only needs a suggestions list")
        tier_data["suggestions_only"] = only
        if value_type == "text" and not tier_data["labels"]:
            tier_data["labels"].append({
                "name": tier_data["name"],
                "color": DEFAULT_COLORS[color_index % len(DEFAULT_COLORS)]})
            color_index += 1

        raw_labels = _apply_music_role(tier, tier_data, raw_labels)
        _apply_point_keys(tier, tier_data, raw_labels)

        processed.append(tier_data)

    return processed


#: Keys a point label may not take: the timeline's own shortcuts.
_RESERVED_POINT_KEYS = {" ", ",", ".", "Delete", "Backspace", "Escape"}


def _apply_music_role(tier: Dict[str, Any], tier_data: Dict[str, Any],
                      raw_labels: List[Any]) -> List[Any]:
    """Fill in and check a tier's ``music_role`` (see :mod:`potato.music`).

    ``beat`` is a point tier labelled ``downbeat`` (key ``d``, accented click)
    and ``beat`` (key ``b``) unless labels are given; ``chord`` and ``key`` are
    text tiers whose values are checked as chord or key symbols, offered the
    common symbols as suggestions; ``segment`` is an interval tier offered the
    usual section names unless labels are given. Returns the tier's label
    definitions, the defaults when a beat tier gives none."""
    from potato.music import MUSIC_ROLES
    from potato.music import harte
    role = tier.get("music_role")
    name = tier_data["name"]
    if role is None:
        return raw_labels
    if role not in MUSIC_ROLES:
        raise ValueError(f"Tier '{name}' has music_role: {role!r}; use one of "
                         f"{', '.join(MUSIC_ROLES)}")
    tier_data["music_role"] = role
    if role == "beat":
        if tier.get("point", True) is not True:
            raise ValueError(f"Tier '{name}': a beat tier marks instants, so it needs point: true")
        if tier_data["tier_type"] == "dependent":
            raise ValueError(f"Tier '{name}': a beat tier must be independent")
        tier_data["point"] = True
        if not raw_labels:
            raw_labels = [{"name": "downbeat", "key": "d", "accent": True, "color": "#C0392B"},
                          {"name": "beat", "key": "b", "color": "#2E86C1"}]
            tier_data["labels"] = [{"name": l["name"], "color": l["color"],
                                    "description": "", "tooltip": ""} for l in raw_labels]
        if "click" not in tier:
            tier_data["click"] = True
        return raw_labels
    if tier_data.get("point"):
        raise ValueError(f"Tier '{name}': a {role} tier holds intervals, so it cannot be a point tier")
    if role in ("chord", "key"):
        if tier.get("value_type", "text") != "text":
            raise ValueError(f"Tier '{name}': a {role} tier's values are typed symbols, "
                             f"so it needs value_type: text")
        tier_data["value_type"] = "text"
        tier_data["value_format"] = role
        if "suggestions" not in tier:
            tier_data["suggestions"] = list(harte.CHORD_SUGGESTIONS if role == "chord"
                                            else harte.KEY_SUGGESTIONS)
        if not tier_data["labels"]:
            tier_data["labels"].append({"name": name, "color": "#7D3C98" if role == "chord"
                                        else "#117A65"})
        for value in tier_data.get("suggestions") or []:
            problem = (harte.chord_problem if role == "chord" else harte.key_problem)(value)
            if problem:
                raise ValueError(f"Tier '{name}' suggests {value!r}: {problem}")
        return raw_labels
    # segment: section names, the usual ones unless the tier gives its own
    if tier_data.get("value_type") == "label" and not raw_labels:
        tier_data["labels"] = [{"name": n, "color": DEFAULT_COLORS[i % len(DEFAULT_COLORS)]}
                               for i, n in enumerate(harte.SEGMENT_LABELS)]
    return raw_labels


def _apply_point_keys(tier: Dict[str, Any], tier_data: Dict[str, Any],
                      raw_labels: List[Any]) -> None:
    """Carry a point tier's tap keys, click and accents to the page.

    On a point tier, a label may have a ``key``: pressing it while the
    timeline has focus places a point with that label at the playhead, so
    beats can be tapped in as the music plays. ``click: true`` plays a click
    on each point during playback, louder on a label with ``accent: true``."""
    name = tier_data["name"]
    click = tier.get("click", tier_data.get("click", False))
    if not isinstance(click, bool):
        raise ValueError(f"Tier '{name}': click must be true or false")
    if click and not tier_data.get("point"):
        raise ValueError(f"Tier '{name}': click plays on points, so it needs a point tier")
    tier_data["click"] = click
    by_name = {str(l.get("name")): l for l in raw_labels if isinstance(l, dict)}
    used = {}
    for label in tier_data["labels"]:
        raw = by_name.get(label["name"], {})
        key, accent = raw.get("key"), raw.get("accent", False)
        if not isinstance(accent, bool):
            raise ValueError(f"Tier '{name}' label '{label['name']}': accent must be true or false")
        if accent:
            label["accent"] = True
        if key is None:
            continue
        if not tier_data.get("point"):
            raise ValueError(f"Tier '{name}' label '{label['name']}': a key places a point, "
                             f"so it needs a point tier")
        if not isinstance(key, str) or len(key) != 1 or key in _RESERVED_POINT_KEYS:
            raise ValueError(f"Tier '{name}' label '{label['name']}': key must be one "
                             f"character other than space, comma and period")
        if key.lower() in used:
            raise ValueError(f"Tier '{name}': labels '{used[key.lower()]}' and "
                             f"'{label['name']}' share the key {key!r}")
        used[key.lower()] = label["name"]
        label["key"] = key


def check_point_keys(tiers: List[Dict[str, Any]]) -> None:
    """Refuse two processed tiers whose labels share a tap key: one key press
    places one point."""
    keys: Dict[str, str] = {}
    for tier in tiers:
        for label in tier.get("labels") or []:
            key = label.get("key")
            if key is None:
                continue
            if key.lower() in keys:
                raise ValueError(f"The key {key!r} places points on both '{keys[key.lower()]}' "
                                 f"and '{tier['name']}'; give each its own key")
            keys[key.lower()] = tier["name"]


def _validate_tier_structure(tiers: List[Dict[str, Any]]) -> None:
    """
    Validate the tier hierarchy structure.

    Args:
        tiers: Processed tier list

    Raises:
        ValueError: If structure is invalid
    """
    tier_names = {t["name"] for t in tiers}
    point_tiers = {t["name"] for t in tiers if t.get("point")}
    check_point_keys(tiers)

    for tier in tiers:
        if tier.get("point") and tier["tier_type"] == "dependent":
            raise ValueError(
                f"Point tier '{tier['name']}' must be independent: a point has no "
                f"duration to fit inside a parent annotation")
        if tier.get("parent_tier") in point_tiers:
            raise ValueError(
                f"Tier '{tier['name']}' cannot depend on point tier "
                f"'{tier['parent_tier']}': a point has no duration to subdivide")
        # Check dependent tier requirements
        if tier["tier_type"] == "dependent":
            if not tier.get("parent_tier"):
                raise ValueError(
                    f"Dependent tier '{tier['name']}' must have a parent_tier"
                )
            if tier["parent_tier"] not in tier_names:
                raise ValueError(
                    f"Tier '{tier['name']}' references unknown parent '{tier['parent_tier']}'"
                )
            if tier["parent_tier"] == tier["name"]:
                raise ValueError(
                    f"Tier '{tier['name']}' cannot be its own parent"
                )

    # Check for cycles
    def has_cycle(tier_name: str, visited: set) -> bool:
        if tier_name in visited:
            return True
        visited.add(tier_name)
        tier = next((t for t in tiers if t["name"] == tier_name), None)
        if tier and tier.get("parent_tier"):
            return has_cycle(tier["parent_tier"], visited)
        return False

    for tier in tiers:
        if has_cycle(tier["name"], set()):
            raise ValueError(f"Cycle detected in tier hierarchy involving '{tier['name']}'")


def _generate_tier_rows_html(
    schema_name: str,
    tiers: List[Dict[str, Any]],
    tier_height: int,
    show_tier_labels: bool,
    collapsed_tiers: List[str]
) -> str:
    """Generate HTML for tier rows."""
    rows = []

    for tier in tiers:
        tier_name = tier["name"]
        is_collapsed = tier_name in collapsed_tiers
        collapsed_class = "collapsed" if is_collapsed else ""
        indent_class = "tier-dependent" if tier["tier_type"] == "dependent" else ""
        if tier.get("point"):
            indent_class += " tier-point"

        row_html = f'''
        <div class="tier-row {indent_class} {collapsed_class}"
             data-tier="{escape_html_content(tier_name)}"
             data-tier-type="{escape_html_content(tier['tier_type'])}"
             data-parent-tier="{escape_html_content(tier.get('parent_tier') or '')}"
             data-constraint-type="{escape_html_content(tier.get('constraint_type', 'none'))}"
             data-point="{'true' if tier.get('point') else 'false'}"
             style="height: {tier_height}px;">
'''

        if show_tier_labels:
            row_html += f'''
            <div class="tier-label" title="{escape_html_content(tier.get('description', ''))}">
                <span class="tier-name">{escape_html_content(tier_name)}</span>
                <button type="button" class="tier-collapse-btn" data-tier="{escape_html_content(tier_name)}">
                    <i class="fas fa-chevron-{'up' if is_collapsed else 'down'}"></i>
                </button>
            </div>
'''

        row_html += f'''
            <div class="tier-canvas-container">
                <canvas class="tier-canvas" id="tier-canvas-{escape_html_content(schema_name)}-{escape_html_content(tier_name)}"></canvas>
            </div>
        </div>
'''
        rows.append(row_html)

    return "\n".join(rows)


def _generate_tier_selector_html(tiers: List[Dict[str, Any]]) -> str:
    """Generate HTML for tier selector dropdown."""
    options = []
    for tier in tiers:
        indent = "&nbsp;&nbsp;" if tier["tier_type"] == "dependent" else ""
        tier_type_indicator = " (→)" if tier["tier_type"] == "dependent" else ""
        if tier.get("point"):
            tier_type_indicator = " (points)"
        options.append(
            f'<option value="{escape_html_content(tier["name"])}">'
            f'{indent}{escape_html_content(tier["name"])}{tier_type_indicator}</option>'
        )
    return "\n".join(options)


def _generate_media_element(schema_name: str, media_type: str) -> str:
    """Generate the media player element (audio or video)."""
    if media_type == "video":
        return f'''
        <video id="media-{escape_html_content(schema_name)}"
               class="tiered-media-player tiered-video-player"
               controls preload="metadata">
            <!-- Source set by JavaScript -->
            Your browser does not support the video element.
        </video>
'''
    else:
        # Audio (default)
        return f'''
        <audio id="media-{escape_html_content(schema_name)}"
               class="tiered-media-player tiered-audio-player"
               controls preload="metadata">
            <!-- Source set by JavaScript -->
            Your browser does not support the audio element.
        </audio>
'''


def _generate_point_controls(schema_name: str, tiers: List[Dict[str, Any]]) -> str:
    """A click toggle when a point tier clicks, and buttons that move every
    point of the active point tier earlier or later, to line tapped beats up
    with the audio after the fact (tapping lags by the listener's reaction
    and the output latency)."""
    if not any(t.get("point") for t in tiers):
        return ""
    sid = escape_html_content(schema_name)
    html = ""
    if any(t.get("click") for t in tiers):
        html += f'''
        <button type="button" class="btn btn-sm btn-outline-secondary tier-click-toggle"
                id="click-{sid}" aria-pressed="true" title="Play a click on each beat">
            Click on
        </button>
'''
    html += f'''
        <div class="tier-shift-control" id="shift-{sid}" hidden>
            <span class="tier-shift-label">Shift points</span>
            <button type="button" class="btn btn-sm btn-outline-secondary tier-shift-btn"
                    data-shift-ms="-10" title="Move every point of the active tier 10 ms earlier">&minus;10 ms</button>
            <button type="button" class="btn btn-sm btn-outline-secondary tier-shift-btn"
                    data-shift-ms="10" title="Move every point of the active tier 10 ms later">+10 ms</button>
        </div>
'''
    return html


def _generate_playback_controls(
    schema_name: str,
    playback_rate_control: bool,
    zoom_enabled: bool
) -> str:
    """Generate playback and zoom controls HTML."""
    controls = []

    if playback_rate_control:
        controls.append(f'''
        <div class="playback-rate-control">
            <label for="rate-{escape_html_content(schema_name)}">Speed:</label>
            <select id="rate-{escape_html_content(schema_name)}" class="playback-rate-select">
                <option value="0.25">0.25x</option>
                <option value="0.5">0.5x</option>
                <option value="0.75">0.75x</option>
                <option value="1" selected>1x</option>
                <option value="1.25">1.25x</option>
                <option value="1.5">1.5x</option>
                <option value="2">2x</option>
            </select>
        </div>
''')

    if zoom_enabled:
        controls.append(f'''
        <div class="zoom-control">
            <button type="button" class="btn btn-sm btn-outline-secondary zoom-in-btn"
                    id="zoom-in-{escape_html_content(schema_name)}" title="Zoom in">
                <i class="fas fa-search-plus"></i>
            </button>
            <button type="button" class="btn btn-sm btn-outline-secondary zoom-out-btn"
                    id="zoom-out-{escape_html_content(schema_name)}" title="Zoom out">
                <i class="fas fa-search-minus"></i>
            </button>
            <button type="button" class="btn btn-sm btn-outline-secondary zoom-fit-btn"
                    id="zoom-fit-{escape_html_content(schema_name)}" title="Fit to view">
                <i class="fas fa-expand"></i>
            </button>
        </div>
''')

    # Time display
    controls.append(f'''
        <div class="time-display" id="time-display-{escape_html_content(schema_name)}">
            <span class="current-time">00:00.000</span>
            <span class="time-separator">/</span>
            <span class="total-time">00:00.000</span>
        </div>
''')

    return "\n".join(controls)


#: The longest typed value a tier annotation keeps.
MAX_VALUE_CHARS = 10000


def answer_problem(scheme: Dict[str, Any], value: Any) -> Optional[str]:
    """Why a saved tiered_annotation answer's typed values cannot be stored,
    or None: a value must be text of at most ``MAX_VALUE_CHARS`` characters
    without control characters, and on a ``suggestions_only`` tier one of
    the tier's suggestions."""
    import json as _json
    import re as _re
    try:
        answer = _json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return None          # not JSON: the widget's own format checks own it
    annotations = answer.get("annotations") if isinstance(answer, dict) else None
    if not isinstance(annotations, dict):
        return None
    try:
        tiers = {t["name"]: t for t in _process_tiers(
            [t for t in scheme.get("tiers") or [] if isinstance(t, dict)])}
    except ValueError:
        return None
    control = _re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
    for tier_name, anns in annotations.items():
        tier = tiers.get(tier_name, {})
        for ann in anns if isinstance(anns, list) else []:
            if not isinstance(ann, dict) or ann.get("value") in (None, ""):
                continue
            text = ann["value"]
            if not isinstance(text, str):
                return f"a value on tier '{tier_name}' must be text"
            if len(text) > MAX_VALUE_CHARS:
                return f"a value on tier '{tier_name}' is longer than {MAX_VALUE_CHARS} characters"
            if control.search(text):
                return f"a value on tier '{tier_name}' contains control characters"
            if tier.get("suggestions_only") and text not in tier.get("suggestions", []):
                return f"'{text}' is not one of the values tier '{tier_name}' allows"
            problem = _symbol_problem(tier, text)
            if problem:
                return f"tier '{tier_name}', the annotation at {_where(ann)}: {problem}"
    return _symbolic_association_problem(tiers, annotations)


def _symbol_problem(tier: Dict[str, Any], text: str) -> Optional[str]:
    """Why a chord or key tier's value is not a chord or key, or None."""
    if tier.get("value_format") not in ("chord", "key"):
        return None
    from potato.music import harte
    check = harte.chord_problem if tier["value_format"] == "chord" else harte.key_problem
    return check(text)


def _where(ann: Dict[str, Any]) -> str:
    try:
        start, end = float(ann.get("start_time")) / 1000, float(ann.get("end_time")) / 1000
    except (TypeError, ValueError):
        return "an unknown time"
    return f"{start:.2f} s" if start == end else f"{start:.2f}-{end:.2f} s"


def clean_prefill(scheme: Dict[str, Any], answer: Any) -> Tuple[Any, List[str]]:
    """A pre-annotation with each chord or key value that is not a chord or
    key emptied, and a note per value emptied.

    A model or an imported file can carry a symbol the server would refuse
    ("Cmaj7"). Left in, it made every save of the item fail, whatever the
    annotator changed. Emptied, the span stays for the annotator to type."""
    if not isinstance(answer, dict) or not isinstance(answer.get("annotations"), dict):
        return answer, []
    try:
        tiers = {t["name"]: t for t in _process_tiers(
            [t for t in scheme.get("tiers") or [] if isinstance(t, dict)])}
    except ValueError:
        return answer, []
    notes: List[str] = []
    cleaned = dict(answer, annotations={})
    for tier_name, anns in answer["annotations"].items():
        tier = tiers.get(tier_name, {})
        out = []
        for ann in anns if isinstance(anns, list) else []:
            if isinstance(ann, dict) and isinstance(ann.get("value"), str) and ann["value"]:
                value = ann["value"].strip()
                if _symbol_problem(tier, value):
                    notes.append(f"tier '{tier_name}' at {_where(ann)}: {ann['value']!r} is not a "
                                 f"{tier.get('value_format')}; left for the annotator to type")
                    ann = dict(ann, value="")
                elif value != ann["value"]:
                    ann = dict(ann, value=value)
            out.append(ann)
        cleaned["annotations"][tier_name] = out
    return cleaned, notes


def _symbolic_association_problem(tiers: Dict[str, Any], annotations: Dict[str, Any]) -> Optional[str]:
    """A symbolic_association tier holds at most one child per parent, on the
    parent's time span (ELAN's Symbolic_Association, which the EAF export
    writes as a reference annotation with no times of its own)."""
    for tier_name, tier in tiers.items():
        if tier.get("constraint_type") != "symbolic_association":
            continue
        parents = {a.get("id"): a for a in annotations.get(tier.get("parent_tier")) or []
                   if isinstance(a, dict)}
        seen = set()
        for child in annotations.get(tier_name) or []:
            if not isinstance(child, dict):
                continue
            parent_id = child.get("parent_id")
            if not isinstance(parent_id, str) or parent_id not in parents:
                return f"an annotation on tier '{tier_name}' needs a parent on tier '{tier.get('parent_tier')}'"
            if parent_id in seen:
                return (f"a '{tier.get('parent_tier')}' annotation has two '{tier_name}' annotations; "
                        f"symbolic_association allows one")
            seen.add(parent_id)
            parent = parents[parent_id]
            if (child.get("start_time"), child.get("end_time")) != (
                    parent.get("start_time"), parent.get("end_time")):
                return (f"an annotation on tier '{tier_name}' must share its parent's time span "
                        f"(symbolic_association)")
    return None
