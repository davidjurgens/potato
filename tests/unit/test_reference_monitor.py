"""The reference monitor (AI assistance wave 1, idea 4): confident
disagreement with a fixed reference model, its anytime-valid interval, the
flags, which answers count, and a careless annotator caught within a bounded
number of labels."""

import random
from unittest.mock import patch

import pytest

from potato import reference_monitor as rm
from potato.ai.decision_endpoint import DecisionAnswer
from potato.simulator.competence_profiles import CarelessAfterCompetence

LABELS = ["pos", "neg", "neutral"]
SCHEME = {"name": "s", "annotation_type": "radio", "labels": LABELS}


class Label:
    def __init__(self, name):
        self.name = name

    def get_schema(self):
        return "s"

    def get_name(self):
        return self.name


class State:
    def __init__(self, answers):
        self.answers = answers                       # ordered: iid -> label
        self.instance_id_to_order = {iid: n for n, iid in enumerate(answers)}
        self.instance_id_to_behavioral_data = {}

    def get_label_annotations(self, iid):
        return {Label(self.answers[iid]): self.answers[iid]}

    def get_annotated_instance_ids(self):
        return list(self.answers)


class Reference:
    """A calibrated reference: 0.95 on the true label of every item."""

    def __init__(self, truth, gate=None):
        self.truth = truth
        self.gate = gate or {"ready": True, "n": 500, "reason": ""}

    def questions(self, name):
        return ["q"]

    def status(self, name):
        return self.gate

    def predict_many(self, iids, name):
        out = {}
        for iid in iids:
            probs = {l: (0.95 if l == self.truth[iid] else 0.025) for l in LABELS}
            out[iid] = {name: DecisionAnswer(name, self.truth[iid], 0.95, probs)}
        return out


def _config(**monitor):
    return {"annotation_schemes": [SCHEME],
            "decision_assist": {"enabled": True, "reference_monitor": {"enabled": True, **monitor}}}


@pytest.fixture(autouse=True)
def nothing_held_out():
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.is_held_out", lambda c, u, i: False):
        yield


def _team(n_items, careless_after=None, seed=0):
    rng = random.Random(seed)
    truth = {f"i{k}": rng.choice(LABELS) for k in range(n_items)}

    def answers(profile):
        out = {}
        for iid, label in truth.items():
            correct = profile.should_be_correct()
            out[iid] = label if correct else profile.select_wrong_answer(label, LABELS)
        return out

    random.seed(seed)
    states = {f"good{n}": State(answers(CarelessAfterCompetence(good_items=10 ** 6)))
              for n in range(4)}
    if careless_after is not None:
        states["careless"] = State(answers(CarelessAfterCompetence(good_items=careless_after)))
    return states, Reference(truth)


def test_a_careless_annotator_is_flagged_and_careful_ones_are_not():
    states, reference = _team(120, careless_after=30)
    result = rm.report(_config(), states, reference)["schemas"]["s"]
    careless = result["annotators"]["careless"]
    assert "above the team" in careless["flags"]
    assert careless["items"]                              # the items behind the flag
    assert all(not result["annotators"][f"good{n}"]["flags"] for n in range(4))


def test_a_change_partway_through_is_flagged_as_rising():
    # Careful for the first half, careless for the second: the later answers'
    # interval sits above the earlier ones'.
    states, reference = _team(120, careless_after=60)
    careless = rm.report(_config(), states, reference)["schemas"]["s"]["annotators"]["careless"]
    assert "rising" in careless["flags"]
    assert careless["later"][0] > careless["earlier"][1]


def test_the_flag_fires_within_a_bounded_number_of_labels():
    # Careless from the 31st item: flagged by 90 items in, on every seed.
    for seed in range(5):
        states, reference = _team(90, careless_after=30, seed=seed)
        careless = rm.report(_config(), states, reference)["schemas"]["s"]["annotators"]["careless"]
        assert "above the team" in careless["flags"], seed


def test_no_flag_before_min_labels():
    states, reference = _team(20, careless_after=0)
    careless = rm.report(_config(min_labels=30), states, reference)["schemas"]["s"]["annotators"]["careless"]
    assert careless["flags"] == []


def test_rates_are_reported_per_label():
    states, reference = _team(60)
    entry = rm.report(_config(), states, reference)["schemas"]["s"]["annotators"]["good0"]
    assert set(entry["by_label"]) <= set(LABELS)
    assert 0 <= entry["interval"][0] <= entry["rate"] <= entry["interval"][1] <= 1


def test_assisted_answers_do_not_count():
    state = State({"i1": "pos"})
    config = {**_config(), "ai_support": {"enabled": True}}
    assert rm.counted_answer(config, "u", "i1", state, SCHEME) is None      # a suggestion was on
    assert rm.counted_answer(_config(), "u", "i1", state, SCHEME) == "pos"
    from potato.ai.exposure import log_exposure
    log_exposure(state, "i1", "s", "option_sets", "before_answer")
    assert rm.counted_answer(_config(), "u", "i1", state, SCHEME) is None   # a set was shown first
    looked = State({"i2": "neg"})
    log_exposure(looked, "i2", "s", "second_look", "after_answer", first_answer={"s": "pos"})
    assert rm.counted_answer(config, "u", "i2", looked, SCHEME) == "pos"    # the first answer


@pytest.mark.parametrize("page", [
    {"chat_support": {"enabled": True}},
    {"keyword_highlights_file": "keywords.tsv"},
    {"keyword_highlight_settings": {"random_word_probability": 0.1}},
])
def test_answers_on_a_page_with_unrecorded_assistance_do_not_count(page):
    state = State({"i1": "pos"})
    assert rm.counted_answer({**_config(), **page}, "u", "i1", state, SCHEME) is None


def test_a_pre_annotated_item_does_not_count():
    # The renderer records a pre-annotation exposure before the answer.
    from potato.ai.exposure import log_exposure
    state = State({"i1": "pos", "i2": "neg"})
    log_exposure(state, "i1", "", "pre_annotation", "before_answer", shown=["s"])
    assert rm.counted_answer(_config(), "u", "i1", state, SCHEME) is None
    assert rm.counted_answer(_config(), "u", "i2", state, SCHEME) == "neg"


@pytest.mark.parametrize("change, message", [
    ({"confident": 1.2}, "between 0 and 1"),
    ({"implausible": 0.95, "confident": 0.9}, "below confident"),
    ({"min_labels": 0}, "at least 1"),
])
def test_bad_settings_are_refused(change, message):
    with pytest.raises(ValueError, match=message):
        rm.validate(_config(**change))


def test_a_scheme_waits_for_the_calibration_gate():
    """potato-website: the monitor read "0.9 sure" from an uncalibrated model;
    every other feature that acts on a probability waits for the gate."""
    states, reference = _team(120, careless_after=30)
    reference.gate = {"ready": False, "n": 12,
                      "reason": "the calibration was fitted on 12 labelled items"}
    entry = rm.report(_config(), states, reference)["schemas"]["s"]
    assert entry["gate_closed"] is True and "annotators" not in entry
    assert "fitted on 12" in entry["error"]
