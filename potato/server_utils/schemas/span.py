"""
Span Layout
"""

import logging
from collections.abc import Mapping
from collections import defaultdict
from potato.ai.ai_help_wrapper import get_ai_wrapper, get_dynamic_ai_help
from potato.server_utils.config_module import config
from .identifier_utils import (
    safe_generate_layout,
    generate_element_identifier,
    generate_validation_attribute,
    escape_html_content,
    generate_layout_attributes,
    display_label_text,
    bad_text_label_content
)


# Absolute, package-qualified: the bare `from item_state_management import ...`
# form only resolves when potato/ itself is on sys.path (flask_server inserts it),
# so `python -m potato.validate_cli` and the console script both died importing
# the registry. It also risked a second SpanAnnotation class with a distinct
# identity from the one flask_server imports.
from potato.item_state_management import SpanAnnotation

logger = logging.getLogger(__name__)

SPAN_COLOR_PALETTE = [
    "(110, 86, 207)",   # Primary purple #6E56CF
    "(239, 68, 68)",    # Destructive red #EF4444
    "(113, 113, 122)",  # Gray #71717A
    "(245, 158, 11)",   # Amber #F59E0B
    "(16, 185, 129)",   # Success green #10B981
    "(59, 130, 246)",   # Blue #3B82F6
    "(220, 38, 38)",    # Red #DC2626
    "(139, 92, 246)",   # Purple #8B5CF6
    "(156, 163, 175)",  # Light gray #9CA3AF
    "(107, 114, 128)",  # Medium gray #6B7280
    "(55, 65, 81)",     # Dark gray #374151
    "(249, 115, 22)",   # Orange #F97316
    "(6, 182, 212)",    # Cyan #06B6D4
    "(236, 72, 153)",   # Pink #EC4899
    "(5, 150, 105)",    # Dark green #059669
    "(124, 58, 237)",   # Violet #7C3AED
    "(22, 163, 74)",    # Green #16A34A
    "(234, 88, 12)",    # Dark orange #EA580C
    "(37, 99, 235)",    # Blue #2563EB
    "(127, 29, 29)",    # Dark red #7F1D1D
    "(168, 85, 247)",   # Purple #A855F7
    "(34, 197, 94)",    # Green #22C55E
]

span_counter = 0
SPAN_COLOR_PALETTE_LENGTH = len(SPAN_COLOR_PALETTE)


def reset_span_counter():
    """Reset the span color counter to 0. Used for test isolation."""
    global span_counter
    span_counter = 0

def get_span_color(schema, span_label):
    """
    Returns the color of a span with this label as a string with an RGB triple
    in parentheses, or None if the span is unmapped.
    """

    if "ui" not in config or "spans" not in config["ui"]:
        return None

    span_ui = config["ui"]["spans"]

    if "span_colors" not in span_ui:
        return None

    if schema in span_ui["span_colors"]:
        schema_colors = span_ui["span_colors"][schema]
        if span_label in schema_colors:
            return schema_colors[span_label]

    return None


def parse_rgb_triple(color):
    """Parse a colour into the ``(r, g, b)`` string span colours are stored in.

    Hex and ``rgb()`` forms are accepted because that is what people write, but
    neither can be stored raw: the span chip builds its CSS as
    ``"rgb" + color``, so a ``#ffcc00`` in the registry renders as
    ``rgb#ffcc00`` and the chip loses its colour entirely.

    Returns "" for something unreadable. Pure -- no logging -- so config
    validation can call it and report on its own logger.
    """
    value = str(color or "").strip()
    if not value:
        return ""
    if value.startswith("(") and value.endswith(")"):
        parts = [p.strip() for p in value[1:-1].split(",")]
        if len(parts) == 3:
            try:
                r, g, b = (int(float(p)) for p in parts)
                return f"({r}, {g}, {b})"
            except ValueError:
                return ""
        return ""
    if value.startswith("#"):
        digits = value[1:]
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        if len(digits) == 6:
            try:
                r, g, b = (int(digits[i:i + 2], 16) for i in (0, 2, 4))
                return f"({r}, {g}, {b})"
            except ValueError:
                return ""
        return ""
    if value.lower().startswith(("rgb(", "rgba(")):
        try:
            inner = value[value.index("(") + 1:value.rindex(")")]
        except ValueError:
            return ""
        parts = [p.strip() for p in inner.split(",")]
        if len(parts) >= 3:
            try:
                r, g, b = (int(float(p)) for p in parts[:3])
                return f"({r}, {g}, {b})"
            except ValueError:
                return ""
    return ""


