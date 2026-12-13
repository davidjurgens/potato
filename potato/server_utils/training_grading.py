"""
Grading for training-phase practice questions.

Lives outside ``routes.py`` so the storage layer can call it without importing the
whole route module — ``user_state_management.check_training_pass`` grades from stored
annotations, and a route-level import there would be circular.

The ``user_answer`` argument is the **collapsed** ``{schema: comparable_value}`` map
from :mod:`potato.server_utils.answer_collapse`, never raw form data. That distinction
is the whole fix: form field names are ``schema`` for radio/likert but
``schema:::label`` for everything else, so grading against raw form keys could only
ever match those two types and scored every multiselect, text, select and number answer
wrong regardless of what the user picked.
"""

import logging
from typing import Any, Collection, Dict, List, Optional

logger = logging.getLogger(__name__)


#: Minimum geometric similarity for a training answer to count as correct.
#: 0.5 IoU is the COCO detection convention: close enough that the annotator
#: clearly found and outlined the right thing, loose enough that a few pixels
#: of boundary difference is not a failure.
DEFAULT_GEOMETRY_TOLERANCE = 0.5


def is_nothing_answer(value: Any) -> bool:
    """True for the gold answer ``{"nothing_here": true}``: the trainee should
    tick "Nothing to mark here" (schemas/nothing_option.py) and mark nothing."""
    return isinstance(value, dict) and value == {"nothing_here": True}


def _has_content(value: Any, annotation_type: str = "") -> bool:
    """Whether a collapsed answer holds marks, not an empty structure.

    Judged by the type's ANSWER_KEYS (annotation_values), as the required
    check is: a video blob always carries its metadata and a tier map its time
    slots, so without the type an untouched widget read as marked.
    """
    import json as _json
    from potato.server_utils.annotation_values import value_has_answer
    if value is None:
        return False
    if isinstance(value, (list, tuple, set, dict)):
        if isinstance(value, set):
            value = sorted(value, key=str)
        value = _json.dumps(value, default=str)
    return value_has_answer(value, annotation_type or "", "_data")


#: Scheme types whose answer is a set of text spans, graded by overlap.
SPAN_TYPES = ("span",)
#: Scheme types that store links or events between spans. Their marks live in
#: stores training does not read, so only {"nothing_here": true} is gradable.
UNGRADED_MARK_TYPES = ("span_link", "coreference", "event_annotation")


def span_gold(answer: Any, scheme: Dict[str, Any], text: str):
    """A span scheme's gold answer as ``[{label, start, end, field}]``, or a
    problem string.

    Each gold span names a ``label`` and either ``start``/``end`` (character
    offsets into the question's text, end exclusive) or ``text`` (the words
    it covers; the first occurrence is used, or the ``occurrence``-th,
    counting from 1). ``field`` names the item field when the scheme marks
    one other than the main text. An empty list means "no spans"."""
    if not isinstance(answer, list):
        return None, ("a span question's answer is a list of spans "
                      "([{label, start, end}] or [{label, text}]), or {nothing_here: true}")
    labels = set()
    for entry in scheme.get("labels") or []:
        name = entry.get("name") if isinstance(entry, dict) else entry
        if name is not None:
            labels.add(str(name))
    out = []
    for n, span in enumerate(answer, 1):
        if not isinstance(span, dict) or "label" not in span:
            return None, f"span {n} needs a label"
        label = str(span["label"])
        if labels and label not in labels:
            return None, f"span {n}: {label!r} is not a label of this scheme"
        field = str(span.get("field") or "")
        if "start" in span or "end" in span:
            try:
                start, end = int(span["start"]), int(span["end"])
            except (KeyError, TypeError, ValueError):
                return None, f"span {n} needs whole-number start and end"
            if not 0 <= start < end or (not field and end > len(text)):
                return None, (f"span {n}: start {start} and end {end} do not fit a "
                              f"text of {len(text)} characters")
            words = span.get("text")
            if isinstance(words, str) and words and not field and text[start:end] != words:
                return None, (f"span {n}: start {start} and end {end} cover "
                              f"{text[start:end]!r}, not {words!r}")
        elif isinstance(span.get("text"), str) and span["text"]:
            if field:
                return None, f"span {n}: give start and end for a span on field {field!r}"
            words, nth = span["text"], span.get("occurrence", 1)
            if not isinstance(nth, int) or nth < 1:
                return None, f"span {n}: occurrence counts from 1"
            start = -1
            for _ in range(nth):
                start = text.find(words, start + 1)
                if start < 0:
                    return None, f"span {n}: {words!r} does not occur {nth} time(s) in the text"
            end = start + len(words)
        else:
            return None, f"span {n} needs start and end, or the text it covers"
        out.append({"label": label, "start": start, "end": end, "field": field})
    return out, None


