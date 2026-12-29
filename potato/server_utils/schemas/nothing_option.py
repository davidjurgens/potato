"""
"Nothing to mark here": an answer for a required marking question.

A required question answered by marks (boxes, segments, spans, tracks) needs
at least one mark: an empty structure is not an answer
(annotation_values.value_has_answer). Some items have nothing to mark: no
calls in the clip, no entities in the sentence. For the marking types with no
"none" control of their own, a required scheme gets a checkbox that says so.

The answer is kept apart from the scheme's labels, in the user state's
`instance_id_to_nothing` store, posted as `nothing_schemas` with each save.
A label such as Label(scheme, "_nothing") was considered and rejected: exports,
agreement and adjudication read a scheme's labels as its marks or categories,
and an extra one became a phantom shape, a lost tier export or a category of
its own. If an item has marks too, the marks are the answer.

Config, on the scheme:

    nothing_option: false            # do not offer it
    nothing_option: "No calls here"  # offer it with this text

It is offered by default on a required scheme of a type in
NOTHING_OPTION_TYPES. Types with their own control are left out:
grounding_eval ("Not present"), rollout_evaluation ("clean"), extractive_qa
("Unanswerable").

A multiselect offers it only when asked, required or not:

    nothing_option: true                # "None of these apply"
    nothing_option: "No issues found"   # this text

There, an annotator who ticks no label looks the same as one who skipped the
question; the checkbox tells them apart, so an empty answer can be scored
(judge calibration, agreement). Ticking it clears the labels, and ticking a
label clears it (annotation.js). A study that already has a label such as
"None of these" does not need it.
"""

from html import escape
from html.parser import HTMLParser
from typing import Any, Dict, Optional

#: Marking types where "nothing to mark" is a legitimate answer and the widget
#: has no way to say it.
NOTHING_OPTION_TYPES = frozenset({
    "image_annotation", "audio_annotation", "video_annotation",
    "spectrogram_annotation", "spatial_annotation", "volume_annotation",
    "tiered_annotation", "span", "span_link", "coreference",
    "event_annotation", "error_span", "interval_label", "peak_picking",
    "microscopy", "viewer_selection", "geo_annotation", "speech_transcript",
})

#: Types that offer it only when the scheme sets `nothing_option`. A required
#: multiselect without it still needs a ticked label, as it always has.
OPT_IN_NOTHING_TYPES = frozenset({"multiselect"})


def _is_required(scheme: Dict[str, Any]) -> bool:
    lr = scheme.get("label_requirement")
    return (scheme.get("required") is True or lr is True
            or (isinstance(lr, dict) and lr.get("required") is True))


def nothing_option_text(scheme: Dict[str, Any]) -> Optional[str]:
    """The checkbox text when the scheme offers "nothing here", else None."""
    if not isinstance(scheme, dict):
        return None
    atype = scheme.get("annotation_type")
    if atype in OPT_IN_NOTHING_TYPES:
        setting = scheme.get("nothing_option")
        if setting is not True and not (isinstance(setting, str) and setting.strip()):
            return None
        default_key = "nothing_applies"
    else:
        setting = scheme.get("nothing_option", True)
        if setting is False or setting is None:
            return None
        if atype not in NOTHING_OPTION_TYPES or not _is_required(scheme):
            return None
        default_key = "nothing_here"
    if isinstance(setting, str) and setting.strip():
        return setting.strip()
    from potato.server_utils.i18n import ui_text
    return ui_text(default_key)


def offers_nothing_option(scheme: Dict[str, Any]) -> bool:
    return nothing_option_text(scheme) is not None


def opt_in_nothing_names(schemes) -> list:
    """Names of the multiselect-like schemes that offer the box: there it is
    the empty answer, and readers that take labels as the answer must add it
    themselves."""
    return [str(sc.get("name")) for sc in (schemes or [])
            if isinstance(sc, dict) and sc.get("annotation_type") in OPT_IN_NOTHING_TYPES
            and offers_nothing_option(sc)]


class _RootEnd(HTMLParser):
    """Finds where the first element's closing tag starts."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.root = None
        self.depth = 0
        self.end_pos = None

    def handle_starttag(self, tag, attrs):
        if self.end_pos is not None:
            return
        if self.root is None:
            self.root, self.depth = tag, 1
        elif tag == self.root:
            self.depth += 1

    def handle_startendtag(self, tag, attrs):
        # <div/> opens nothing.
        pass

    def handle_endtag(self, tag):
        if self.end_pos is not None or tag != self.root:
            return
        self.depth -= 1
        if self.depth == 0:
            self.end_pos = self.getpos()


def _root_end_offset(html: str) -> Optional[int]:
    parser = _RootEnd()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        return None
    if parser.end_pos is None:
        return None
    line, col = parser.end_pos
    lines = html.splitlines(keepends=True)
    return sum(len(text) for text in lines[:line - 1]) + col


def nothing_option_html(scheme: Dict[str, Any], text: str) -> str:
    name = str(scheme.get("name", ""))
    attr = escape(name, quote=True)
    return (
        f'<div class="nothing-option" data-nothing-schema="{attr}">'
        f'<label class="nothing-option-label">'
        f'<input type="checkbox" class="nothing-here-checkbox" '
        f'id="{attr}__nothing_here" data-schema="{attr}">'
        f'<span>{escape(text)}</span></label></div>'
    )


def add_nothing_option(html: str, scheme: Dict[str, Any]) -> str:
    """The scheme's HTML with the checkbox inside its root element, last.

    Inside, so it sits with the question in a grid layout and work in it
    counts as work in the question. If the root cannot be found, after it.
    """
    text = nothing_option_text(scheme)
    if text is None:
        return html
    snippet = nothing_option_html(scheme, text)
    at = _root_end_offset(html)
    if at is None:
        return html + snippet
    return html[:at] + snippet + html[at:]
