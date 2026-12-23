"""
Typed math answers (``annotation_type: math_input``).

The annotator writes a formula in a MathLive math field: typed as plain
keystrokes (``x^2/3`` becomes a fraction with a superscript), with a virtual
keyboard on touch screens, or as LaTeX. The answer is one JSON value in a
hidden ``.annotation-data-input``::

    {"latex": "\\frac{x^2}{3}", "ascii_math": "(x^2)/3"}

saved and restored like the other single-value schemes. MathLive
(``static/vendor/mathlive-0.111.4``, MIT) loads only on a page with this
scheme, and draws with the KaTeX fonts already vendored for math rendering.
If it cannot load, the field falls back to a plain text box for LaTeX.

An answer key, from an item field (``answer_field``) or the scheme
(``answer``), is never sent to the page. Exports score each answer against
it with the cloze math rules (:func:`.cloze.math_answer_matches`): numbers
compare by value, within ``tolerance``; anything else compares as normalised
LaTeX. Several accepted answers are separated by ``|`` or given as a list.
"""

from __future__ import annotations

import html
import json
import logging
from fractions import Fraction
from typing import Any, Dict, List, Optional

from .identifier_utils import (escape_html_content, generate_layout_attributes,
                               safe_generate_layout)

logger = logging.getLogger(__name__)

SCORING_MODES = ("latex", "numeric")
KEYBOARD_MODES = ("auto", "manual", "off")
TEXT_KEYS = ("loading", "fallback", "clear")


def _attr_json(obj: Any) -> str:
    """JSON for an HTML attribute, braces as entities so a ``{{`` cannot
    reach Jinja when the layout is rendered as a template."""
    text = html.escape(json.dumps(obj, separators=(",", ":"), ensure_ascii=False), quote=True)
    return text.replace("{", "&#123;").replace("}", "&#125;")


def _texts() -> Dict[str, str]:
    from potato.server_utils.i18n import ui_text
    return {k: ui_text("mi_" + k) for k in TEXT_KEYS}


def generate_math_input_layout(annotation_scheme):
    return safe_generate_layout(annotation_scheme, _generate)


def _generate(annotation_scheme):
    name = annotation_scheme["name"]
    esc = escape_html_content(name)
    texts = _texts()
    keyboard = annotation_scheme.get("virtual_keyboard", "auto")
    if keyboard not in KEYBOARD_MODES:
        keyboard = "auto"
    cfg = {"schema": name, "keyboard": keyboard,
           "placeholder": str(annotation_scheme.get("placeholder", "") or ""),
           "texts": texts}
    t = {k: escape_html_content(v) for k, v in texts.items()}
    description = escape_html_content(annotation_scheme["description"])
    instructions = annotation_scheme.get("instructions", "")
    field_id = f"mi-field-{esc}"
    html_out = f"""
<div class="math-input-container annotation-form" data-annotation-type="math_input"
     data-schema-name="{esc}" data-mi-config="{_attr_json(cfg)}"
     {generate_layout_attributes(annotation_scheme)}>
    <fieldset class="mi-fieldset">
        <legend class="mi-title" id="{field_id}-label">{description}</legend>
        {f'<p class="mi-instructions">{escape_html_content(instructions)}</p>' if instructions else ''}
        <div class="mi-row">
            <div class="mi-host" data-mi-host>
                <p class="mi-loading" role="status">{t['loading']}</p>
            </div>
            <button type="button" class="mi-btn" data-mi-action="clear">{t['clear']}</button>
        </div>
        <label class="mi-fallback" hidden>
            <span class="mi-fallback-label">{t['fallback']}</span>
            <input type="text" class="mi-fallback-input" dir="ltr" spellcheck="false" autocomplete="off"
                   aria-labelledby="{field_id}-label">
        </label>
        <input type="hidden" name="{esc}" id="input-{esc}" class="annotation-data-input" value="">
    </fieldset>
</div>
"""
    return html_out, []


# ----------------------------------------------------------------- keys and scoring

def math_schemes(config: Optional[dict]) -> List[dict]:
    return [s for s in (config or {}).get("annotation_schemes") or []
            if isinstance(s, dict) and s.get("annotation_type") == "math_input"]


def private_item_fields(config: Optional[dict]) -> List[str]:
    """Item fields holding answer keys; stripped from what the page receives."""
    return [str(s["answer_field"]) for s in math_schemes(config) if s.get("answer_field")]


def accepted_answers(scheme: dict, item_data: Optional[dict]) -> List[str]:
    r"""The item's accepted answers: from ``answer_field`` when the item has
    it, otherwise the scheme's ``answer``. A string is one answer and a list
    is several: ``|`` is LaTeX (``|x|``, ``\{x | x > 0\}``), so it cannot
    separate them."""
    raw = None
    field = scheme.get("answer_field")
    if field and isinstance(item_data, dict):
        raw = item_data.get(field)
    if raw is None:
        raw = scheme.get("answer")
    if raw is None:
        return []
    values = raw if isinstance(raw, list) else [raw]
    return [str(v).strip() for v in values if v is not None and str(v).strip()]


def answer_latex(value: Any) -> str:
    """The LaTeX of a stored answer (the JSON blob, or the blob already parsed)."""
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return value.strip()
        # "3" or "true" from an older plain-text answer is that text.
        value = parsed if isinstance(parsed, dict) else value.strip()
        if isinstance(value, str):
            return value
    if isinstance(value, dict):
        return str(value.get("latex") or "").strip()
    return ""


