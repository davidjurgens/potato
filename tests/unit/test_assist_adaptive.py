"""Per-annotator adaptive help (AI assistance wave 4, idea 18)."""

import os
import shutil
from unittest.mock import patch

import pytest

from potato import assist_adaptive as aa
from potato import assist_holdout as ah
from tests.helpers.test_utils import create_test_directory

SCHEME = {"name": "s", "annotation_type": "radio", "labels": ["a", "b"]}


def config_for(task_dir, **adaptive):
    return {"task_dir": task_dir, "annotation_schemes": [SCHEME],
            "assist_experiment": {"salt": "x", "arms": [
                {"name": "none", "weight": 1},
                {"name": "look", "weight": 1, "surfaces": ["second_look"]},
                {"name": "plain", "weight": 1, "surfaces": []}],
                "adaptive": {"enabled": True, "surfaces": ["second_look"], "explore": 0.5,
                             "min_answers": 5, "margin": 0.05, "refit_seconds": 0, **adaptive}}}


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

    def get_annotated_instance_ids(self):
        return list(self.answers)

    def get_label_annotations(self, iid):
        return {Label(self.answers[iid]): self.answers[iid]}


@pytest.fixture
def config():
    task_dir = create_test_directory("assist_adaptive_unit")
    shutil.rmtree(os.path.join(task_dir, ".potato"), ignore_errors=True)
    aa.reset()
    # The synthetic studies below are built on particular draws: the empty
    # secret reproduces them exactly (a study's real secret is random). Every
    # pair counts as answered, since these tests are about the policy itself;
    # what happens before an answer is in test_ai_assist_hardening.py.
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.study_secret", lambda config: ""), \
            patch.object(aa, "_has_answered", lambda user_id, instance_id: True):
        yield config_for(task_dir)
    aa.reset()


def study(config, helped_by_look):
    """Every item's truth is "a"; three reference annotators answer it in the
    none arm. u1 is right with the second look and wrong without it (or the
    reverse)."""
    items = [f"i{n}" for n in range(200)]
    states = {f"ref{k}": State({}) for k in range(3)}
    u1 = {}
    for iid in items:
        for k in range(3):
            states[f"ref{k}"].answers[iid] = "a"
        with_look = ah.surface_on_by_arm(config, "u1", iid, "second_look")
        u1[iid] = "a" if with_look == helped_by_look else "b"
    states["u1"] = State(u1)
    return states


@pytest.fixture
def refs_in_none(config):
    # The reference annotators are always in the none arm.
    real = ah.assigned_arm
    with patch("potato.assist_holdout.assigned_arm",
               lambda c, u, i: "none" if str(u).startswith("ref") else real(c, u, i)):
        yield


def test_it_learns_from_exploration_pairs_only(config, refs_in_none):
    states = study(config, helped_by_look=True)
    learned = aa.learn(config, states)["u1"]["second_look"]
    explored = [i for i in states["u1"].answers if aa.exploring(config, "u1", i)
                and ah.assigned_arm(config, "u1", i) != "none"]
    assert learned["on"][1] + learned["off"][1] == len(explored)
    assert learned["on"][0] == learned["on"][1] and learned["off"][0] == 0


@pytest.mark.parametrize("helped, expected", [(True, True), (False, False)])
def test_the_policy_gives_or_withholds_outside_the_exploration_share(config, refs_in_none,
                                                                       helped, expected):
    states = study(config, helped_by_look=helped)
    with patch("potato.user_state_management.get_user_state_manager") as usm:
        usm.return_value.get_user_ids.return_value = list(states)
        usm.return_value.get_user_state.side_effect = lambda u: states[u]
        pairs = [f"new{n}" for n in range(40)]
        decided = [(p, ah.surface_on(config, "u1", p, "second_look")) for p in pairs
                   if not aa.exploring(config, "u1", p)
                   and ah.assigned_arm(config, "u1", p) != "none"]
        explored = [(p, ah.surface_on(config, "u1", p, "second_look")) for p in pairs
                    if aa.exploring(config, "u1", p)
                    and ah.assigned_arm(config, "u1", p) != "none"]
    assert decided and all(on is expected for _p, on in decided)
    assert all(on == ah.surface_on_by_arm(config, "u1", p, "second_look") for p, on in explored)


