"""Triage answers are stored as ``{Label(scheme, "decision"): "accept"}``: the
label name is the widget's key and the answer is the value. Agreement read
the label name, so every annotator "chose" decision and any triage scheme
scored perfect agreement, however the annotators split."""

import pytest

from tests.unit.test_iaa_dispatcher_gathering import run_report

TRIAGE = {"annotation_type": "triage", "name": "keep", "description": "Keep?"}


def _answers(*decisions):
    return {f"i{n}": {("keep", "decision"): d} for n, d in enumerate(decisions, 1)}


def test_opposite_triage_answers_are_disagreement():
    metrics = run_report({"alice": _answers("accept", "reject", "accept"),
                          "bob": _answers("reject", "accept", "reject")}, TRIAGE)
    assert metrics["n_items"] == 3
    assert metrics["alpha_nominal"] < 0.0


def test_matching_triage_answers_agree():
    same = _answers("accept", "reject", "accept")
    metrics = run_report({"alice": same, "bob": same}, TRIAGE)
    assert metrics["alpha_nominal"] == pytest.approx(1.0)


def test_skip_is_not_an_answer():
    from potato.server_utils.iaa.dispatcher import packed_answer
    assert packed_answer(TRIAGE, {"decision": "skip"}) == []
    assert packed_answer(TRIAGE, {"decision": "accept"}) == ["accept"]
