"""Span gold answers for training questions: parsed at load, graded by
overlap. A span question used to be unpassable unless its answer was
{"nothing_here": true}, because grading never read spans."""

import pytest

from potato.server_utils.config_module import training_gold
from potato.server_utils.training_grading import (
    check_training_answer, span_answer_is_correct, span_gold)

SCHEME = {"name": "people", "annotation_type": "span", "labels": ["PER", "ORG"]}
TEXT = "Ada Lovelace met Charles Babbage."


def test_words_become_offsets():
    spans, problem = span_gold([{"label": "PER", "text": "Charles Babbage"}], SCHEME, TEXT)
    assert problem is None and spans == [{"label": "PER", "start": 17, "end": 32, "field": ""}]


def test_the_nth_occurrence_can_be_named():
    spans, _ = span_gold([{"label": "PER", "text": "a", "occurrence": 2}], SCHEME, "a b a")
    assert spans[0]["start"] == 4


@pytest.mark.parametrize("answer,needle", [
    ("Ada", "list of spans"),
    ([{"text": "Ada"}], "needs a label"),
    ([{"label": "LOC", "text": "Ada"}], "not a label"),
    ([{"label": "PER", "text": "Grace"}], "does not occur"),
    ([{"label": "PER", "start": 5, "end": 2}], "do not fit"),
    ([{"label": "PER", "start": 0, "end": 99}], "do not fit"),
    ([{"label": "PER"}], "needs start and end"),
])
def test_a_gold_answer_no_one_could_match_is_refused(answer, needle):
    spans, problem = span_gold(answer, SCHEME, TEXT)
    assert spans is None and needle in problem


def test_link_schemes_can_only_be_answered_nothing_here():
    schemes = [{"name": "rel", "annotation_type": "span_link", "labels": ["x"],
                "span_schema": "people"}]
    _, problem = training_gold(schemes, "rel", [{"label": "x"}], TEXT)
    assert problem and "nothing_here" in problem


def _span(label, start, end, field=""):
    return {"label": label, "start": start, "end": end, "field": field}


GOLD = [_span("PER", 0, 12), _span("PER", 17, 32)]


@pytest.mark.parametrize("user,ok", [
    ([_span("PER", 17, 32), _span("PER", 0, 12)], True),       # order does not matter
    ([_span("PER", 4, 12), _span("PER", 17, 32)], True),       # 8/12 overlap
    ([_span("PER", 0, 3), _span("PER", 17, 32)], False),       # 3/12 overlap
    ([_span("PER", 0, 12)], False),                             # one missing
    ([_span("ORG", 0, 12), _span("PER", 17, 32)], False),      # wrong label
    (GOLD + [_span("PER", 13, 16)], False),                    # extra span
    ([_span("PER", 0, 12, "notes"), _span("PER", 17, 32)], False),  # other field
])
def test_overlap_grading(user, ok):
    assert span_answer_is_correct(user, GOLD, 0.5) is ok


def test_an_empty_gold_list_wants_no_spans():
    types = {"people": "span"}
    assert check_training_answer({}, {"people": []}, schema_types=types)
    assert not check_training_answer({"people": [_span("PER", 0, 3)]}, {"people": []},
                                     schema_types=types)


def test_spans_beside_a_nothing_here_tick_are_wrong():
    types = {"people": "span"}
    answer = {"people": [_span("PER", 0, 3)]}
    assert not check_training_answer(answer, {"people": {"nothing_here": True}},
                                     nothing={"people"}, schema_types=types)


def test_matching_is_one_to_one_not_greedy():
    """Greedy pairing by best overlap took U1 for A and left B with U2 at
    0.3; A-U2 (0.7) and B-U1 (0.54) is a valid pairing (potato-skill)."""
    gold = [_span("PER", 0, 10), _span("PER", 3, 13)]
    user = [_span("PER", 0, 10), _span("PER", 0, 7)]
    assert span_answer_is_correct(user, gold, 0.5)


def test_a_nothing_tick_beside_the_right_spans_is_wrong():
    types = {"people": "span"}
    answer = {"people": GOLD}
    assert check_training_answer(answer, {"people": GOLD}, schema_types=types)
    assert not check_training_answer(answer, {"people": GOLD}, nothing={"people"},
                                     schema_types=types)


def test_offsets_and_words_that_disagree_are_refused():
    _, problem = span_gold([{"label": "PER", "start": 0, "end": 3, "text": "Lovelace"}],
                           SCHEME, TEXT)
    assert problem and "cover" in problem
    spans, problem = span_gold([{"label": "PER", "start": 0, "end": 3, "text": "Ada"}],
                               SCHEME, TEXT)
    assert problem is None and spans[0]["end"] == 3