def span_answer_is_correct(user_value: Any, correct_value: Any, tolerance: float) -> bool:
    """Every gold span matched one-to-one by a trainee span with the same
    label and field and character overlap (intersection over union) of at
    least ``tolerance``, with no extra spans. The same rule as drawn shapes:
    a missed span, an extra span or a wrong label is wrong."""
    def spans(value):
        out = []
        for s in value or []:
            if isinstance(s, dict):
                try:
                    out.append((str(s.get("label")), str(s.get("field") or ""),
                                int(s["start"]), int(s["end"])))
                except (KeyError, TypeError, ValueError):
                    continue
        return out

    gold, user = spans(correct_value), spans(user_value)
    if len(gold) != len(user):
        return False
    # Which trainee spans could stand for each gold span.
    fits: List[List[int]] = []
    for gl, gf, gs, ge in gold:
        row = []
        for j, (ul, uf, us, ue) in enumerate(user):
            if gl != ul or gf != uf:
                continue
            inter = max(0, min(ge, ue) - max(gs, us))
            union = max(ge, ue) - min(gs, us)
            if union and inter / union >= tolerance:
                row.append(j)
        fits.append(row)
    # A one-to-one assignment covering every gold span (augmenting paths).
    # Pairing greedily by best overlap could take the span another gold
    # span needed and fail an answer that has a valid pairing.
    owner: Dict[int, int] = {}

    def assign(i: int, seen: set) -> bool:
        for j in fits[i]:
            if j in seen:
                continue
            seen.add(j)
            if j not in owner or assign(owner[j], seen):
                owner[j] = i
                return True
        return False

    return all(assign(i, set()) for i in range(len(gold)))


def scheme_types(schemes: Any) -> Dict[str, str]:
    """Scheme name -> annotation_type, for ``check_training_answer``."""
    return {s.get("name"): s.get("annotation_type", "")
            for s in (schemes or []) if isinstance(s, dict) and s.get("name")}


def looks_like_geometry(value: Any) -> bool:
    """True if a value is (or parses to) a list of annotation objects."""
    import json as _json

    parsed = value
    if isinstance(parsed, str):
        try:
            parsed = _json.loads(parsed)
        except (ValueError, TypeError):
            return False
    if not isinstance(parsed, list) or not parsed:
        return False
    return all(isinstance(o, dict) and "type" in o for o in parsed)


def geometry_answer_is_correct(user_value: Any, correct_value: Any,
                                tolerance: float) -> bool:
    """
    Grade a drawn answer by overlap rather than equality.

    Exact comparison is the wrong test for geometry: two people never produce
    byte-identical shapes, so a string match scored EVERY image training answer
    wrong and no trainee could pass a practice image question no matter how
    well they drew.

    Grading is stricter than the agreement measure in ``annotation_values``,
    and deliberately so. Agreement gives partial credit for "right place, wrong
    label", because that IS partial agreement. Training is pass/fail against a
    known answer, and calling a cat a dog is exactly the mistake training
    exists to catch — so every gold shape must be matched by a user shape of
    the SAME label at or above ``tolerance``, with no extras.
    """
    from potato.server_utils import annotation_values
    from potato.server_utils.iaa import geometry

    scheme = {"annotation_type": "image_annotation"}

    def _objects(value):
        return annotation_values.comparable_value(
            scheme, {"_data": value} if isinstance(value, str) else value)

    user_objects = _objects(user_value)
    gold_objects = _objects(correct_value)

    if not gold_objects:
        return not user_objects
    # Drawing extra shapes is as wrong as missing one; a trainee who boxes
    # everything on the image would otherwise always "find" the gold object.
    if len(user_objects) != len(gold_objects):
        return False

    matches, unmatched_gold, unmatched_user = geometry.match_instances(
        gold_objects, user_objects, threshold=tolerance)
    if unmatched_gold or unmatched_user:
        return False

    return all(gold_objects[i].get("label") == user_objects[j].get("label")
               for i, j, _ in matches)


