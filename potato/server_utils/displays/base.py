"""
Base Display Class

Provides a base class for custom display types that can be registered
as plugins. Third-party developers can extend this class to create
custom content renderers.

Usage:
    from potato.server_utils.displays.base import BaseDisplay

    class MyCustomDisplay(BaseDisplay):
        name = "my_custom"
        required_fields = ["key"]
        optional_fields = {"my_option": "default_value"}

        def render(self, field_config, data):
            return f'<div class="my-custom">{data}</div>'

Span Target Contract:
    If a display declares ``supports_span_target = True``, its ``render()``
    output MUST contain a ``.text-content`` wrapper when the field has
    ``span_target: true``.  Use the ``render_span_wrapper()`` helper:

        if field_config.get("span_target"):
            inner_html = self.render_span_wrapper(field_key, inner_html, plain_text)

    SpanManager (span-core.js) discovers span-target fields via:
        document.querySelectorAll('.display-field[data-span-target="true"]')
    then looks inside each for:
        field.querySelector('.text-content')
    If ``.text-content`` is missing, span annotation silently fails.

    See displays/ARCHITECTURE.md for the full contract.
"""

import json
import html as html_module
import logging
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional

logger = logging.getLogger(__name__)


class BaseDisplay(ABC):
    """
    Abstract base class for display type implementations.

    Subclasses must implement the `render` method and define
    class attributes for registration.

    Class Attributes:
        name: Unique identifier for this display type (e.g., "text", "image")
        required_fields: List of required configuration field names
        optional_fields: Dictionary of optional fields with their default values
        description: Human-readable description of this display type
        supports_span_target: Whether this type can be a span annotation target.
            If True, render() MUST produce a .text-content wrapper when
            field_config["span_target"] is True.  Use render_span_wrapper().
        lazy_populated: Whether this display's data field is populated after
            initial page load (e.g. ``interactive_chat`` writes its
            conversation only when the user finishes chatting with the
            agent_proxy). Set True to tell the ``instance_display`` validator
            that a missing data key for this field is an expected transient
            state, not a configuration error.
    """

    name: str = ""
    required_fields: List[str] = []
    optional_fields: Dict[str, Any] = {}
    description: str = ""
    supports_span_target: bool = False
    lazy_populated: bool = False

    @abstractmethod
    def render(self, field_config: Dict[str, Any], data: Any) -> str:
        """
        Render the content as HTML.

        Args:
            field_config: The field configuration from instance_display.fields
            data: The actual data value from the instance

        Returns:
            HTML string for rendering the content
        """
        pass

    def render_span_wrapper(self, field_key: str, inner_html: str, plain_text: str) -> str:
        """
        Wrap content in the standard .text-content div required by SpanManager.

        Call this from render() when field_config.get("span_target") is True.
        This ensures the HTML output satisfies the span annotation contract:
        - ``class="text-content"``
        - ``id="text-content-{field_key}"``
        - ``data-original-text="{escaped plain text}"``
        - ``padding-top: 24px`` (via style) for span label positioning

        Args:
            field_key: The field key (e.g., "conversation", "premise")
            inner_html: The HTML content to wrap
            plain_text: The plain text for offset-based span positioning.
                Must match the text extraction format in routes.py for this
                data type, or span offsets will misalign on reload.

        Returns:
            HTML string with the .text-content wrapper
        """
        escaped_text = html_module.escape(plain_text, quote=True)
        return (
            f'<div class="text-content" id="text-content-{html_module.escape(field_key, quote=True)}"'
            f' data-original-text="{escaped_text}"'
            f' style="position: relative; padding-top: 24px;">'
            f'{inner_html}'
            f'</div>'
        )

    def has_inline_label(self, field_config: Dict[str, Any]) -> bool:
        """
        Check if this display handles its own label rendering.

        If True, the registry will NOT add a label wrapper around the
        display container (avoiding duplicate labels).

        Override in subclasses where the display renders its own label
        (e.g., collapsible text with label in <summary>).

        Args:
            field_config: The field configuration

        Returns:
            True if the display renders its own label
        """
        return False

    def get_css_classes(self, field_config: Dict[str, Any]) -> List[str]:
        """
        Get CSS classes to apply to the display container.

        Override in subclasses to add custom classes.

        Args:
            field_config: The field configuration

        Returns:
            List of CSS class names
        """
        return [f"display-field", f"display-type-{self.name}"]

    def get_data_attributes(self, field_config: Dict[str, Any], data: Any) -> Dict[str, str]:
        """
        Get data attributes to add to the display container.

        These are used for JavaScript interactions and linking
        annotation schemas to display fields.

        Args:
            field_config: The field configuration
            data: The actual data value

        Returns:
            Dictionary of data attribute names (without 'data-' prefix) to values
        """
        attrs = {
            "field-key": field_config.get("key", ""),
            "field-type": self.name,
        }
        if field_config.get("span_target"):
            attrs["span-target"] = "true"
        return attrs

    def get_js_init(self) -> Optional[str]:
        """
        Get JavaScript initialization code for this display type.

        Override in subclasses that need client-side initialization.

        Returns:
            JavaScript code string or None if not needed
        """
        return None

    def validate_config(self, field_config: Dict[str, Any]) -> List[str]:
        """
        Validate the field configuration.

        Args:
            field_config: The field configuration to validate

        Returns:
            List of error messages (empty if valid)
        """
        errors = []

        # Check required fields
        for field in self.required_fields:
            if field not in field_config:
                errors.append(f"Missing required field '{field}' for display type '{self.name}'")

        # Warn if span_target is set but display doesn't support it
        if field_config.get("span_target") and not self.supports_span_target:
            errors.append(
                f"Display type '{self.name}' does not support span_target. "
                f"Span annotation will not work on this field."
            )

        return errors

    #: Keys that belong to the field entry itself, never to a display's
    #: options. Excluded from the top-level pull-up below so a structural key
    #: can never be mistaken for a setting.
    STRUCTURAL_FIELD_KEYS = frozenset({
        "key", "type", "label", "span_target", "display_options", "display_logic",
        "_turn_schemes", "_run_tree",
    })

    def get_display_options(self, field_config: Dict[str, Any]) -> Dict[str, Any]:
        """
        Get display options with defaults applied.

        Options may be written nested or at the field's top level:

            {key: turns, type: dialogue, display_options: {show_turn_numbers: true}}
            {key: turns, type: dialogue, show_turn_numbers: true}

        Only the nested form used to be read, and the flat one is what an
        author writes after seeing the option listed as an "optional field" of
        the display type -- `describe_display_type("dialogue")` lists sixteen
        of them with no mention of the nesting. The flat form did nothing, and
        did it silently: `show_turn_numbers: true` rendered turns with no
        numbers and nothing said why.

        Only keys the display actually declares are pulled up, so an unrelated
        top-level key is still ignored rather than being handed to the display
        as a setting. `display_options` wins when both are given.

        Args:
            field_config: The field configuration

        Returns:
            Dictionary of display options with defaults filled in
        """
        result = dict(self.optional_fields)  # Start with defaults

        declared = set(self.optional_fields) - self.STRUCTURAL_FIELD_KEYS
        for name in declared:
            if name in field_config:
                result[name] = field_config[name]

        result.update(field_config.get("display_options", {}) or {})
        return result


