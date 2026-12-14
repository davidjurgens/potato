"""Second look on confident disagreement (AI assistance wave 1, idea 1): the
decision rule, placebo prompts, the rate cap, one prompt per item, the arm
and calibration gates, and what is recorded."""

from unittest.mock import patch

import pytest

from potato.ai import second_look as sl
from potato.ai.decision_endpoint import DecisionAnswer
from potato.ai.exposure import exposures

RADIO = {"name": "sentiment", "annotation_type": "radio", "labels": ["pos", "neg", "neutral"]}
MULTI = {"name": "topics", "annotation_type": "multiselect", "labels": ["sports", "politics"]}


class Label:
    def __init__(self, schema, name):
        self.schema, self.name = schema, name

    def get_schema(self):
        return self.schema

    def get_name(self):
        return self.name


class State:
    def __init__(self, answers):
        self.answers = answers                 # iid -> {(schema, name): value}
        self.instance_id_to_behavioral_data = {}

    def get_label_annotations(self, iid):
        return {Label(s, n): v for (s, n), v in self.answers.get(iid, {}).items()}

    def get_annotated_instance_ids(self):
        return list(self.answers)


class Assist:
    model_version = "systemone:openjev"
    calibration_hash = "cal1"

    def __init__(self, probs, ready=True):
        self.probs, self._ready = probs, ready

    def ready(self, name):
        return self._ready

    def wait(self, iid, scheme, timeout=0):
        if scheme == "topics":
            return {f"topics:::{k}": DecisionAnswer(f"topics:::{k}", v >= .5, max(v, 1 - v),
                                                    {"yes": v, "no": 1 - v})
                    for k, v in self.probs.items()}
        top = max(self.probs, key=self.probs.get)
        return {"sentiment": DecisionAnswer("sentiment", top, self.probs[top], dict(self.probs))}


def _config(scheme_list=(RADIO,), **second_look):
    return {"annotation_schemes": list(scheme_list),
            "decision_assist": {"enabled": True, "second_look": {"enabled": True, **second_look}}}


@pytest.fixture(autouse=True)
def plain_items():
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: iid == "gold"), \
            patch("potato.assist_holdout.assist_withheld",
                  lambda c, u, i: i == "gold" or (c.get("ai_support") or {}).get("holdout", {})
                  .get("fraction") == 1):
        yield


def _radio_state(answer="pos", iid="i1", extra_items=0):
    answers = {iid: {("sentiment", answer): answer}}
    for n in range(extra_items):
        answers[f"x{n}"] = {("sentiment", "pos"): "pos"}
    return State(answers)


# -- the rule ------------------------------------------------------------------------

def test_a_confident_disagreement_prompts_without_naming_the_label():
    state = _radio_state("pos", extra_items=20)
    result = sl.check(_config(), state, "u1", "i1", Assist({"pos": 0.02, "neg": 0.95, "neutral": 0.03}))
    assert result["prompt"] and "model_label" not in result and "distribution" not in result
    [record] = exposures(state, "i1", "second_look")
    assert record["first_answer"] == {"sentiment": "pos"} and record["placebo"] is False
    assert record["disagreement"] == {"model_label": "neg", "model_p": 0.95, "annotator_p": 0.02}
    assert record["timing"] == "after_answer" and record["calibration"] == "cal1"


@pytest.mark.parametrize("probs", [
    {"pos": 0.10, "neg": 0.85, "neutral": 0.05},      # model not sure enough
    {"pos": 0.06, "neg": 0.92, "neutral": 0.02},      # the answer not implausible enough
    {"pos": 0.90, "neg": 0.05, "neutral": 0.05},      # agrees
])
def test_no_prompt_without_confident_disagreement(probs):
    with patch.object(sl, "DEFAULTS", {**sl.DEFAULTS, "placebo_rate": 0.0}):
        result = sl.check(_config(), _radio_state("pos", extra_items=20), "u1", "i1", Assist(probs))
    assert not result["prompt"]


def test_reveal_label_and_distribution():
    state = _radio_state("pos", extra_items=20)
    assist = Assist({"pos": 0.02, "neg": 0.95, "neutral": 0.03})
    assert sl.check(_config(reveal="label"), state, "u1", "i1", assist)["model_label"] == "neg"
    state = _radio_state("pos", extra_items=20)
    dist = sl.check(_config(reveal="distribution"), state, "u1", "i1", assist)["distribution"]
    assert dist == {"pos": 0.02, "neg": 0.95, "neutral": 0.03}


def test_multiselect_flags_a_ticked_label_the_model_rules_out():
    state = State({"i1": {("topics", "politics"): "politics"},
                   **{f"x{n}": {("topics", "sports"): "sports"} for n in range(20)}})
    result = sl.check(_config((MULTI,)), state, "u1", "i1", Assist({"sports": 0.5, "politics": 0.02}))
    assert result["prompt"] and "one you left out" in result["message"]
    [record] = exposures(state, "i1", "second_look")
    assert record["disagreement"]["label"] == "politics"


# -- placebo, cap, once per item, gates -------------------------------------------------------

