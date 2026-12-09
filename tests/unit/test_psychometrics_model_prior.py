"""A calibrated prior for adaptive redundancy (AI assistance wave 2, idea 7):
the prior moves where an item starts, a disagreement is never overruled, and
the random floor keeps the usual rule."""

from unittest.mock import patch

import pytest

from potato.psychometrics import model_prior as mp
from potato.psychometrics.irt import IRTModel


def _observations():
    # Six annotators, 30 items, mostly agreeing, so the fit is not degenerate.
    obs = []
    for i in range(30):
        truth = "pos" if i % 2 else "neg"
        for a in range(3):
            obs.append((f"i{i}", f"a{(i + a) % 6}", truth))
    obs.append(("solo", "a0", "pos"))
    obs.append(("split", "a0", "pos"))
    return obs


SETTINGS = {"source": "decision_assist", "floor_rate": 0.0, "min_annotators": 1}


def test_a_confident_prior_moves_a_single_label_item_past_the_threshold():
    flat = IRTModel().fit(_observations())
    primed = IRTModel().fit(_observations(), item_priors={"solo": {"pos": 0.97, "neg": 0.03}})
    assert primed.posterior("solo")["pos"] > flat.posterior("solo")["pos"]
    assert primed.posterior("solo")["pos"] >= 0.95


def test_one_agreeing_label_resolves_an_item_with_a_confident_prior():
    model = IRTModel().fit(_observations(), item_priors={"solo": {"pos": 0.99, "neg": 0.01}})
    assert mp.resolved(model, "solo", 0.95, 2, SETTINGS)
    # Without the prior setting, the usual two annotators are needed.
    assert not mp.resolved(model, "solo", 0.95, 2, None)


def test_a_label_that_disagrees_with_the_prior_is_never_overruled():
    model = IRTModel().fit(_observations(), item_priors={"split": {"neg": 0.999, "pos": 0.001}})
    # The posterior may now favour the model, but the item is not resolved.
    assert model.item_labels("split") == ["pos"]
    assert not mp.resolved(model, "split", 0.5, 2, SETTINGS)


def test_items_in_the_floor_get_no_prior():
    calls = []

    class Assist:
        def ready(self, schema):
            return True

        def scheme(self, name):
            return {"name": name, "annotation_type": "radio"}

        def cached(self, iid, schema):
            calls.append(iid)
            from potato.ai.decision_endpoint import DecisionAnswer
            return {schema: DecisionAnswer(schema, "pos", 0.9, {"pos": 0.9, "neg": 0.1})}

    with patch("potato.ai.decision_assist.get_decision_assist", lambda c: Assist()):
        out = mp.priors({}, {**SETTINGS, "floor_rate": 0.5}, "s", [f"i{n}" for n in range(200)])
    assert 60 < len(out) < 140 and len(out) == len(calls)
    assert all(not mp.in_floor({"floor_rate": 0.5}, i) for i in out)


def test_no_prior_when_the_calibration_gate_is_closed():
    class Assist:
        def ready(self, schema):
            return False

    with patch("potato.ai.decision_assist.get_decision_assist", lambda c: Assist()):
        assert mp.priors({}, SETTINGS, "s", ["i1"]) == {}


def test_unseen_items_use_their_prior_for_information_gain():
    model = IRTModel().fit(_observations())
    sure = model.expected_information_gain("new", "a0", prior={"pos": 0.99, "neg": 0.01})
    unsure = model.expected_information_gain("new", "a0", prior={"pos": 0.5, "neg": 0.5})
    assert sure < unsure


@pytest.mark.parametrize("raw, floor, minimum", [({"floor_rate": 2}, 1.0, 1),
                                                 ({"min_annotators": 0}, 0.1, 1)])
def test_parse_clamps(raw, floor, minimum):
    parsed = mp.parse(raw)
    assert parsed["floor_rate"] == floor and parsed["min_annotators"] == minimum