def to_rgb_triple(color, context=""):
    """parse_rgb_triple, warning when the colour is unreadable.

    Returns "" so the caller falls back to the palette rather than emitting
    broken CSS.
    """
    triple = parse_rgb_triple(color)
    if not triple and str(color or "").strip():
        logger.warning(
            "Ignoring unreadable color %r%s; falling back to the palette. "
            "Write it as '#rrggbb', 'rgb(r, g, b)' or '(r, g, b)'.",
            color, f" for {context}" if context else "")
    return triple


def set_span_color(schema, span_label, color):
    """
    Sets the color of a span with this label as a string with an RGB triple in parentheses.

    :color: a string containing an RGB triple in parentheses
    """
    if "ui" not in config:
        ui = {}
        config["ui"] = ui
    else:
        ui = config["ui"]

    if "spans" not in ui:
        span_ui = {}
        ui["spans"] = span_ui
    else:
        span_ui = ui["spans"]

    if "span_colors" not in span_ui:
        span_colors = defaultdict(dict)
        span_ui["span_colors"] = span_colors
    else:
        span_colors = span_ui["span_colors"]

    # Ensure the schema key exists (span_colors may be a regular dict, not defaultdict)
    if schema not in span_colors:
        span_colors[schema] = {}
    span_colors[schema][span_label] = color

