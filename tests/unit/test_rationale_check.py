"""Rationale and misclick check (AI assistance wave 2, idea 8): the
contradiction rule, the gates, the locality requirement, what is recorded,
and the reference monitor's use of the record."""

from unittest.mock import ANY, patch

import pytest

from potato.ai import rationale_check as rc
from potato.ai.decision_endpoint import DecisionAnswer, DecisionQuestion
from potato.ai.exposure import exposures

RADIO = {"name": "sentiment", "annotation_type": "radio", "labels": ["pos", "neg", "neutral"]}
WHY = {"name": "why", "annotation_type": "text"}
EXPLANATION = "The battery died after a day and support never replied."


class State:
    """``saved`` is the annotator's saved answer to the label scheme per item."""

    def __init__(self, saved="pos", why=ANY):
        self.saved = saved
        #: The explanation saved in the text scheme; ANY stands for "the
        #: one being checked", so the older tests need not save it.
        self.why = why
        self.instance_id_to_behavioral_data = {}


class Endpoint:
    def __init__(self, probs):
        self.probs, self.calls = probs, []

    def decide(self, state, questions):
        self.calls.append(state)
        top = max(self.probs, key=self.probs.get)
        return [DecisionAnswer(questions[0].id, top, self.probs[top], dict(self.probs))]


class Assist:
    model_version = "laya:convaiinnovations/laya"
    calibration_hash = "cal1"

    def __init__(self, probs, ready=True):
        self._endpoint, self._ready = Endpoint(probs), ready

    def ready(self, name):
        return self._ready

    def scheme(self, name):
        return RADIO if name == "sentiment" else None

    def questions(self, name):
        return [DecisionQuestion("sentiment", "choice", "", ["pos", "neg", "neutral"])]

    def endpoint(self):
        return self._endpoint


def _config(**extra):
    block = {"enabled": True, "pairs": [{"text": "why", "label": "sentiment"}], **extra}
    return {"annotation_schemes": [RADIO, WHY],
            "decision_assist": {"enabled": True,
                                "source": {"endpoint_type": "laya", "model": "convaiinnovations/laya"},
                                "rationale_check": block}}


@pytest.fixture(autouse=True)
def plain_items():
    rc._last_call.clear()
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: iid == "gold"), \
            patch("potato.assist_holdout.assist_withheld", lambda c, u, i: i == "gold"), \
            patch("potato.ai.second_look.saved_answer", lambda state, iid, scheme: state.saved), \
            patch("potato.ai.rationale_check.saved_text", lambda state, iid, scheme: state.why), \
            patch("potato.ai.rationale_check._item_text", lambda iid: ITEM_TEXT):
        yield


ITEM_TEXT = ("I bought this phone in March. The battery lasted two days at first, then "
             "less, and the screen cracked in its case.")


NEGATIVE = {"pos": 0.03, "neg": 0.92, "neutral": 0.05}


def test_an_explanation_that_contradicts_the_label_gets_a_note_naming_the_closer_label():
    state = State()
    result = rc.check(_config(), state, "u1", "i1", "why", "pos", EXPLANATION, Assist(NEGATIVE))
    assert result["note"] and result["message"] == "Your explanation reads closer to neg."
    [record] = exposures(state, "i1", "rationale_check")
    assert record["label"] == "pos" and record["closer_to"] == "neg" and record["noted"]
    assert record["closer_p"] == 0.92 and record["label_p"] == 0.03
    assert record["rationale_chars"] == len(EXPLANATION) and record["scheme"] == "sentiment"
    assert EXPLANATION not in str(record)


def test_no_note_when_the_explanation_agrees_with_the_label_but_the_check_is_recorded():
    state = State(saved="neg")
    assert not rc.check(_config(), state, "u1", "i1", "why", "neg", EXPLANATION, Assist(NEGATIVE))["note"]
    [record] = exposures(state, "i1", "rationale_check")
    assert record["label"] == "neg" and record["noted"] is False


def test_a_label_that_is_not_the_saved_answer_is_never_checked():
    """potato-skill: pasting the item text into the box with an unsaved label
    asked the model about the item before the annotator answered."""
    for saved in (None, "neutral"):
        state, assist = State(saved=saved), Assist(NEGATIVE)
        result = rc.check(_config(), state, "u1", "i1", "why", "pos", EXPLANATION, assist)
        assert not result["note"] and result["reason"] == "label not saved"
        assert assist._endpoint.calls == [] and exposures(state, "i1") == []


def test_no_note_when_the_model_is_unsure():
    probs = {"pos": 0.15, "neg": 0.7, "neutral": 0.15}
    assert not rc.check(_config(), State(), "u1", "i1", "why", "pos", EXPLANATION, Assist(probs))["note"]


@pytest.mark.parametrize("case", ["gate", "short", "no label", "gold", "unknown pair"])
def test_gates(case):
    assist = Assist(NEGATIVE, ready=case != "gate")
    text = "too short" if case == "short" else EXPLANATION
    label = "" if case == "no label" else "pos"
    iid = "gold" if case == "gold" else "i1"
    scheme = "other" if case == "unknown pair" else "why"
    result = rc.check(_config(), State(), "u1", iid, scheme, label, text, assist)
    assert not result["note"]
    assert assist._endpoint.calls == []