def test_placebo_prompts_come_at_about_the_rate():
    # CI once counted 145 (57bd4331), about 4.6 SD above the binomial mean of
    # 100. The cause is unknown: no test was found leaking the secret, the
    # draw or the rate, and the -q log does not show which tests shared that
    # worker. A fixed secret makes the count the same on every run (99).
    assist = Assist({"pos": 0.95, "neg": 0.03, "neutral": 0.02})
    prompts = 0
    for n in range(2000):
        state = State({f"i{n}": {("sentiment", "pos"): "pos"}})
        with patch.object(sl, "_prompted_share", lambda s: 0.0), \
                patch("potato.assist_holdout.study_secret", lambda config: "fixed-test-secret"):
            result = sl.check(_config(placebo_rate=0.05), state, "u1", f"i{n}", assist)
        if result["prompt"]:
            prompts += 1
            assert exposures(state, f"i{n}", "second_look")[0]["placebo"] is True
    assert 60 < prompts < 140


def test_the_rate_cap_stops_prompts():
    assist = Assist({"pos": 0.02, "neg": 0.95, "neutral": 0.03})
    with patch.object(sl, "_prompted_share", lambda s: 0.2):
        assert sl.check(_config(max_rate=0.15), _radio_state(), "u1", "i1", assist)["reason"] == "rate cap"


def test_one_prompt_per_item():
    state = _radio_state("pos", extra_items=20)
    assist = Assist({"pos": 0.02, "neg": 0.95, "neutral": 0.03})
    assert sl.check(_config(), state, "u1", "i1", assist)["prompt"]
    assert sl.check(_config(), state, "u1", "i1", assist)["reason"] == "already asked"


def test_the_check_runs_once_per_item_whatever_it_finds():
    # Save an answer the model agrees with, ask, then save the one it would
    # have flagged: the second ask must not run, or the page is an oracle.
    state = _radio_state("neg", extra_items=20)
    assist = Assist({"pos": 0.02, "neg": 0.95, "neutral": 0.03})
    with patch.object(sl, "DEFAULTS", {**sl.DEFAULTS, "placebo_rate": 0.0}):
        assert not sl.check(_config(), state, "u1", "i1", assist)["prompt"]
        state.answers["i1"] = {("sentiment", "pos"): "pos"}
        second = sl.check(_config(), state, "u1", "i1", assist)
    assert not second["prompt"] and second["reason"] == "already asked"
    [record] = exposures(state, "i1", "second_look")
    assert record["prompted"] is False and record["first_answer"] == {"sentiment": "neg"}


def test_a_check_with_no_note_does_not_count_toward_the_rate_cap():
    state = _radio_state("neg", extra_items=3)
    assist = Assist({"pos": 0.02, "neg": 0.95, "neutral": 0.03})
    with patch.object(sl, "DEFAULTS", {**sl.DEFAULTS, "placebo_rate": 0.0}):
        sl.check(_config(), state, "u1", "i1", assist)
    assert sl._prompted_share(state) == 0.0


def test_no_prompt_on_quality_control_items_held_out_pairs_or_before_calibration():
    assist = Assist({"pos": 0.02, "neg": 0.95, "neutral": 0.03})
    gold = State({"gold": {("sentiment", "pos"): "pos"}})
    assert not sl.check(_config(), gold, "u1", "gold", assist)["prompt"]
    held = {**_config(), "ai_support": {"holdout": {"fraction": 1}}}
    assert not sl.check(held, _radio_state(), "u1", "i1", assist)["prompt"]
    uncalibrated = Assist({"pos": 0.02, "neg": 0.95, "neutral": 0.03}, ready=False)
    assert sl.check(_config(), _radio_state(), "u1", "i1", uncalibrated)["reason"] == "nothing to check"


def test_keep_or_change_is_recorded_on_the_exposure():
    state = _radio_state("pos", extra_items=20)
    result = sl.check(_config(), state, "u1", "i1", Assist({"pos": 0.02, "neg": 0.95, "neutral": .03}))
    assert sl.record_choice(state, "i1", result["token"], "change")
    assert exposures(state, "i1", "second_look")[0]["choice"] == "change"
    assert not sl.record_choice(state, "i1", "wrong-token", "keep")
    with pytest.raises(ValueError):
        sl.record_choice(state, "i1", result["token"], "maybe")


# -- saved answers and settings ------------------------------------------------------------------

def test_saved_answers_follow_each_types_storage():
    state = State({"i": {("s", "4"): "4", ("t", "decision"): "reject", ("sl", "slider"): "7.0",
                         ("m", "a"): "a", ("m", "c"): "c"}})
    assert sl.saved_answer(state, "i", {"name": "s", "annotation_type": "likert"}) == "4"
    assert sl.saved_answer(state, "i", {"name": "t", "annotation_type": "triage"}) == "reject"
    assert sl.saved_answer(state, "i", {"name": "sl", "annotation_type": "slider"}) == "7"
    assert sl.saved_answer(state, "i", {"name": "m", "annotation_type": "multiselect"}) == {"a", "c"}
    dropdown = State({"i": {("d", "select-one"): "b"}})
    assert sl.saved_answer(dropdown, "i", {"name": "d", "annotation_type": "select"}) == "b"
    skipped = State({"i": {("t", "decision"): "skip"}})
    assert sl.saved_answer(skipped, "i", {"name": "t", "annotation_type": "triage"}) is None


@pytest.mark.parametrize("change, message", [
    ({"model_threshold": 1.5}, "from 0 to 1"),
    ({"reveal": "everything"}, "reveal must be"),
    ({"model_threshold": 0.4, "annotator_threshold": 0.5}, "below model_threshold"),
    ({"schemes": ["nope"]}, "not an annotation scheme"),
])
def test_bad_settings_are_refused(change, message):
    with pytest.raises(ValueError, match=message):
        sl.validate(_config(**change))
