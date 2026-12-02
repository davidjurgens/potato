"""
Cursor-contingent reading (mouse tracking for reading, MoTR).

The item's text is shown blurred except for the words near the mouse
pointer, so the reader moves the pointer along the line to read. The pointer
path is recorded with timestamps and the word under it, which gives reading
measures (first pass, regressions, total time per word) without an eye
tracker.

Config keys:
    - name, description
    - source_field: item field with the text (default the configured text_key)
    - radius: how far from the pointer words are shown sharp, in pixels (default 40)
    - blur: blur of the other words, in pixels (default 4)
    - sample_ms: shortest interval between two recorded samples (default 20)
    - finish_button: true, or the button's text, to end the reading with a
      button (default off). The answer is stored only when the reader presses
      it, so ``display_logic`` with ``not_empty`` on this scheme can hold
      comprehension questions back until the text has been read.
    - hide_after_finish: hide the text once the reader has finished (default
      true; needs finish_button)

Stored as ``{"words": [...], "samples": [[t, x, y, word], ...], "dwell": [ms, ...]}``:
With ``finish_button`` the answer also holds ``"finished": true``.
``t`` in milliseconds since the text was shown, ``x`` and ``y`` as fractions
of the text box, ``word`` the index of the word under the pointer (-1 for
none), and ``dwell`` the total time the pointer spent on each word.
"""

import json
import logging
import math

from .identifier_utils import (
    escape_html_content,
    generate_element_identifier,
    generate_layout_attributes,
    generate_validation_attribute,
    safe_generate_layout,
)

logger = logging.getLogger(__name__)

DEFAULTS = {"radius": 40, "blur": 4, "sample_ms": 20}
FINISH_TEXT = "I've finished reading"
#: Samples kept per item: a long read at 20 ms is a few thousand.
MAX_SAMPLES = 50000
#: Limits on the words an answer repeats, and on times (24 hours, in ms).
MAX_WORDS = 20000
MAX_WORD_CHARS = 500
MAX_MS = 86_400_000
#: The characters that separate words: JavaScript's ``\s`` written out, so
#: the server splits the text exactly as cursor-reveal.js does. Python's own
#: str.split() differs (U+FEFF is not whitespace to it; U+0085 and U+001C-1F
#: are), and the words in an answer are compared with the item's.
WORD_SEPARATORS = "[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+"


def split_words(text):
    """The words the page shows for ``text``, split as cursor-reveal.js splits."""
    import re
    return [w for w in re.split(WORD_SEPARATORS, text) if w]


def settings_problem(scheme):
    for key, low, high in (("radius", 5, 400), ("blur", 0, 40), ("sample_ms", 5, 1000)):
        value = scheme.get(key, DEFAULTS[key])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            return f"{key} must be a number from {low} to {high}"
    field = scheme.get("source_field")
    if field is not None and (not isinstance(field, str) or not field):
        return "source_field must name an item field"
    finish = scheme.get("finish_button", False)
    if not (isinstance(finish, bool) or (isinstance(finish, str) and 0 < len(finish.strip()) <= 80)):
        return "finish_button must be true, false, or the button's text (at most 80 characters)"
    if "hide_after_finish" in scheme:
        if not isinstance(scheme["hide_after_finish"], bool):
            return "hide_after_finish must be true or false"
        if not finish:
            return "hide_after_finish needs finish_button"
    return None


def finish_text(scheme):
    """The finish button's text, or None when the scheme has no button."""
    finish = scheme.get("finish_button", False)
    if finish is True:
        return FINISH_TEXT
    return finish.strip() if isinstance(finish, str) and finish.strip() else None


def item_words(scheme, item_data, text_key=None):
    """The words the page shows for this item, or None when the item has no text."""
    if text_key is None:
        from potato.server_utils.config_module import config as _config
        text_key = ((_config or {}).get("item_properties") or {}).get("text_key", "text")
    text = (item_data or {}).get(scheme.get("source_field") or text_key)
    return split_words(text) if isinstance(text, str) else None