def test_an_arm_without_the_surface_gets_no_check():
    config = _config()
    config["assist_experiment"] = {"arms": [{"name": "a", "weight": 1, "surfaces": ["second_look"]},
                                            {"name": "b", "weight": 1, "surfaces": ["second_look"]}]}
    assist = Assist(NEGATIVE)
    assert not rc.check(config, State(), "u1", "i1", "why", "pos", EXPLANATION, assist)["note"]
    assert assist._endpoint.calls == []


def test_the_same_note_is_recorded_once():
    state = State()
    assist = Assist(NEGATIVE)
    rc.check(_config(), state, "u1", "i1", "why", "pos", EXPLANATION, assist)
    rc._last_call.clear()
    again = rc.check(_config(), state, "u1", "i1", "why", "pos", EXPLANATION + " Awful.", assist)
    # One record; it is saved again only to count the check (the cap reads it).
    assert again["note"] and again["record"]
    [record] = exposures(state, "i1", "rationale_check")
    assert record["checks"] == 2


def test_calls_closer_together_than_the_interval_are_dropped():
    assist = Assist(NEGATIVE)
    assert rc.check(_config(), State(), "u1", "i1", "why", "pos", EXPLANATION, assist)["note"]
    assert rc.check(_config(), State(), "u1", "i1", "why", "pos", EXPLANATION, assist)["reason"] == "throttled"


# -- validation -----------------------------------------------------------------------

def test_a_remote_decision_model_is_refused():
    config = _config()
    config["decision_assist"]["source"] = {"endpoint_type": "systemone",
                                           "base_url": "https://api.typesafe.ai", "model": "jev-latest"}
    with pytest.raises(ValueError, match="must run on this server"):
        rc.validate(config)


def test_a_local_decision_model_passes():
    rc.validate(_config())


@pytest.mark.parametrize("pairs, match", [
    ([], "at least one"),
    ([{"text": "sentiment", "label": "sentiment"}], "must be a text scheme"),
    ([{"text": "why", "label": "why"}], "radio, select, likert"),
    ([{"text": "why"}], "must be"),
])
def test_bad_pairs(pairs, match):
    with pytest.raises(ValueError, match=match):
        rc.validate(_config(pairs=pairs))


def test_thresholds_must_be_ordered():
    with pytest.raises(ValueError, match="below"):
        rc.validate(_config(model_threshold=0.1, label_threshold=0.5))


# -- the reference monitor ----------------------------------------------------------------

def test_the_reference_monitor_counts_the_saved_label_at_the_first_check():
    from potato.reference_monitor import counted_answer
    state = State(saved="pos")
    rc.check(_config(), state, "u1", "i1", "why", "pos", EXPLANATION, Assist(NEGATIVE))
    state.saved = "neg"          # the annotator changed it after the note
    rc._last_call.clear()
    rc.check(_config(), state, "u1", "i1", "why", "neg", EXPLANATION, Assist(NEGATIVE))
    assert counted_answer(_config(), "u1", "i1", state, RADIO) == "pos"


# -- the explanation must be the annotator's own, saved one -------------------------------

def test_only_the_saved_explanation_is_checked():
    """security probe P3: any text posted as the "explanation" was sent to the
    model, so posting the item's text asked it for the item's label."""
    assist = Assist(NEGATIVE)
    state = State(why="Something else the annotator saved earlier, long enough.")
    result = rc.check(_config(), state, "u1", "i1", "why", "pos", EXPLANATION, assist)
    assert result == {"note": False, "reason": "explanation not saved"}
    assert assist.endpoint().calls == []


def test_an_explanation_that_copies_the_item_is_not_sent_to_the_model():
    assist = Assist(NEGATIVE)
    state = State(why=ITEM_TEXT)
    result = rc.check(_config(), state, "u1", "i1", "why", "pos", ITEM_TEXT, assist)
    assert result["reason"] == "explanation copies the item"
    assert assist.endpoint().calls == []


def test_quoting_a_phrase_of_the_item_is_still_an_explanation():
    text = "Positive overall even though the screen cracked in its case once."
    assert not rc.copies_item(text, ITEM_TEXT)
    assert rc.copies_item("The battery lasted two days at first, then less, and the screen "
                          "cracked", ITEM_TEXT)


def test_checks_per_item_and_saved_label_are_capped(monkeypatch):
    monkeypatch.setattr(rc, "MIN_INTERVAL", 0.0)
    assist = Assist(NEGATIVE)
    state = State()
    for n in range(rc.MAX_CHECKS + 5):
        rc.check(_config(), state, "u1", "i1", "why", "pos", f"{EXPLANATION} ({n})", assist)
    assert len(assist.endpoint().calls) == rc.MAX_CHECKS
    [record] = exposures(state, "i1", "rationale_check")
    assert record["checks"] == rc.MAX_CHECKS