def check_training_answer(user_answer: Dict[str, Any],
                          correct_answers: Dict[str, Any],
                          geometry_tolerance: float = DEFAULT_GEOMETRY_TOLERANCE,
                          nothing: Optional[Collection[str]] = None,
                          schema_types: Optional[Dict[str, str]] = None) -> bool:
    """
    Check if the user's answer matches the correct answers.

    Handles different annotation types:
    - Radio/single select: case-insensitive string comparison
    - Multiselect/checkbox: set comparison (order-independent)
    - Likert/number: numeric comparison
    - Text: exact or fuzzy string match

    Args:
        user_answer: Collapsed ``{schema: comparable_value}`` answers.
        correct_answers: Gold answers by schema name, from the training data file.
            ``{"nothing_here": true}`` means the scheme has nothing to mark.
        nothing: The schemes the trainee ticked "Nothing to mark here" on.
        schema_types: Scheme name -> annotation_type, so an empty widget's
            stored structure is not read as marks.

    Returns:
        True if all answers are correct, False otherwise
    """
    ticked = set(nothing or ())
    for schema_name, correct_value in correct_answers.items():
        # "Nothing to mark here": the box ticked and no marks. Marks beside a
        # tick are the answer, so they make it wrong.
        if is_nothing_answer(correct_value):
            if schema_name not in ticked or _has_content(
                    user_answer.get(schema_name), (schema_types or {}).get(schema_name, "")):
                return False
            continue

        # Spans are graded by overlap with the gold spans. An empty gold
        # list asks for no spans, so a missing answer is right there. A
        # "Nothing to mark here" tick beside spans contradicts them.
        if (schema_types or {}).get(schema_name) in SPAN_TYPES:
            if schema_name in ticked and correct_value:
                return False
            if not span_answer_is_correct(user_answer.get(schema_name) or [],
                                          correct_value, geometry_tolerance):
                return False
            continue

        if schema_name not in user_answer:
            return False

        user_value = user_answer[schema_name]

        # Drawn answers (boxes, polygons, masks, points) are graded by overlap.
        # Checked before the list branch below, because a geometry answer IS a
        # list and would otherwise be set-compared as if the objects were
        # labels — which no two annotators ever match exactly.
        if looks_like_geometry(correct_value):
            if not geometry_answer_is_correct(user_value, correct_value,
                                               geometry_tolerance):
                return False
            continue

        # A chemical structure key ({smiles | molfile | inchikey,
        # substructure, ...}) is graded by structure, not by text.
        from potato.chemistry.structures import answer_is_correct, is_answer_key
        if is_answer_key(correct_value):
            if not answer_is_correct(user_value, correct_value):
                return False
            continue

        # Handle multiselect/checkbox (list comparison)
        if isinstance(correct_value, list):
            if isinstance(user_value, list):
                # Compare as strings: the collapse yields label names while a gold
                # answer may be written as numbers (e.g. likert points).
                if {str(v) for v in user_value} != {str(v) for v in correct_value}:
                    return False
            elif isinstance(user_value, str):
                # Single value submitted, check if it's the only correct answer
                if len(correct_value) != 1 or user_value not in correct_value:
                    return False
            else:
                return False
        # Handle numeric values
        elif isinstance(correct_value, (int, float)):
            try:
                if float(user_value) != float(correct_value):
                    return False
            except (ValueError, TypeError):
                return False
        # Handle string comparison (radio, text)
        else:
            if str(user_value).strip().lower() != str(correct_value).strip().lower():
                return False

    return True
