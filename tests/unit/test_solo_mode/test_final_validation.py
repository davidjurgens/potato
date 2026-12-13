"""Final validation in solo mode.

Nothing drew the validation sample, so the first visit to the validation page
found nothing to check and completed the project without a person looking at
one LLM label; and the accuracy shown was a placeholder 0. The sample is now
drawn on reaching FINAL_VALIDATION, each check records whether the person
agreed with the LLM, and the project completes only when they agreed often
enough (thresholds.end_human_annotation_agreement), else returns to active
annotation.
"""

import logging

import pytest

from potato.solo_mode.config import parse_solo_mode_config
from potato.solo_mode.phase_controller import SoloPhase
from tests.unit.test_solo_mode.test_manager import _make_manager, _make_prediction, _make_solo_config


def _at_final_validation(mgr, n=6, minimum=4, agreement=0.75):
    mgr.config.thresholds.minimum_validation_sample = minimum
    mgr.config.thresholds.end_human_annotation_agreement = agreement
    for i in range(n):
        mgr.set_llm_prediction(f"i{i}", "sentiment", _make_prediction(f"i{i}", label="positive",
                                                                      confidence=0.3 + i * 0.1))
    mgr.phase_controller.state.current_phase = SoloPhase.FINAL_VALIDATION
    return mgr


@pytest.fixture
def mgr():
    return _at_final_validation(_make_manager())


def test_reaching_final_validation_draws_a_sample(mgr):
    sample = mgr.ensure_validation_sample()
    assert len(sample) == 4
    assert set(sample) <= {f"i{i}" for i in range(6)}
    assert mgr.get_validation_progress()["remaining"] == 4
    # Drawn once: a second call returns the same sample.
    assert mgr.ensure_validation_sample() == sample


def test_the_validation_page_has_samples_to_check(mgr):
    samples = mgr.get_validation_samples()
    assert len(samples) == 4 and all(s["llm_label"] == "positive" for s in samples)


def test_agreement_is_measured(mgr):
    sample = mgr.ensure_validation_sample()
    mgr.record_validation(sample[0], "positive")
    mgr.record_validation(sample[1], "negative")
    progress = mgr.get_validation_progress()
    assert progress["agreements"] == 1 and progress["validation_accuracy"] == 0.5


def test_enough_agreement_completes_the_project(mgr):
    for iid in mgr.ensure_validation_sample():
        mgr.record_validation(iid, "positive")
    assert mgr.finish_validation() == SoloPhase.COMPLETED
    assert mgr.phase_controller.get_current_phase() == SoloPhase.COMPLETED


def test_too_little_agreement_returns_to_annotation(mgr):
    sample = mgr.ensure_validation_sample()
    for n, iid in enumerate(sample):
        mgr.record_validation(iid, "positive" if n == 0 else "negative")
    assert mgr.finish_validation() == SoloPhase.ACTIVE_ANNOTATION
    assert mgr.phase_controller.get_current_phase() == SoloPhase.ACTIVE_ANNOTATION
    assert mgr.validation_sample_ids == set()


def test_no_llm_only_labels_means_nothing_to_sample():
    mgr = _make_manager()
    mgr.phase_controller.state.current_phase = SoloPhase.FINAL_VALIDATION
    assert mgr.ensure_validation_sample() == []


def test_unwired_settings_are_named_at_load(caplog):
    with caplog.at_level(logging.WARNING, logger="potato.solo_mode.config"):
        _make_solo_config(thresholds={"confidence_high": 0.9},
                          prompt_optimization={"accuracy_weight": 0.5,
                                               "optimization_interval_seconds": 60})
    text = " ".join(r.getMessage() for r in caplog.records)
    for key in ("thresholds.confidence_high", "prompt_optimization.accuracy_weight",
                "prompt_optimization.optimization_interval_seconds"):
        assert key in text


def test_a_config_without_them_says_nothing(caplog):
    with caplog.at_level(logging.WARNING, logger="potato.solo_mode.config"):
        _make_solo_config()
    assert "no effect yet" not in " ".join(r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("llm,human", [
    (3, "3"), (3.0, "3"), ("Positive", " positive "), (["a", "b"], "b, a"),
    ({"label": "x", "confidence": 0.3}, "x"), (["a"], "a"),
])
def test_a_label_the_form_sends_as_text_still_agrees(llm, human):
    """The person's label arrives as form text; compared raw, a likert 3
    never equalled "3" and the project could never pass validation."""
    from potato.solo_mode.validation_tracker import same_label
    assert same_label(llm, human)


@pytest.mark.parametrize("llm,human", [("pos", "neg"), (["a", "b"], "a"), (3, "4")])
def test_a_different_label_does_not_agree(llm, human):
    from potato.solo_mode.validation_tracker import same_label
    assert not same_label(llm, human)


def test_a_validation_post_for_an_item_outside_the_sample_labels_nothing(mgr):
    sample = mgr.ensure_validation_sample()
    outside = next(f"i{i}" for i in range(6) if f"i{i}" not in sample)
    assert mgr.record_validation(outside, "positive") is False
    assert outside not in mgr.human_labeled_ids


def test_an_empty_sample_completes_on_both_paths():
    mgr = _make_manager()
    mgr.phase_controller.state.current_phase = SoloPhase.FINAL_VALIDATION
    assert mgr.ensure_validation_sample() == []
    assert mgr.finish_validation() == SoloPhase.COMPLETED


def test_progress_counts_what_the_accuracy_counts(mgr):
    sample = mgr.ensure_validation_sample()
    mgr.human_labeled_ids.add(sample[0])  # labeled elsewhere, not validated
    mgr.record_validation(sample[1], "positive")
    progress = mgr.get_validation_progress()
    assert progress["validated"] == 1 and progress["remaining"] == len(sample) - 1


@pytest.mark.parametrize("llm,human", [(None, ""), ("", " "), ([], ""), ("x", ""),
                                       ([""], [""]), ([" ", None], "x")])
def test_an_empty_label_agrees_with_nothing(llm, human):
    from potato.solo_mode.validation_tracker import same_label
    assert not same_label(llm, human)


def test_a_label_spelled_nan_agrees_with_itself():
    from potato.solo_mode.validation_tracker import same_label
    assert same_label("nan", "NaN") and not same_label("nan", "inf")


def test_a_blank_member_in_a_label_list_is_ignored():
    from potato.solo_mode.validation_tracker import same_label
    assert same_label(["a", ""], "a") and same_label(["b", None, "a"], "a, b")