def _generate_span_layout_internal(annotation_scheme, horizontal=False):
    """
    Internal function to generate span layout after validation.

    Configuration options:
        allow_discontinuous (bool): Enable discontinuous span selection via Ctrl/Cmd+click.
            When enabled, users can hold Ctrl (Windows/Linux) or Cmd (Mac) and click to
            add additional non-contiguous text ranges to an existing span annotation.
            Default: false

        entity_linking (dict): Configuration for knowledge base entity linking.
            When enabled, users can link annotated spans to external knowledge bases
            like Wikidata or UMLS. Configuration options:
            - enabled (bool): Whether entity linking is enabled. Default: false
            - knowledge_bases (list): List of KB configurations, each with:
              - name (str): Display name for the KB
              - type (str): KB type ("wikidata", "umls", "rest")
              - api_key (str): Optional API key for authenticated services
              - language (str): Language code for results. Default: "en"
            - auto_search (bool): Automatically search when span is created. Default: true
            - required (bool): Require entity link before saving span. Default: false

            Example:
                entity_linking:
                  enabled: true
                  knowledge_bases:
                    - name: wikidata
                      type: wikidata
                      language: en
                    - name: umls
                      type: umls
                      api_key: ${UMLS_API_KEY}
                  auto_search: true
                  required: false
    """
    import json as json_module

    # Initialize form wrapper
    scheme_name = annotation_scheme["name"]

    # Get target_field for multi-span support (optional)
    target_field = annotation_scheme.get("target_field", "")
    target_field_attr = f' data-target-field="{escape_html_content(target_field)}"' if target_field else ""

    # Check for discontinuous span support
    allow_discontinuous = annotation_scheme.get("allow_discontinuous", False)
    discontinuous_attr = ' data-allow-discontinuous="true"' if allow_discontinuous else ""

    # Check for entity linking support
    entity_linking = annotation_scheme.get("entity_linking", {})
    entity_linking_enabled = entity_linking.get("enabled", False)
    entity_linking_attr = ""
    if entity_linking_enabled:
        # Serialize entity_linking config to JSON for frontend
        el_config = {
            "enabled": True,
            "knowledge_bases": entity_linking.get("knowledge_bases", []),
            "auto_search": entity_linking.get("auto_search", True),
            "required": entity_linking.get("required", False),
            "multi_select": entity_linking.get("multi_select", False)
        }
        el_json = json_module.dumps(el_config)
        entity_linking_attr = f' data-entity-linking=\'{escape_html_content(el_json)}\''

    # Per-span attributes (a claim's stance): the object_attributes block,
    # normalized here and handed to span-attributes.js as JSON.
    span_attribute_defs = []
    span_attributes_attr = ""
    if annotation_scheme.get("attributes"):
        from .object_attributes import normalize_attributes
        attr_label_names = [l if isinstance(l, str) else (l or {}).get("name")
                            for l in annotation_scheme.get("labels") or []]
        span_attribute_defs = normalize_attributes(
            annotation_scheme["attributes"], [str(n) for n in attr_label_names],
            scheme_name)
        span_attributes_attr = (f' data-span-attributes="'
                                f'{escape_html_content(json_module.dumps(span_attribute_defs))}"')

    # Check for show_span_labels option (default: true)
    show_span_labels = annotation_scheme.get("show_span_labels", True)
    show_labels_attr = '' if show_span_labels else ' data-show-span-labels="false"'

    # Get layout attributes for grid positioning
    layout_attrs = generate_layout_attributes(annotation_scheme)

    schematic = f"""
    <form id="{escape_html_content(scheme_name)}" class="annotation-form span shadcn-span-container" data-annotation-type="span" data-schema-name="{escape_html_content(scheme_name)}" action="javascript:void(0)" data-annotation-id="{escape_html_content(str(annotation_scheme.get("annotation_id", "")))}"{target_field_attr}{discontinuous_attr}{entity_linking_attr}{span_attributes_attr}{show_labels_attr} {layout_attrs}>
            {get_ai_wrapper()}
        <fieldset schema="{escape_html_content(scheme_name)}">
            <legend class="shadcn-span-title">{escape_html_content(annotation_scheme["description"])}</legend>
            {"<div class='discontinuous-hint'>Hold Ctrl/Cmd + select to add additional text to this span</div>" if allow_discontinuous else ""}
            {"<div class='entity-linking-hint'>Click the link icon on spans to connect to knowledge base entities</div>" if entity_linking_enabled else ""}
            <div class="shadcn-span-options"{f' style="grid-template-columns: repeat({int(annotation_scheme["columns"])}, 1fr)"' if annotation_scheme.get("columns") else ""}>
    """

    if isinstance(annotation_scheme["labels"], list) and len(annotation_scheme["labels"]) > 0:
        labels = annotation_scheme["labels"]
    elif annotation_scheme.get("label_source") and not annotation_scheme["labels"]:
        labels = []  # picker only: chips come from the ontology search
    else:
        labels = [annotation_scheme["labels"]]

    # Initialize keyboard shortcuts
    key2label = {}
    label2key = {}
    key_bindings = []
    span_title = annotation_scheme.get("title", "")

    # Check for pre-allocated keys from the centralized allocator
    allocated_keys = annotation_scheme.get("_allocated_keys", None)
    allocated_map = {}
    if allocated_keys:
        for entry in allocated_keys:
            if entry.get("key"):
                allocated_map[entry["label"]] = entry["key"]

    # Setup validation
    validation = generate_validation_attribute(annotation_scheme)
    span_color = "var(--primary-color)"

    # Generate checkbox inputs for each label
    for i, label_data in enumerate(labels, 1):
        # Extract label information
        if isinstance(label_data, str):
            label = label_data
            key_value = label  # Use label name as value
            tooltip = ""
        else:
            label = label_data["name"]
            key_value = label_data.get("key_value", label)
            tooltip = _generate_tooltip(label_data)

        # Check for color mappings.
        #
        # An inline `color` on the label outranks the palette, and has to be
        # recorded through set_span_color like any other colour. Without that,
        # the generator auto-assigned a palette colour and wrote it into
        # `ui.spans.span_colors`, which /api/colors reads before it looks at
        # inline colours and only fills a label it has not already seen. The
        # inline colour was parsed and then masked by a palette entry the
        # generator had just invented. The author's config had no `ui` block;
        # this code created one.
        inline_color = (label_data.get("color")
                        if isinstance(label_data, dict) else None)
        custom_color = get_span_color(scheme_name, label)
        inline_triple = to_rgb_triple(
            inline_color, f"{scheme_name}:{label}") if inline_color else ""
        if inline_triple:
            span_color = inline_triple
            set_span_color(scheme_name, label, span_color)
        elif custom_color:
            span_color = custom_color
        else:
            # Assign a color from palette
            global span_counter
            idx = span_counter % SPAN_COLOR_PALETTE_LENGTH
            span_color = SPAN_COLOR_PALETTE[idx]
            span_counter += 1
            set_span_color(scheme_name, label, span_color)

        # An explicit key_value, as radio and multiselect honour it. Only the
        # allocator used to read it, and the allocator runs only for schemes
        # with sequential keys, so on any other span scheme the documented
        # key_value did nothing.
        if isinstance(label_data, Mapping) and label_data.get("key_value") is not None \
                and label not in allocated_map:
            # Lowercase: shortcuts are matched without case.
            shortcut_key = str(label_data["key_value"]).lower()
            if shortcut_key in key2label:
                logger.warning(
                    f"Keyboard input conflict in '{scheme_name}': key '{shortcut_key}' is "
                    f"already bound to '{key2label[shortcut_key]}', so '{label}' gets no shortcut")
            else:
                key2label[shortcut_key] = label
                label2key[label] = shortcut_key
                key_bindings.append((shortcut_key, f"{scheme_name}: {label}"))

        # Handle keybinding allocation
        if label in allocated_map and label not in label2key:
            shortcut_key = allocated_map[label]
            key2label[shortcut_key] = label
            label2key[label] = shortcut_key
            key_bindings.append((shortcut_key, f"{scheme_name}: {label}"))
        elif not allocated_keys and label not in label2key:
            # Fallback: sequential key bindings when no allocator was used
            if (
                "sequential_key_binding" in annotation_scheme
                and annotation_scheme["sequential_key_binding"]
                and len(annotation_scheme["labels"]) <= 10
                and str(i % 10) not in key2label
            ):
                shortcut_key = str(i % 10)
                key2label[shortcut_key] = label
                label2key[label] = shortcut_key
                key_bindings.append((shortcut_key, f"{scheme_name}: {label}"))

        # Format label content.
        #
        # `displaying_score` prefixes the chip with the keyboard shortcut, the
        # way radio does. It used to interpolate `key_value`, which for a plain
        # string label IS the label -- so every chip read "Defect.Defect", on
        # the picker the annotator reads before every selection. Use the key
        # actually allocated, and fall back to the label's position; with
        # neither, show no prefix rather than a doubled name.
        visible = display_label_text(label_data, annotation_scheme)
        if annotation_scheme.get("displaying_score"):
            prefix = label2key.get(label) or (str(i) if len(labels) <= 10 else "")
            label_content = f"{prefix}. {visible}" if prefix else visible
        else:
            label_content = visible

        # Generate name with span prefix so ingestion code can skip this
        name_with_span = f"span_label:::{scheme_name}"

        # `abbreviation` is the text of the chip over a span; span-core.js
        # reads it from this checkbox. It used to be read into a variable
        # nothing used.
        abbreviation_attr = ""
        if isinstance(label_data, Mapping) and label_data.get("abbreviation"):
            abbreviation_attr = f'data-abbreviation="{escape_html_content(str(label_data["abbreviation"]))}"'

        # Use label as title if span_title is empty
        effective_title = span_title if span_title else label

        # What the page's key handler matches on. Without it no span shortcut,
        # allocated or explicit, did anything.
        data_key_attr = (f'data-key="{escape_html_content(label2key[label])}"'
                         if label in label2key else "")

        schematic += f"""
            <div class="shadcn-span-option">
                <input class="{escape_html_content(scheme_name)} shadcn-span-checkbox"
                       for_span="true"
                       type="checkbox"
                       id="{escape_html_content(scheme_name)}_{escape_html_content(label)}"
                       name="{escape_html_content(name_with_span)}"
                       value="{escape_html_content(key_value)}"
                       onclick="onlyOne(this); changeSpanLabel(this, '{escape_html_content(scheme_name)}', '{escape_html_content(label)}', '{escape_html_content(effective_title)}', '{escape_html_content(span_color)}', '{escape_html_content(target_field)}');"
                       data-target-field="{escape_html_content(target_field)}"
                       {data_key_attr} {abbreviation_attr}
                       validation="{validation}">
                <label for="{escape_html_content(scheme_name)}_{escape_html_content(label)}" class="shadcn-span-label" {tooltip}>
                    <span style="background-color:rgb{span_color.replace(')', ',0.4)')};">{escape_html_content(label_content)}</span>
                </label>
            </div>
        """

    schematic += "</div>"

    # Add optional bad text option
    bad_text_content = bad_text_label_content(annotation_scheme)
    if bad_text_content:
        bad_text_identifiers = generate_element_identifier(annotation_scheme['name'], "bad_text", "checkbox")

        schematic += f"""
            <div class="shadcn-span-bad-text">
                <input class="{bad_text_identifiers['schema']} shadcn-span-checkbox"
                       for_span="true"
                       type="checkbox"
                       id="{bad_text_identifiers['id']}"
                       name="{bad_text_identifiers['name']}"
                       value="0"
                       onclick="onlyOne(this)"
                       validation="{validation}">
                <label for="{bad_text_identifiers['id']}" class="shadcn-span-label">
                    {escape_html_content(bad_text_content)}
                </label>
            </div>
        """

        if (
            "sequential_key_binding" in annotation_scheme
            and annotation_scheme["sequential_key_binding"]
            and len(annotation_scheme["labels"]) <= 10
        ):
            key_bindings.append((0, f"{scheme_name}: {bad_text_content}"))

    # Ontology-backed labels (label_source): the term search box.
    from potato.ontology.picker import picker_html
    schematic += picker_html(annotation_scheme)

    # The panel that edits the selected span's attributes (span-attributes.js).
    if span_attribute_defs:
        from .object_attributes import panel_html
        schematic += panel_html(escape_html_content(scheme_name), span_attribute_defs, "span",
                                "Span attributes")

    schematic += "</fieldset></form>"
    return schematic, key_bindings

