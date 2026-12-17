"""
When annotators' answers agree, and what counts as the same answer.

One definition, used by the adjudication queue, the final dataset, rater
scoring against adjudicated labels and the ``panel_csv`` export. Each of them
used to compare answers its own way, and they disagreed: a rater's stored text
answer ``{"text_box": "a"}`` never matched the adjudicator's ``"a"``, and the
export settled an item scheme by scheme while the server settled it whole.

``answer_key`` turns any form an answer arrives in (a rater's stored
``{label: value}``, a decision's bare label, list or value) into one string,
so two answers are the same exactly when their keys are equal. ``settle``
decides whether an item's answers settle it without the adjudicator.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, Dict, Iterable, Mapping, Optional, Set, Tuple

#: Types whose answer is a set of labels.
CHOICE_TYPES = ("radio", "select", "multiselect", "likert")
#: Types whose answer is one label, which a majority can settle.
ONE_ANSWER_TYPES = ("radio", "select", "likert")
#: Types whose answer is a number, compared as one.
NUMBER_TYPES = ("number", "slider")

#: The key for "Nothing to mark here".
NOTHING = "\x00nothing"


def _scalar(value: Any, numeric: bool) -> str:
    text = str(value).strip()
    if numeric:
        try:
            number = float(text)
        except ValueError:
            return text
        if math.isfinite(number) and number.is_integer():
            return str(int(number))
        return repr(number)
    return text


def answer_key(scheme: Mapping[str, Any], value: Any) -> str:
    """One comparable string for an answer to ``scheme``; "" for none."""
    if value is None or value == "" or value == [] or value == {}:
        return ""
    atype = scheme.get("annotation_type")
    numeric = atype in NUMBER_TYPES
    if atype in CHOICE_TYPES:
        if isinstance(value, dict):
            chosen = [k for k, v in value.items()
                      if v not in (False, None, "", 0, "false")]
        elif isinstance(value, (list, tuple, set)):
            chosen = list(value)
        else:
            chosen = [value]
        return "|".join(sorted(str(c) for c in chosen))
    if isinstance(value, dict):
        items = {str(k): v for k, v in value.items() if v not in (None, "")}
        if not items:
            return ""
        if len(items) == 1:
            # {"text_box": "a"}, {"number": "1"}, {"slider": "8"}: the value
            # is the answer, and a decision holds it bare.
            return _scalar(next(iter(items.values())), numeric)
        return "|".join(f"{k}={_scalar(v, numeric)}" for k, v in sorted(items.items()))
    if isinstance(value, (list, tuple, set)):
        return "|".join(sorted(_scalar(v, numeric) for v in value))
    return _scalar(value, numeric)


def settle(votes: Mapping[str, Mapping[str, str]],
           schemes: Mapping[str, Mapping[str, Any]],
           rule: str = "unanimous",
           ) -> Optional[Tuple[Dict[str, str], Set[str]]]:
    """Whether an item's answers settle it, and how.

    ``votes`` is ``{annotator: {scheme: answer_key}}``. Under ``unanimous``
    every scheme two or more annotators answered must have one answer.
    Under ``majority`` a one-answer scheme is settled by an answer more than
    half of those who answered it gave; other schemes still need every
    annotator to agree. The item is settled as a whole or not at all.

    Returns ``({scheme: winning key}, the annotators who gave a winning
    answer)``, or None. A scheme fewer than two annotators answered settles
    nothing and is not in the result; an item where none has two is None.
    """
    labels: Dict[str, str] = {}
    voters: Set[str] = set()
    names = []
    for answers in votes.values():
        names.extend(n for n in answers if n not in names)
    for name in names:
        given = {u: a[name] for u, a in votes.items() if a.get(name)}
        if len(given) < 2:
            continue
        top, count = Counter(given.values()).most_common(1)[0]
        one_answer = (schemes.get(name) or {}).get("annotation_type") in ONE_ANSWER_TYPES
        if count < len(given) and not (rule == "majority" and one_answer
                                       and count * 2 > len(given)):
            return None
        labels[name] = top
        voters.update(u for u, v in given.items() if v == top)
    return (labels, voters) if labels else None


def source_name(rule_used: str, kinds: Iterable[str]) -> str:
    """``unanimous`` / ``majority``, with ``_machine`` or ``_mixed`` by who gave it."""
    kinds = set(kinds)
    if kinds == {"human"}:
        return rule_used
    return f"{rule_used}_machine" if kinds == {"machine"} else f"{rule_used}_mixed"


def unanimous(votes: Mapping[str, Mapping[str, str]]) -> bool:
    """Whether every scheme two or more answered has one answer."""
    for name in {n for a in votes.values() for n in a}:
        given = {a[name] for a in votes.values() if a.get(name)}
        if len(given) > 1:
            return False
    return True
