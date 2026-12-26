"""Match a model's answer to the label it names.

Every path that turns a model's reply into a label uses ``match_label``: the
LLM judge, annotation critique, judge calibration, the labeling engine
(``labeling_engine.schemes.normalize_label``), in-context labeling and Solo
Mode. Two matchers with different rules gave the same reply different labels
depending on which feature read it ("4.0" named the rating "4" in one and
nothing in the other).

``find_named_label`` is the fallback for a reply that is not JSON: it looks
for labels as whole words in free text.
"""
from __future__ import annotations

import functools
import math
import re
import unicodedata
from typing import Any, Optional, Sequence

from potato.server_utils.unicode_names import word_class, word_edges


# Quotes, brackets and markdown a model wraps a label in, and the punctuation
# that closes a sentence in the scripts Potato's UI catalogs cover: Latin, CJK
# full stops and full-width marks, the Devanagari danda, Arabic and Urdu marks.
_LABEL_WRAP = (" \t\r\n\"'`*\u201c\u201d\u2018\u2019\u00ab\u00bb"
               "\u300c\u300d\u300e\u300f\u3010\u3011\u300a\u300b\u3008\u3009")
_LABEL_CLOSE = _LABEL_WRAP + (".,;:!?\u3002\uff0e\uff01\uff1f\uff61\u3001\uff0c\uff1b\uff1a"
                              "\u0964\u0965\u061f\u060c\u061b\u06d4\u2026")


@functools.lru_cache(maxsize=1)
def _separator_re():
    # Between two word characters of any script. Python's \w leaves out
    # combining marks, so "सही_उत्तर" (which ends its first word in a vowel
    # sign) would keep its underscore.
    word = f"(?:(?!_)[{word_class()}])"
    return re.compile(f"(?<={word})[\\s_-]+(?={word})")


def _simplify_label(label, fold_case: bool = True) -> str:
    """Fold width and compatibility forms, invisible format characters (the
    direction marks and isolates models put around Arabic or Hebrew, a BOM,
    a zero-width space), surrounding quotes and brackets, closing punctuation
    and word separators, and, unless ``fold_case`` is False, case."""
    text = unicodedata.normalize("NFKC", str(label))
    # Format characters, except the joiners, which spell Persian and Hindi.
    text = "".join(ch for ch in text
                   if unicodedata.category(ch) != "Cf" or ch in "\u200c\u200d")
    if fold_case:
        text = text.casefold()
    text = text.strip(_LABEL_WRAP).rstrip(_LABEL_CLOSE)
    return _separator_re().sub(" ", text)


def _as_number(text: str) -> Optional[float]:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def match_label(predicted: Any, valid_labels: Sequence[Any]) -> Optional[Any]:
    """Match a model label to the allowed label it names, or None.

    Ignores case, width, invisible direction marks, surrounding quotes or
    markdown, closing punctuation, and whether words are joined by a space,
    ``_`` or ``-``. A number names the label with the same value ("4.0" is
    the label "4" of a rating scale). Labels that differ only in case are
    told apart by case. It never matches on part of a word: "correct" is
    inside "Incorrect." and "no" inside "unknown", so that would record a
    verdict the model did not give.
    """
    if predicted is None or isinstance(predicted, (dict, list)):
        return None
    predicted = str(predicted)
    if not predicted.strip():
        return None
    if predicted.strip() in valid_labels:
        return predicted.strip()
    simplified = _simplify_label(predicted)
    if not simplified:
        return None
    matches = [lab for lab in valid_labels if _simplify_label(lab) == simplified]
    if len(matches) > 1:
        exact = _simplify_label(predicted, fold_case=False)
        matches = [lab for lab in matches
                   if _simplify_label(lab, fold_case=False) == exact]
    if not matches:
        number = _as_number(simplified)
        if number is not None:
            matches = [lab for lab in valid_labels
                       if _as_number(_simplify_label(lab)) == number]
    return matches[0] if len(matches) == 1 else None


def _mention_re(label: str) -> "re.Pattern":
    """A whole-word, case-insensitive mention of ``label`` in free text, its
    words joined by a space, ``_`` or ``-``. A label with no letters or
    digits ("+", "-") counts only where it stands alone."""
    label = label.strip()
    words = [re.escape(w) for w in re.split(r"[\s_-]+", label) if w]
    if not words:
        return re.compile(r"(?<!\S)" + re.escape(label) + r"(?=[\s.,;:!?]|$)")
    before, after = word_edges(label)
    return re.compile(before + r"[\s_-]+".join(words) + after, re.IGNORECASE)


def _is_list_marker_or_range(text: str, start: int, end: int) -> bool:
    """A symbol that starts a line with more text after it is a list bullet
    ("- The tone is upbeat"), and one between two numbers is a range
    ("3 - 5"). Neither names a label. A symbol alone on its line ("+", or
    "Answer:" then "+" below it) is an answer."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    rest_of_line = text[end:] if line_end == -1 else text[end:line_end]
    if not text[line_start:start].strip() and rest_of_line.strip():
        return True
    before = text[:start].rstrip()
    after = text[end:].lstrip()
    return bool(before) and bool(after) and before[-1].isdigit() and after[0].isdigit()


def find_named_label(text: str, valid_labels: Sequence[Any]) -> Optional[Any]:
    """The one label ``text`` names as a whole word, or None.

    "correct" is inside "incorrect" and "no" inside "know", so any shared
    text is not enough. A label seen only inside a longer one ("relevant" in
    "not relevant") was not named on its own, and a reply that names two
    labels names neither.
    """
    found = {}
    for label in valid_labels:
        name = str(label).strip()
        if not name:
            continue
        symbol_only = not re.search(f"[{word_class()}]", name)
        spans = [m.span() for m in _mention_re(name).finditer(text)
                 if not (symbol_only and _is_list_marker_or_range(text, *m.span()))]
        if spans:
            found[label] = spans

    def inside_another(label, span):
        return any(o[0] <= span[0] and span[1] <= o[1] and o != span
                   for other, spans in found.items() if other != label
                   for o in spans)

    named = [label for label, spans in found.items()
             if any(not inside_another(label, s) for s in spans)]
    return named[0] if len(named) == 1 else None