def answer_problem(scheme, value, item_data=None, text_key=None):
    """Why a saved cursor_reveal answer cannot be stored, or None. With
    ``item_data``, the answer's words must be the item's own."""
    try:
        answer = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return "a cursor_reveal answer must be JSON"
    if not isinstance(answer, dict) or not isinstance(answer.get("samples"), list) \
            or not isinstance(answer.get("words"), list):
        return "a cursor_reveal answer must have words and a list of samples"
    extra = sorted(set(answer) - {"words", "samples", "dwell", "finished"})
    if extra:
        return f"a cursor_reveal answer has unknown keys {extra}"
    if "finished" in answer and answer["finished"] is not True:
        return "finished must be true when given"
    if "finished" in answer and not finish_text(scheme):
        return "finished is only stored by a scheme with finish_button"
    if finish_text(scheme) and answer.get("finished") is not True:
        return "the reading is stored when the reader presses the finish button"
    if not answer["samples"]:
        return "a cursor_reveal answer needs at least one sample"
    if len(answer["samples"]) > MAX_SAMPLES:
        return f"a cursor_reveal answer holds at most {MAX_SAMPLES} samples"
    if len(answer["words"]) > MAX_WORDS or not all(
            isinstance(w, str) and 0 < len(w) <= MAX_WORD_CHARS for w in answer["words"]):
        return (f"words must be up to {MAX_WORDS} non-empty strings of at most "
                f"{MAX_WORD_CHARS} characters")
    if item_data:
        expected = item_words(scheme, item_data, text_key)
        if expected is not None and answer["words"] != expected:
            return "the answer's words are not the item's text"
    n = len(answer["words"])

    def finite(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    last = -1
    for sample in answer["samples"]:
        if not (isinstance(sample, list) and len(sample) == 4 and all(finite(v) for v in sample)):
            return "each sample must be [t, x, y, word] numbers"
        t, x, y, word = sample
        if t < last or not (0 <= x <= 1 and 0 <= y <= 1) or not -1 <= word < n \
                or word != int(word) or t > MAX_MS:
            return "samples must be in time order, inside the text, on a word index or -1"
        last = t
    dwell = answer.get("dwell")
    if dwell is not None and (not isinstance(dwell, list) or len(dwell) != n
                              or not all(finite(v) and 0 <= v <= MAX_MS for v in dwell)):
        return "dwell must hold one time of 0 or more per word"
    return None


def generate_cursor_reveal_layout(annotation_scheme):
    """Generate HTML for a cursor-contingent reading scheme. Returns (html, keybindings)."""
    return safe_generate_layout(annotation_scheme, _generate_internal)


def _generate_internal(annotation_scheme):
    problem = settings_problem(annotation_scheme)
    if problem:
        raise ValueError(f"cursor_reveal scheme '{annotation_scheme.get('name')}': {problem}")
    name = annotation_scheme["name"]
    escaped = escape_html_content(name)
    settings = {key: annotation_scheme.get(key, default) for key, default in DEFAULTS.items()}
    finish = finish_text(annotation_scheme)
    settings["finish"] = bool(finish)
    settings["hide_after_finish"] = bool(finish) and annotation_scheme.get("hide_after_finish", True)
    finish_html = (f'<button type="button" class="cursor-reveal-finish">{escape_html_content(finish)}</button>'
                   if finish else "")
    identifiers = generate_element_identifier(name, "reading", "hidden")
    html = f"""
    <form id="{escaped}" class="annotation-form cursor-reveal" action="javascript:void(0)"
          data-annotation-type="cursor_reveal" data-schema-name="{escaped}"
          data-annotation-id="{escape_html_content(str(annotation_scheme.get('annotation_id', '')))}"
          data-reveal-settings="{escape_html_content(json.dumps(settings))}"
          {generate_layout_attributes(annotation_scheme)}>
        <fieldset schema="{escaped}">
            <legend class="cursor-reveal-description">{escape_html_content(annotation_scheme.get('description', ''))}</legend>
            <div class="cursor-reveal-text" aria-label="Text shown sharp near the mouse pointer"></div>
            {finish_html}
            <p class="cursor-reveal-status" role="status" aria-live="polite"></p>
            <input type="hidden" class="annotation-input cursor-reveal-input"
                   id="{identifiers['id']}" name="{identifiers['name']}"
                   schema="{identifiers['schema']}" label_name="{identifiers['label_name']}"
                   validation="{generate_validation_attribute(annotation_scheme)}" value="">
        </fieldset>
    </form>
    """
    return html, []


def mark_cursor_reveal(soup, config, item_data):
    """Put this item's text on each cursor_reveal form (the page splits it into words)."""
    text_key = ((config or {}).get("item_properties") or {}).get("text_key", "text")
    for scheme in config.get("annotation_schemes") or []:
        if not isinstance(scheme, dict) or scheme.get("annotation_type") != "cursor_reveal":
            continue
        form = soup.find("form", attrs={"data-schema-name": scheme.get("name")})
        if form is None:
            continue
        field = scheme.get("source_field") or text_key
        text = (item_data or {}).get(field)
        # The page shows the main text field sharp above the schemes, which
        # would let the reader skip the blur: the page hides it when this
        # scheme reads that field.
        if field == text_key:
            form["data-reveals-main-text"] = "true"
        elif form.has_attr("data-reveals-main-text"):
            del form["data-reveals-main-text"]
        if not isinstance(text, str):
            logger.warning("cursor_reveal scheme %r: the item has no text in %r",
                           scheme.get("name"), scheme.get("source_field") or text_key)
            text = ""
        form["data-reveal-text"] = text
