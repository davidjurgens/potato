"""The Assistance arms comparison (potato/assist_arms.py)."""

from unittest.mock import patch

from potato.ai.decision_endpoint import DecisionAnswer
from potato.ai.exposure import log_exposure
from potato.assist_arms import arms_report

SCHEME = {"name": "s", "annotation_type": "radio", "labels": ["a", "b"]}


class Label:
    def __init__(self, name):
        self.name = name

    def get_schema(self):
        return "s"

    def get_name(self):
        return self.name


class State:
    def __init__(self, answers):
        self.answers = answers
        self.instance_id_to_behavioral_data = {}

    def get_label_annotations(self, iid):
        return {Label(self.answers[iid]): self.answers[iid]}

    def get_annotated_instance_ids(self):
        return list(self.answers)


class Assist:
    def __init__(self, model):
        self.model = model

    def questions(self, name):
        return ["q"]

    def predict_many(self, iids, name):
        return {i: {"s": DecisionAnswer("s", self.model[i], 0.9, {})} for i in iids}


def _config():
    return {"annotation_schemes": [SCHEME],
            "assist_experiment": {"salt": "x", "arms": [{"name": "none"}, {"name": "shown"}]}}


def test_matching_the_model_is_split_by_whether_it_was_right():
    # Items 0-9: the model agrees with the unassisted majority; 10-19: it does not.
    model = {f"i{n}": "a" for n in range(20)}
    truth = {f"i{n}": ("a" if n < 10 else "b") for n in range(20)}
    states = {"u_none": State(dict(truth)),
              "u_shown": State({i: "a" for i in truth})}       # copies the model everywhere
    arm = {"u_none": "none", "u_shown": "shown"}
    with patch("potato.assist_arms.assigned_arm", lambda c, u, i: arm[u]), \
            patch("potato.assist_arms.is_quality_control_item", lambda i: False):
        report = arms_report(_config(), states, Assist(model))
    shown = report["schemas"]["s"]["arms"]["shown"]
    assert shown["match_model_when_right"] == 1.0 and shown["match_model_when_wrong"] == 1.0
    assert shown["match_reference"] == 0.5
    none = report["schemas"]["s"]["arms"]["none"]
    assert none["match_model_when_wrong"] == 0.0
    assert shown["match_model_difference"] == 0.5 and shown["difference_ci95"] is not None


def test_flip_precision_counts_changes_that_reached_the_reference():
    truth = {f"i{n}": "b" for n in range(12)}
    states = {"u_none": State(dict(truth)), "u_look": State(dict(truth))}
    looker = states["u_look"]
    for n in range(4):                                 # four changes; three end on the reference
        record = log_exposure(looker, f"i{n}", "s", "second_look", "after_answer",
                              first_answer={"s": "a"})
        record["choice"] = "change"
    looker.answers["i3"] = "a"
    arm = {"u_none": "none", "u_look": "look"}
    config = {"annotation_schemes": [SCHEME],
              "assist_experiment": {"salt": "x", "arms": [{"name": "none"}, {"name": "look"}]}}
    with patch("potato.assist_arms.assigned_arm", lambda c, u, i: arm[u]), \
            patch("potato.assist_arms.is_quality_control_item", lambda i: False):
        report = arms_report(config, states, None)
    look = report["schemas"]["s"]["arms"]["look"]["second_look"]
    assert look["changes"] == 4 and look["flip_precision"] == 0.75


def test_without_an_experiment_there_is_a_note():
    assert "assist_experiment" in arms_report({"annotation_schemes": [SCHEME]}, {}, None)["note"]