def test_a_decision_is_kept_once_made_and_the_hold_out_is_never_overridden(config, refs_in_none):
    states = study(config, helped_by_look=True)
    with patch("potato.user_state_management.get_user_state_manager") as usm:
        usm.return_value.get_user_ids.return_value = list(states)
        usm.return_value.get_user_state.side_effect = lambda u: states[u]
        pair = next(f"n{k}" for k in range(500) if not aa.exploring(config, "u1", f"n{k}")
                    and ah.assigned_arm(config, "u1", f"n{k}") == "plain")
        assert ah.surface_on(config, "u1", pair, "second_look") is True
    # The learned evidence reverses; the pair keeps what it was given.
    states2 = study(config, helped_by_look=False)
    with patch("potato.user_state_management.get_user_state_manager") as usm:
        usm.return_value.get_user_ids.return_value = list(states2)
        usm.return_value.get_user_state.side_effect = lambda u: states2[u]
        assert ah.surface_on(config, "u1", pair, "second_look") is True
    held = next(f"h{k}" for k in range(500) if ah.assigned_arm(config, "u1", f"h{k}") == "none")
    assert ah.surface_on(config, "u1", held, "second_look") is False


def test_too_few_answers_keeps_the_arm():
    assert aa.policy({"on": [4, 4], "off": [0, 4]}, 5, 0.05) is None
    assert aa.policy({"on": [5, 5], "off": [0, 5]}, 5, 0.05) is True
    assert aa.policy({"on": [3, 6], "off": [3, 6]}, 5, 0.05) is None


@pytest.mark.parametrize("block, match", [
    ({"enabled": True, "explore": 0}, "explore must be above 0"),
    ({"surfaces": ["telepathy"]}, "surfaces"),
])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        aa.validate({"assist_experiment": {"adaptive": block}})


def test_with_adaptive_on_the_arms_report_uses_exploration_pairs_only(config, refs_in_none):
    """potato-skill: dropping only the pairs the policy decided keeps mostly
    annotators with no clear effect, a selection on the outcome. Exploration
    pairs are still randomized for everyone."""
    from potato.assist_arms import arms_report
    states = study(config, helped_by_look=True)
    report = arms_report(config, states, None)
    rows = [(u, i) for u, st in states.items() for i in st.answers]
    outside = sum(1 for u, i in rows if not aa.exploring(config, u, i))
    assert report["schemas"]["s"]["non_exploration_pairs_left_out"] == outside > 0
    assert "exploration pairs only" in report["note"]
    counted = sum(a["answers"] for a in report["schemas"]["s"]["arms"].values())
    assert counted == len(rows) - outside


def split_study(config):
    """Items alternate between classes a and b. The second look helps u1 on
    a-items and hurts them on b-items, so overall it neither helps nor hurts."""
    states = {f"ref{k}": State({}) for k in range(3)}
    u1 = {}
    truth = {}
    for n in range(400):
        iid = f"i{n}"
        truth[iid] = "a" if n % 2 else "b"
        for k in range(3):
            states[f"ref{k}"].answers[iid] = truth[iid]
        with_look = ah.surface_on_by_arm(config, "u1", iid, "second_look")
        right = with_look if truth[iid] == "a" else not with_look
        u1[iid] = truth[iid] if right else ("b" if truth[iid] == "a" else "a")
    states["u1"] = State(u1)
    return states, truth


def test_per_class_gives_on_one_class_and_withholds_on_the_other(config, refs_in_none):
    config["assist_experiment"]["adaptive"]["per_class"] = {"enabled": True, "scheme": "s",
                                                            "min_answers": 5}
    states, truth = split_study(config)
    learned = aa.learn(config, states)["u1"]["second_look"]
    assert aa.policy(learned, 5, 0.05) is None                        # overall: no clear effect
    assert aa.policy(learned["classes"]["a"], 5, 0.05) is True
    assert aa.policy(learned["classes"]["b"], 5, 0.05) is False
    new = {f"n{k}": ("a" if k % 2 else "b") for k in range(60)}
    with patch("potato.user_state_management.get_user_state_manager") as usm, \
            patch.object(aa, "predicted_class", lambda c, iid: new.get(iid)):
        usm.return_value.get_user_ids.return_value = list(states)
        usm.return_value.get_user_state.side_effect = lambda u: states[u]
        decided = {p: ah.surface_on(config, "u1", p, "second_look") for p in new
                   if not aa.exploring(config, "u1", p) and ah.assigned_arm(config, "u1", p) != "none"}
    assert decided
    assert all(on is (new[p] == "a") for p, on in decided.items())
    rows = aa.report(config, states)["rows"]
    assert rows[0]["classes"]["a"]["policy"] == "give" and rows[0]["classes"]["b"]["policy"] == "withhold"


def test_without_a_predicted_class_the_overall_policy_decides(config, refs_in_none):
    config["assist_experiment"]["adaptive"]["per_class"] = {"enabled": True, "scheme": "s",
                                                            "min_answers": 5}
    states = study(config, helped_by_look=True)
    with patch("potato.user_state_management.get_user_state_manager") as usm, \
            patch.object(aa, "predicted_class", lambda c, iid: None):
        usm.return_value.get_user_ids.return_value = list(states)
        usm.return_value.get_user_state.side_effect = lambda u: states[u]
        pair = next(f"m{k}" for k in range(500) if not aa.exploring(config, "u1", f"m{k}")
                    and ah.assigned_arm(config, "u1", f"m{k}") == "plain")
        assert ah.surface_on(config, "u1", pair, "second_look") is True