def _generate_tooltip(label_data):
    """
    Generate tooltip HTML attribute from label data.

    Args:
        label_data (dict): Label configuration containing tooltip information

    Returns:
        str: Tooltip HTML attribute or empty string if no tooltip
    """
    tooltip_text = ""
    if "tooltip" in label_data:
        tooltip_text = label_data["tooltip"]
    elif "tooltip_file" in label_data:
        try:
            with open(label_data["tooltip_file"], "rt", encoding="utf-8") as f:
                tooltip_text = "".join(f.readlines())
        except Exception as e:
            logger.error(f"Failed to read tooltip file: {e}")
            return ""

    if tooltip_text:
        escaped_tooltip = escape_html_content(tooltip_text)
        return f'data-toggle="tooltip" data-html="true" data-placement="top" title="{escaped_tooltip}"'
    return ""


def generate_span_layout(annotation_scheme, horizontal=False):
    """
    Generate span layout HTML for the given annotation scheme.

    Args:
        annotation_scheme (dict): The annotation scheme configuration
        horizontal (bool): Whether to display horizontally

    Returns:
        tuple: (HTML string, key bindings list)
    """
    return safe_generate_layout(annotation_scheme, _generate_span_layout_internal, horizontal)


def render_span_annotations(text, span_annotations, target_field=None, markup=False):
    """
    Render span annotations into HTML with boundary-based algorithm.
    Supports discontinuous spans with additional_parts.

    Args:
        text (str): The original text to annotate. With ``markup=True`` it is
            sanitized HTML and span offsets count its rendered characters
            (see span_text.dom_to_markup_offsets); otherwise it is plain text.
        span_annotations: Dictionary of span_id -> span data, or list of SpanAnnotation objects,
                         or field-keyed dict: {field_key: [span_list]}
        target_field (str, optional): Filter spans to only those targeting this field
    Returns:
        str: HTML with span annotations rendered
    """
    if not span_annotations:
        return text

    # Handle field-keyed format for multi-span mode: {field_key: [spans]}
    if isinstance(span_annotations, dict):
        # Check if this is a field-keyed dict (values are lists)
        first_value = next(iter(span_annotations.values()), None)
        if isinstance(first_value, list):
            # Field-keyed format - extract spans for target_field
            if target_field:
                field_spans = span_annotations.get(target_field, [])
                return render_span_annotations(text, field_spans, target_field=None, markup=markup)
            else:
                # No target field specified, flatten all spans
                all_spans = []
                for field_spans in span_annotations.values():
                    all_spans.extend(field_spans)
                return render_span_annotations(text, all_spans, target_field=None, markup=markup)

        # Regular dict format: span_id -> span_data
        sorted_spans = sorted(
            span_annotations.items(),
            key=lambda x: x[1].get('start', 0)
        )
    else:
        # Convert list of SpanAnnotation objects to list of tuples
        spans_as_tuples = []
        for span in span_annotations:
            if hasattr(span, 'get_id'):
                # SpanAnnotation object with methods
                # Filter by target_field if specified
                span_target = span.get_target_field() if hasattr(span, 'get_target_field') else None
                if target_field and span_target and span_target != target_field:
                    continue  # Skip spans not targeting this field

                span_id = span.get_id()
                # Get additional_parts for discontinuous spans
                additional_parts = []
                if hasattr(span, 'get_additional_parts'):
                    additional_parts = span.get_additional_parts() or []
                elif hasattr(span, 'additional_parts'):
                    additional_parts = getattr(span, 'additional_parts', []) or []

                # Get KB entity linking data
                kb_id = None
                kb_source = None
                kb_label = None
                if hasattr(span, 'get_kb_id'):
                    kb_id = span.get_kb_id()
                    kb_source = span.get_kb_source() if hasattr(span, 'get_kb_source') else None
                    kb_label = span.get_kb_label() if hasattr(span, 'get_kb_label') else None
                elif hasattr(span, 'kb_id'):
                    kb_id = getattr(span, 'kb_id', None)
                    kb_source = getattr(span, 'kb_source', None)
                    kb_label = getattr(span, 'kb_label', None)

                span_data = {
                    'schema': span.get_schema() if hasattr(span, 'get_schema') else getattr(span, 'schema', ''),
                    'name': span.get_name() if hasattr(span, 'get_name') else getattr(span, 'name', ''),
                    'title': span.get_title() if hasattr(span, 'get_title') else getattr(span, 'title', ''),
                    'start': span.get_start() if hasattr(span, 'get_start') else getattr(span, 'start', 0),
                    'end': span.get_end() if hasattr(span, 'get_end') else getattr(span, 'end', 0),
                    'target_field': span_target,
                    'additional_parts': additional_parts,
                    'kb_id': kb_id,
                    'kb_source': kb_source,
                    'kb_label': kb_label,
                }
            elif isinstance(span, dict):
                # Filter by target_field if specified
                span_target = span.get('target_field')
                if target_field and span_target and span_target != target_field:
                    continue  # Skip spans not targeting this field

                span_id = span.get('id', f"span_{span.get('start', 0)}_{span.get('end', 0)}")
                span_data = span
            else:
                continue
            spans_as_tuples.append((span_id, span_data))
        sorted_spans = sorted(spans_as_tuples, key=lambda x: x[1].get('start', 0))

    # Create boundary points (including additional_parts for discontinuous spans)
    boundaries = []
    for span_id, span_data in sorted_spans:
        # Add primary span boundaries
        boundaries.append((span_data['start'], 'start', span_id, span_data))
        boundaries.append((span_data['end'], 'end', span_id, span_data))

        # Add boundaries for additional parts (discontinuous spans)
        additional_parts = span_data.get('additional_parts', [])
        for part in additional_parts:
            # Create a modified span_data for this part that includes discontinuous marker
            part_data = span_data.copy()
            part_data['_is_discontinuous_part'] = True
            boundaries.append((part['start'], 'start', span_id, part_data))
            boundaries.append((part['end'], 'end', span_id, part_data))

    # Where a text offset falls in the string being marked up. Plain text maps
    # one to one; sanitized HTML skips tags and counts an entity as the one
    # character it shows.
    if markup:
        from potato.server_utils.span_text import dom_to_markup_offsets
        open_at, close_at = dom_to_markup_offsets(text)
        n_chars = len(open_at) - 1

        def to_markup(pos, boundary_type):
            pos = max(0, min(int(pos), n_chars))
            return open_at[pos] if boundary_type == 'start' else close_at[pos]
    else:
        def to_markup(pos, boundary_type):
            return pos

    # Sort boundaries by position; at one position, close before opening so
    # adjacent spans do not nest.
    boundaries.sort(key=lambda x: (x[0], 0 if x[1] == 'end' else 1))

    def open_tag(span_id, span_data):
        color = get_span_color(span_data['schema'], span_data['name'])
        if not color:
            color = "(128, 128, 128)"  # Default gray
        color_parts = color.strip("()").split(", ")
        r, g, b = int(color_parts[0]), int(color_parts[1]), int(color_parts[2])
        hex_color = f"#{r:02x}{g:02x}{b:02x}66"  # 66 = 40% alpha to match label background
        target_attr = (f' data-target-field="{escape_html_content(span_data.get("target_field", ""))}"'
                       if span_data.get("target_field") else "")
        is_discontinuous = span_data.get('_is_discontinuous_part', False) or len(span_data.get('additional_parts', [])) > 0
        discontinuous_class = ' discontinuous-part' if is_discontinuous else ''
        discontinuous_attr = ' data-discontinuous="true"' if is_discontinuous else ""
        kb_id = span_data.get('kb_id', '')
        kb_source = span_data.get('kb_source', '')
        kb_label = span_data.get('kb_label', '')
        kb_attr = ""
        kb_class = ""
        if kb_id:
            kb_attr = f' data-kb-id="{escape_html_content(kb_id)}" data-kb-source="{escape_html_content(kb_source)}"'
            if kb_label:
                kb_attr += f' data-kb-label="{escape_html_content(kb_label)}"'
            kb_class = ' has-entity-link'
        return (f'<span class="span-highlight{discontinuous_class}{kb_class}" '
                f'data-annotation-id="{escape_html_content(str(span_id))}" '
                f'data-label="{escape_html_content(str(span_data["name"]))}" '
                f'schema="{escape_html_content(str(span_data["schema"]))}"'
                f'{target_attr}{discontinuous_attr}{kb_attr} style="background-color: {hex_color};">')

    # Build the rendered text. A span that ends while spans opened after it
    # are still open (PER 0-10, ORG 6-16: they cross) cannot close without
    # closing those too, so they are closed and reopened after it. Closing
    # "the innermost" instead rendered a crossing pair as one span inside the
    # other. Nested and disjoint spans still render as one element each.
    result = ""
    current = 0
    stack = []  # (span_id, span_data), in opening order

    for pos, boundary_type, span_id, span_data in boundaries:
        at = to_markup(pos, boundary_type)
        if at > current:
            result += text[current:at]
            current = at
        if boundary_type == 'start':
            stack.append((span_id, span_data))
            result += open_tag(span_id, span_data)
            continue
        part = span_data.get('_is_discontinuous_part', False)
        k = next((i for i in range(len(stack) - 1, -1, -1)
                  if stack[i][0] == span_id
                  and stack[i][1].get('_is_discontinuous_part', False) == part), None)
        if k is None:
            continue
        result += "</span>" * (len(stack) - k)
        del stack[k]
        result += "".join(open_tag(sid, sdata) for sid, sdata in stack[k:])

    # Add remaining text
    if current < len(text):
        result += text[current:]

    return result


def get_spans_for_field(span_annotations, target_field):
    """
    Extract spans for a specific target field from span annotations.

    Args:
        span_annotations: Span annotations in any format
        target_field: The field key to filter by

    Returns:
        List of spans targeting the specified field
    """
    if not span_annotations:
        return []

    # Handle field-keyed format
    if isinstance(span_annotations, dict):
        first_value = next(iter(span_annotations.values()), None)
        if isinstance(first_value, list):
            return span_annotations.get(target_field, [])

    # Handle list of SpanAnnotation objects
    result = []
    if isinstance(span_annotations, (list, tuple)):
        for span in span_annotations:
            if hasattr(span, 'get_target_field'):
                if span.get_target_field() == target_field:
                    result.append(span)
            elif isinstance(span, dict) and span.get('target_field') == target_field:
                result.append(span)

    return result