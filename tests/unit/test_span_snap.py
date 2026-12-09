"""Span boundary snapping (AI assistance wave 3, idea 16)."""

from unittest.mock import patch

import pytest

from potato.ai import span_snap as ss
from potato.ai.exposure import exposures

TEXT = "Dr. Ada Lovelace wrote notes"
#        0123456789012345678901234567
OFFSETS = [(0, 3), (4, 7), (8, 16), (17, 22), (23, 28)]
O, B, I = ({"O": 0.9, "B-PER": 0.05, "I-PER": 0.05}, {"O": 0.05, "B-PER": 0.9, "I-PER": 0.05},
           {"O": 0.05, "B-PER": 0.05, "I-PER": 0.9})
PROBS = [O, B, I, O, O]          # "Ada Lovelace" is the person


def tokens():
    return ss.boundary_probabilities(OFFSETS, PROBS)


def test_boundary_probabilities_mark_the_start_and_end_of_the_span():
    t = tokens()
    assert t[1][2] == pytest.approx(0.9)                       # starts on Ada
    assert t[2][3] == pytest.approx(0.95 * (1 - 0.05))         # ends on Lovelace
    assert t[1][3] < 0.2                                       # Ada is followed by an I tag


def test_edges_near_a_boundary_snap_to_it():
    # Drawn from the middle of "Ada" to the middle of "Lovelace".
    assert ss.snap(5, 12, tokens(), 0.8, 2) == {"start": 4, "end": 16, "snapped": True}


def test_edges_far_from_any_boundary_stay():
    assert ss.snap(23, 28, tokens(), 0.8, 1)["snapped"] is False


def test_a_snap_never_empties_or_inverts_a_span():
    t = [(0, 3, 0.0, 0.0), (4, 7, 0.0, 0.9), (8, 16, 0.9, 0.0)]
    assert ss.snap(4, 10, t, 0.8, 2) == {"start": 4, "end": 10, "snapped": False}


class State:
    def __init__(self):
        self.instance_id_to_behavioral_data = {}


CONFIG = {"annotation_schemes": [{"name": "ents", "annotation_type": "span"}],
          "span_snapping": {"enabled": True, "schemes": ["ents"]}}


@pytest.fixture(autouse=True)
def plain():
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.assist_withheld", lambda c, u, i: i == "held"):
        yield


def test_suggest_records_snaps_and_undos():
    state = State()
    for _ in range(2):
        result = ss.suggest(CONFIG, state, "u1", "i1", "ents", 5, 12, TEXT, tokens_for=lambda t: tokens())
    assert result["start"] == 4 and result["end"] == 16
    assert ss.record_undo(state, "i1", "ents")
    [record] = exposures(state, "i1", "span_snapping")
    assert record["snaps"] == 2 and record["undos"] == 1


@pytest.mark.parametrize("iid, scheme", [("held", "ents"), ("i1", "other")])
def test_no_snap_on_held_out_items_or_unlisted_schemes(iid, scheme):
    state = State()
    result = ss.suggest(CONFIG, state, "u1", iid, scheme, 5, 12, TEXT, tokens_for=lambda t: tokens())
    assert result == {"start": 5, "end": 12, "snapped": False} and exposures(state, iid) == []


@pytest.mark.parametrize("block, match", [
    ({"enabled": True, "schemes": ["nope"]}, "span scheme"),
    ({"max_tokens": 9}, "max_tokens"),
    ({"threshold": 0}, "threshold"),
])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        ss.validate({"annotation_schemes": [], "span_snapping": block})