def test_per_class_needs_a_decision_model():
    cfg = {"annotation_schemes": [SCHEME],
           "assist_experiment": {"adaptive": {"per_class": {"enabled": True, "scheme": "s"}}}}
    with pytest.raises(ValueError, match="needs decision_assist"):
        aa.validate(cfg)


def test_the_predicted_class_is_looked_up_only_when_a_class_could_use_it(config, refs_in_none):
    """potato-skill: predicted_class ran (and waited up to 1 s) inside the
    module lock on every undecided pair, data or not."""
    config["assist_experiment"]["adaptive"]["per_class"] = {"enabled": True, "scheme": "s",
                                                            "min_answers": 5}
    states = study(config, helped_by_look=True)          # one class only: "a"
    for st in states.values():
        st.answers = {k: v for k, v in list(st.answers.items())[:3]}   # too few for any class
    asked = []
    with patch("potato.user_state_management.get_user_state_manager") as usm, \
            patch.object(aa, "predicted_class", lambda c, iid: asked.append(iid)):
        usm.return_value.get_user_ids.return_value = list(states)
        usm.return_value.get_user_state.side_effect = lambda u: states[u]
        for k in range(20):
            ah.surface_on(config, "u1", f"q{k}", "second_look")
    assert asked == []


def test_predicted_class_never_waits_on_the_model(config):
    config["assist_experiment"]["adaptive"]["per_class"] = {"enabled": True, "scheme": "s"}
    calls = []

    class Assist:
        def cached(self, iid, scheme):
            calls.append(("cached", iid))
            return None

        def prefetch(self, iid, schemes):
            calls.append(("prefetch", iid))

        def wait(self, *a, **k):
            raise AssertionError("predicted_class must not wait")

    with patch("potato.ai.decision_assist.get_decision_assist", lambda c: Assist()):
        assert aa.predicted_class(config, "i1") is None
    assert calls == [("cached", "i1"), ("prefetch", "i1")]


def test_per_class_is_not_used_for_a_surface_shown_before_the_answer(config, refs_in_none):
    """Help appearing or not before the answer would reveal the predicted class."""
    config["assist_experiment"]["adaptive"]["surfaces"] = ["keywords"]
    config["assist_experiment"]["arms"][1]["surfaces"] = ["keywords"]
    config["assist_experiment"]["adaptive"]["per_class"] = {"enabled": True, "scheme": "s",
                                                            "min_answers": 5}
    states, _truth = split_study(config)
    asked = []
    with patch("potato.user_state_management.get_user_state_manager") as usm, \
            patch.object(aa, "predicted_class", lambda c, iid: asked.append(iid) or "a"):
        usm.return_value.get_user_ids.return_value = list(states)
        usm.return_value.get_user_state.side_effect = lambda u: states[u]
        for k in range(20):
            ah.surface_on(config, "u1", f"r{k}", "keywords")
    assert asked == []


def test_a_pair_decided_before_its_prediction_arrives_is_not_kept(config, refs_in_none):
    """potato-skill: with the prediction not cached yet, the overall choice was
    stored for good and the class estimate never applied to the pair."""
    config["assist_experiment"]["adaptive"]["per_class"] = {"enabled": True, "scheme": "s",
                                                            "min_answers": 5}
    states, _truth = split_study(config)
    # Overall the look must say something for the first call to answer at all:
    # tilt u1 towards helped-overall by making every b-item answer right too.
    for iid in list(states["u1"].answers):
        if states["ref0"].answers[iid] == "b":
            states["u1"].answers[iid] = "b"
    predictions = {}
    with patch("potato.user_state_management.get_user_state_manager") as usm, \
            patch.object(aa, "predicted_class", lambda c, iid: predictions.get(iid)):
        usm.return_value.get_user_ids.return_value = list(states)
        usm.return_value.get_user_state.side_effect = lambda u: states[u]
        pair = next(f"z{k}" for k in range(500) if not aa.exploring(config, "u1", f"z{k}")
                    and ah.assigned_arm(config, "u1", f"z{k}") != "none")
        first = ah.surface_on(config, "u1", pair, "second_look")       # no prediction yet
        assert not aa.adapted_key_stored(config, "u1", pair, "second_look")
        predictions[pair] = "b"
        ah.surface_on(config, "u1", pair, "second_look")
        assert aa.adapted_key_stored(config, "u1", pair, "second_look")
    assert first in (True, False)