#: Commands whose arguments LaTeX lets you write without braces when they are
#: one token (\frac12, \sqrt2), with how many arguments each takes.
_BRACED_COMMANDS = {"frac": 2, "dfrac": 2, "tfrac": 2, "binom": 2, "sqrt": 1}
from .cloze import TEXT_COMMANDS  # noqa: E402  (their braced argument is copied as written)
#: Deeper nesting than this is compared as typed, without bracing.
_MAX_NESTING = 60


def _nesting(text: str) -> int:
    """How deep braces nest, read without recursion. (A chain of commands
    with no braces, ``\\frac\\frac...``, recurses too; braced_latex
    catches that one.)"""
    deepest = depth = 0
    for c in text:
        if c == "{":
            depth += 1
            deepest = max(deepest, depth)
        elif c == "}":
            depth = max(0, depth - 1)
    return deepest


def _read_arg(text: str, i: int):
    """The argument starting at or after ``text[i]``: a braced group, a
    command name, or one character. Returns ``(arg, next_index)``."""
    n = len(text)
    while i < n and text[i] == " ":
        i += 1
    if i >= n:
        return "", i
    if text[i] == "{":
        depth, j = 0, i
        while j < n:
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    return _braced(text[i + 1:j]), j + 1
            j += 1
        return _braced(text[i + 1:]), n
    if text[i] == "\\":
        j = i + 1
        while j < n and text[j].isalpha():
            j += 1
        if text[i + 1:j] in _BRACED_COMMANDS:
            # x^\frac12 is x^{\frac{1}{2}}: the command and its arguments.
            return _braced_command(text, i + 1, j)
        if j == i + 1 and j < n:
            j += 1
        return text[i:j], j
    return text[i], i + 1


def _group_end(text: str, i: int) -> int:
    """Index just past the brace group opening at ``text[i]``."""
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return j + 1
    return len(text)


def _braced_command(text: str, start: int, j: int):
    """``\\name`` (``text[start:j]``) with its arguments braced."""
    name = text[start:j]
    out = ["\\" + name]
    i, n = j, len(text)
    if name == "sqrt" and i < n and text[i] == "[":
        k = text.find("]", i)
        if k > 0:
            out.append(text[i:k + 1])
            i = k + 1
    for _ in range(_BRACED_COMMANDS[name]):
        arg, i = _read_arg(text, i)
        out.append("{" + arg + "}")
    return "".join(out), i


def braced_latex(text: str) -> str:
    r"""LaTeX with every argument of ``\frac``, ``\sqrt``, ``^`` and ``_`` in
    braces, so ``\frac12`` and ``\frac{1}{2}``, ``x^2`` and ``x^{2}`` come out
    the same. MathLive writes the compact forms; a key is usually typed with
    braces. The argument of ``\text`` and its kin is left as written. Input
    nested more than ``_MAX_NESTING`` deep comes back unchanged."""
    text = str(text or "")
    if _nesting(text) > _MAX_NESTING:
        return text
    try:
        return _braced(text)
    except RecursionError:      # \frac\frac\frac... thousands deep
        return text


def _braced(text: str) -> str:
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c in "^_":
            arg, i = _read_arg(text, i + 1)
            out.append(f"{c}{{{arg}}}")
            continue
        if c == "\\":
            j = i + 1
            while j < n and text[j].isalpha():
                j += 1
            name = text[i + 1:j]
            if name in _BRACED_COMMANDS:
                group, i = _braced_command(text, i + 1, j)
                out.append(group)
                continue
            if name in TEXT_COMMANDS:
                k = j
                while k < n and text[k] == " ":
                    k += 1
                end = _group_end(text, k) if k < n and text[k] == "{" else j
                out.append(text[i:end])
                i = end
                continue
            step = j if j > i + 1 else min(i + 2, n)
            out.append(text[i:step])
            i = step
            continue
        if c == "{":
            arg, i = _read_arg(text, i)
            out.append("{" + arg + "}")
            continue
        out.append(c)
        i += 1
    return "".join(out)


def score_answer(scheme: dict, stored: Any, item_data: Optional[dict] = None) -> Optional[int]:
    """1 if the answer matches an accepted answer, 0 if not. None, a blank
    cell, when there is no key or no answer: an emptied field is unanswered,
    and scoring it 0 would make a skipped item look like a wrong one."""
    from .cloze import math_answer_matches
    keys = accepted_answers(scheme, item_data)
    if not keys:
        return None
    given = answer_latex(stored)
    if not given:
        return None
    mode = scheme.get("scoring", "latex")
    try:
        tolerance = abs(Fraction(str(scheme.get("tolerance", 0) or 0)))
    except (ValueError, ZeroDivisionError):
        tolerance = Fraction(0)     # validation refuses these; a backstop
    return int(any(math_answer_matches(braced_latex(given), braced_latex(k), mode, tolerance)
                   for k in keys))


def check_items(config: dict, ism) -> List[str]:
    """Warnings for a math_input ``answer_field`` that no item has: every
    ``.correct`` cell would be blank (or scored against ``answer``), and
    nothing else would say why."""
    schemes = [s for s in math_schemes(config) if s.get("answer_field")]
    if not schemes:
        return []
    found = {s["answer_field"]: False for s in schemes}
    for iid in ism.get_instance_ids():
        try:
            data = ism.get_item(iid).get_data()
        except Exception:
            continue
        for field in found:
            if not found[field] and isinstance(data, dict) and data.get(field) is not None:
                found[field] = True
        if all(found.values()):
            break
    notes = []
    for s in schemes:
        if not found[s["answer_field"]]:
            fallback = ("the scheme's answer is used instead" if s.get("answer") is not None
                        else "the export's .correct column will be blank")
            notes.append(f"math_input '{s.get('name')}': no item has the answer_field "
                         f"'{s['answer_field']}', so {fallback}")
    for note in notes:
        logger.warning(note)
    return notes
