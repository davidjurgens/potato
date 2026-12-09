"""First-error locator for agent traces (AI assistance wave 2, idea 6): the
first-error distribution, the region, bisection, the verdict gate, fitting
from marked first errors, and the record."""

import json
from unittest.mock import patch

import pytest

from potato.ai import trace_locator as tl
from potato.ai.decision_endpoint import DecisionAnswer
from potato.ai.exposure import exposures
from tests.helpers.test_utils import create_test_directory

PRM = {"name": "steps", "annotation_type": "process_reward", "steps_key": "steps"}
OUTCOME = {"name": "outcome", "annotation_type": "radio", "labels": ["success", "failure"]}
STEPS = [{"action": f"step {i}"} for i in range(8)]
ITEM = {"task": "Book a flight", "steps": STEPS}


class Label:
    def __init__(self, schema, name):
        self.schema, self.name = schema, name

    def get_schema(self):
        return self.schema

    def get_name(self):
        return self.name


class State:
    def __init__(self, labels=None):
        self.labels = labels or {}
        self.instance_id_to_behavioral_data = {}

    def get_label_annotations(self, iid):
        return self.labels.get(iid, {})

    def get_annotated_instance_ids(self):
        return list(self.labels)


def verdict(answer="failure", first_error=None):
    labels = {Label("outcome", answer): answer}
    if first_error is not None:
        blob = {"steps": [{"index": i, "reward": 1 if i < first_error else -1}
                          for i in range(len(STEPS))], "mode": "first_error"}
        labels[Label("steps", "process_reward_data")] = json.dumps(blob)
    return labels


class Endpoint:
    """Thinks steps 4 and 5 look wrong."""

    def __init__(self):
        self.batches = []

    def decide_batch(self, states, questions):
        self.batches.append(states)
        out = []
        for s in states:
            last = s.rsplit("Step ", 1)[-1]
            p = 0.6 if ("step 4" in last or "step 5" in last) else 0.05
            out.append([DecisionAnswer(questions[0].id, p > .5, max(p, 1 - p),
                                       {"yes": p, "no": 1 - p})])
        return out


class Assist:
    model_version = "laya:test"

    def __init__(self):
        self._endpoint = Endpoint()

    def endpoint(self):
        return self._endpoint


@pytest.fixture
def config():
    task_dir = create_test_directory("trace_locator_unit")
    cfg = {"task_dir": task_dir, "annotation_schemes": [PRM, OUTCOME],
           "decision_assist": {"enabled": True, "min_calibration_labels": 2,
                               "trace_locator": {"enabled": True, "schemes": ["steps"],
                                                 "verdict": {"scheme": "outcome",
                                                             "failed": ["failure"]},
                                                 "region_mass": 0.8}}}
    import os
    if os.path.exists(tl.calibration_path(cfg)):
        os.remove(tl.calibration_path(cfg))
    tl._cache.clear()
    with patch.object(tl, "_item_data", lambda iid: ITEM), \
            patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.assist_withheld", lambda c, u, i: False):
        yield cfg


def test_the_first_error_distribution_multiplies_out_earlier_steps():
    assert tl.first_error_distribution([0.5, 0.5, 1.0]) == [0.5, 0.25, 0.25]


def test_the_region_is_the_shortest_run_holding_the_mass():
    assert tl.region([0.01, 0.02, 0.5, 0.4, 0.02, 0.05], 0.8) == (2, 3)
    assert tl.region([0.0, 0.9, 0.0], 0.8) == (1, 1)
    assert tl.region([0.0, 0.0], 0.8) is None


def test_bisection_narrows_to_one_step():
    dist = [0.05, 0.05, 0.1, 0.4, 0.3, 0.1]
    first = tl.next_question(dist, [])
    assert first == {"done": False, "range": [0, 5], "ask": 3}
    after_yes = tl.next_question(dist, [{"step": 3, "wrong": True}])
    assert after_yes["range"] == [0, 3] and after_yes["ask"] == 2
    done = tl.next_question(dist, [{"step": 3, "wrong": True}, {"step": 2, "wrong": False}])
    assert done == {"done": True, "range": [3, 3]}


def test_each_step_is_asked_with_its_task_and_earlier_steps(config):
    assist = Assist()
    probs = tl.raw_step_probabilities(assist, PRM, "i1")
    [states] = assist._endpoint.batches
    assert len(states) == 8 and states[3].startswith("Task: Book a flight")
    assert "Step 3\naction: step 2" in states[3] and states[3].endswith("action: step 3")
    assert probs[4] == 0.6 and probs[0] == 0.05


def test_nothing_is_shown_before_a_fit_or_before_a_failed_verdict(config):
    assist = Assist()
    assert tl.locate(config, State({"i1": verdict()}), "u1", "i1", "steps", assist)["region"] is None
    tl.fit(config, {f"u{n}": State({f"i{n}": verdict(first_error=4)}) for n in range(3)}, assist)
    for answer in ("success", None):
        state = State({"i1": verdict(answer) if answer else {}})
        assert tl.locate(config, state, "u1", "i1", "steps", assist)["region"] is None
        assert exposures(state, "i1") == []


def test_after_a_failed_verdict_the_region_and_bisection_are_shown_and_recorded(config):
    assist = Assist()
    status = tl.fit(config, {f"u{n}": State({f"i{n}": verdict(first_error=4)}) for n in range(3)},
                    assist)
    assert status["ready"] and status["n"] == 3
    state = State({"i1": verdict()})
    result = tl.locate(config, state, "u1", "i1", "steps", assist)
    a, b = result["region"]
    assert a <= 4 <= b and b - a < 7
    assert result["bisect"]["done"] is False
    [record] = exposures(state, "i1", "trace_locator")
    assert record["region"] == result["region"] and record["steps"] == 8
    tl.locate(config, state, "u1", "i1", "steps", assist, [{"step": 4, "wrong": True}])
    assert exposures(state, "i1", "trace_locator")[0]["bisect"] == [{"step": 4, "wrong": True}]


def test_the_fit_needs_marked_first_errors(config):
    with pytest.raises(ValueError, match="no traces"):
        tl.fit(config, {"u1": State({"i1": verdict()})}, Assist())


@pytest.mark.parametrize("block, match", [
    ({"enabled": True, "schemes": ["outcome"], "verdict": {"scheme": "outcome", "failed": ["failure"]}},
     "process_reward"),
    ({"enabled": True, "schemes": ["steps"]}, "verdict"),
    ({"enabled": True, "schemes": ["steps"], "verdict": {"scheme": "steps", "failed": ["x"]}},
     "radio or select"),
    ({"region_mass": 1.0}, "region_mass"),
])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        tl.validate({"annotation_schemes": [PRM, OUTCOME], "decision_assist": {"trace_locator": block}})