def display_text(value: Any) -> str:
    """One value, rendered as text a person can read.

    `str()` on a dict or a list is a Python repr, and annotators were shown
    `{'headline': 'NESTED_HEADLINE', 'sub': 'NESTED_SUB'}` -- braces, single
    quotes and all -- across seventeen of the twenty-four displays. It reached
    the page four separate ways before this existed: dialogue turn text,
    multi_agent_discussion, spreadsheet cells, and an API's typed content
    blocks in the trace displays.

    A dict becomes indented JSON, which is what the DEFAULT rendering path in
    `flask_server.get_displayed_text` has always produced for one. The two
    paths disagreed, and the `instance_display` path -- the one Potato's own
    docs push authors toward -- was the worse of the two.

    Lists keep their own formatter, because `list_as_text` governs how a
    list-valued field reads and that is a deliberate config surface. Callers
    that handle lists themselves should keep doing so; this is for the
    scalar-or-structured case.

    Returns TEXT, never markup. Callers escape or sanitize as they already do.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        # Before the numeric branch: bool is an int subclass.
        return str(value)
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, indent=2,
                              default=str)
        except (TypeError, ValueError):
            return str(value)
    return str(value)


def resolve_display_options(field_config: Dict[str, Any]) -> Dict[str, Any]:
    """A field's display options, resolved the way the display itself resolves them.

    `BaseDisplay.get_display_options()` accepts an option written flat on the
    field or nested under `display_options`, and applies the display's declared
    defaults. Anything OUTSIDE a display that needs to know an option's value
    has to agree with it, or the two disagree about what the page shows.

    They did. When the flat form started working, the dialogue display began
    honouring `show_turn_numbers: true` written at the field level while the
    export, `/api/spans` and the keyword scan still read only the nested block
    -- so the browser measured spans against a numbered DOM and the server
    sliced them out of an un-numbered string. Every dialogue span exported
    shifted left by the width of the numbering, and enabling the option on an
    already-annotated study moved every highlight on screen instead.

    Falls back to a plain merge for a type the registry does not know, so a
    plugin display or a stale config still resolves rather than raising.
    """
    if not isinstance(field_config, dict):
        return {}

    try:
        from potato.server_utils.displays.registry import display_registry

        entry = display_registry.get(field_config.get("type", ""))
        renderer = getattr(entry, "renderer", entry)
        if isinstance(renderer, BaseDisplay):
            return renderer.get_display_options(field_config)
    except ImportError:
        pass   # displays package unavailable (a bare unit-test import path)

    merged = dict(field_config.get("display_options") or {})
    for name, value in field_config.items():
        if name not in BaseDisplay.STRUCTURAL_FIELD_KEYS and name not in merged:
            merged[name] = value
    return merged


def concatenate_dialogue_text(data: Any, speaker_key: str = "speaker", text_key: str = "text") -> str:
    """
    Concatenate dialogue data into a single plain text string.

    Format: "Speaker: text\\nSpeaker: text\\n..."
    Turns without a speaker omit the "Speaker: " prefix.

    Note: For span offset matching with dialogue displays, use
    ``reconstruct_dialogue_dom_text()`` instead — it accounts for
    turn numbers and DOM whitespace normalization.

    Args:
        data: Dialogue data — list of dicts, list of strings, or a string
        speaker_key: Key for speaker in dict format (default "speaker")
        text_key: Key for text in dict format (default "text")

    Returns:
        Concatenated plain text string
    """
    if isinstance(data, str):
        return data

    if not isinstance(data, list):
        return str(data)

    parts = []
    for item in data:
        if isinstance(item, dict):
            speaker = item.get(speaker_key, '')
            text = item.get(text_key, '')
            parts.append(f"{speaker}: {text}" if speaker else text)
        else:
            parts.append(str(item))
    return "\n".join(parts)


#: The text node the dialogue display puts between consecutive turn elements.
#: Both sides of the span-offset contract depend on this exact character.
TURN_SEPARATOR = "\n"


def document_dom_text(value: Any, options: Optional[Dict[str, Any]] = None) -> str:
    """The text a ``document`` field puts in the DOM.

    That text is the basis its span offsets index, so every consumer of those
    offsets has to reconstruct it the same way -- the same contract
    :func:`reconstruct_dialogue_dom_text` carries for dialogue, and it broke
    the same way. The display wrote a whitespace-collapsed
    ``data-original-text`` while the DOM kept the raw newlines (the field
    carries ``white-space: pre-wrap``), so offsets counted characters the
    bounds check did not have: the tail of every document became silently
    unselectable, and `/get_annotations` sliced the collapsed form and handed
    back text shifted by one character per collapsed run.

    Whitespace is collapsed only when the browser will collapse it -- when
    ``preserve_structure`` is off, or when the body carries block markup of
    its own and the display therefore does not apply the pre-wrap class.
    """
    from potato.server_utils.displays.document_display import (
        _BLOCK_MARKUP, _dom_text_of, _safe_document_html)

    rendered = _safe_document_html(value)
    preserves = bool((options or {}).get("preserve_structure", True)
                     and not _BLOCK_MARKUP.search(rendered or ""))
    return _dom_text_of(rendered, collapse=not preserves)


def reconstruct_dialogue_dom_text(
    data: Any,
    speaker_key: str = "speaker",
    text_key: str = "text",
    show_turn_numbers: bool = False,
) -> str:
    """
    Reproduce, exactly, the ``textContent`` of a rendered dialogue span container.

    Span offsets are produced in the browser against the DOM, and the annotated
    substring is sliced back out here on the server. That only yields the right
    text if both sides agree on the *same string, character for character* — so
    this function is one half of a contract, not a convenience.

    The other half is ``DialogueDisplay.render()``, which emits each turn as
    ``[i] Speaker: text`` with single spaces and no incidental indentation, and
    separates turns with :data:`TURN_SEPARATOR`. Elements excluded from the
    offset basis by ``shouldSkipForOffsets()`` in ``static/span-core.js``
    (``.turn-anno-slot``, ``.per-turn-rating``, span overlays, link arcs) are
    correspondingly absent here.

    This used to collapse all whitespace with ``\\s+ -> " "`` while the client
    deliberately did not normalize at all, so every dialogue span was sliced at
    the wrong offset — the drift grew by a few characters per turn, which meant
    short conversations looked fine and long ones silently returned neighbouring
    text. ``tests/unit/test_dialogue_span_contract.py`` pins the two together.

    Args:
        data: Dialogue data — list of dicts, list of strings, or a string
        speaker_key: Key for speaker in dict format
        text_key: Key for text in dict format
        show_turn_numbers: Whether turn numbers like ``[1]`` are shown

    Returns:
        The container's textContent, matching the browser byte for byte.
    """
    if isinstance(data, str):
        return data.strip()

    if not isinstance(data, list):
        return str(data).strip()

    parts = []
    for i, item in enumerate(data):
        turn_parts = []
        if show_turn_numbers:
            turn_parts.append(f"[{i + 1}]")

        if isinstance(item, dict):
            speaker = item.get(speaker_key, "")
            text = item.get(text_key, "")
            if speaker:
                turn_parts.append(f"{speaker}:")
            turn_parts.append(str(text))
        else:
            turn_parts.append(str(item))

        parts.append(" ".join(turn_parts))

    return TURN_SEPARATOR.join(parts)


def render_display_container(
    inner_html: str,
    css_classes: List[str],
    data_attrs: Dict[str, str],
    label: Optional[str] = None
) -> str:
    """
    Render a display container with the given content.

    This helper function wraps content in a standard display container
    with proper classes and data attributes.

    Args:
        inner_html: The inner HTML content
        css_classes: CSS classes to apply
        data_attrs: Data attributes to add
        label: Optional label/header for the display

    Returns:
        Complete HTML for the display container
    """
    class_str = " ".join(css_classes)
    # Values can be item data (a media URL, a code language, a format name),
    # so they are attribute-escaped here once for every display.
    attr_str = " ".join(
        f'data-{html_module.escape(str(k), quote=True)}="{html_module.escape(str(v), quote=True)}"'
        for k, v in data_attrs.items())

    parts = []
    parts.append(f'<div class="{class_str}" {attr_str}>')

    if label:
        parts.append(f'  <div class="display-field-label">{label}</div>')

    parts.append(f'  <div class="display-field-content">')
    parts.append(f'    {inner_html}')
    parts.append(f'  </div>')
    parts.append(f'</div>')

    return "\n".join(parts)


def css_length(value: Any, fallback: str = "") -> str:
    """A CSS length from a config value that may or may not carry a unit.

    Six display types built one by appending ``px`` unconditionally, so an
    author who wrote ``max_height: "220px"`` got ``max-height: 220pxpx`` --
    an invalid declaration, dropped by the browser, leaving the field
    unclamped with nothing said. That is not an exotic mistake: the same
    `instance_display` block takes ``layout.grid.gap``, which REQUIRES a unit,
    so writing both lengths the same way is what following the documentation
    produces.

    `video_display` already had this right, one file away from five that did
    not.

    A bare number, as an int or as a string, is a pixel count. Anything else
    is passed through -- it already carries a unit, or it is `auto`, `calc()`
    or a `var()`.
    """
    if value is None or isinstance(value, bool):
        return fallback
    if isinstance(value, (int, float)):
        return f"{value}px"
    text = str(value).strip()
    if not text:
        return fallback
    try:
        float(text)
    except ValueError:
        return text
    return f"{text}px"


def css_pixels(value: Any, default: int) -> int:
    """A pixel COUNT, for the displays that do arithmetic on it.

    `gallery` computes ``max_height - 40``, so it needs a number rather than a
    length. It used a bare ``int()``, which raises on ``"220px"`` and was
    caught into the default -- the same silent revert, one layer along.
    """
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().lower()
    if text.endswith("px"):
        text = text[:-2].strip()
    try:
        return int(float(text))
    except (TypeError, ValueError):
        logger.warning(
            "display: %r is not a usable pixel length; using %d instead. "
            "Write a number, or a length in px.", value, default)
        return default
