"""Counterfactual replay: a baseline's sessions again, with one change."""

import time

import pytest

from potato.eval_datasets.models import Example
from potato.experiments.models import Experiment, ExperimentResult


def careful(inputs):
    """Looks the order up and says when it ships."""
    from potato.experiments.agents import current_run
    found = current_run().tools.call("lookup", {"order": 7})
    last = inputs["messages"][-1]["content"] if inputs.get("messages") else inputs["message"]
    if "cancel" in last:
        return {"output": "Cancelled."}
    return {"output": f"It ships {found}."}


def hasty(inputs):
    """The changed agent: answers without looking anything up."""
    return {"output": "It ships soon, probably."}


def curious(inputs):
    """Calls a tool the baseline never called."""
    from potato.experiments.agents import current_run
    tools = current_run().tools
    tools.call("lookup", {"order": 7})
    try:
        tools.call("refund", {"order": 7})
    except Exception as e:  # the replay has no recorded answer
        return {"output": f"It ships Tuesday. ({type(e).__name__})"}
    return {"output": "It ships Tuesday."}


AGENTS = {"bot": {"type": "python", "function": f"{__name__}:careful",
                  "variants": {"hasty": {"function": f"{__name__}:hasty"},
                               "curious": {"function": f"{__name__}:curious"}}}}


@pytest.fixture
def manager(tmp_path):
    from potato.eval_datasets.manager import DatasetsManager
    mgr = DatasetsManager({"output_annotation_dir": str(tmp_path),
                           "datasets": {"enabled": True, "agents": AGENTS}})
    mgr.store.create_dataset("orders")
    mgr.store.add_examples("orders", [Example(id=f"q{i}", inputs={"message": f"When does order {i} ship?"})
                                      for i in range(25)])
    return mgr


def baseline(mgr, conversational=False, n=25):
    """A recorded agent run: each example's conversation, its tool answers,
    and the evaluator it was scored with."""
    results = []
    for i in range(n):
        messages = [{"role": "user", "content": f"When does order {i} ship?"},
                    {"role": "assistant", "content": "It ships Tuesday."}]
        if conversational:
            messages += [{"role": "user", "content": "Actually, cancel it."},
                         {"role": "assistant", "content": "Cancelled."}]
        outputs = {"output": messages[-1]["content"], "messages": messages,
                   "tool_calls": [{"tool": "lookup", "arguments": {"order": 7},
                                   "result": "Tuesday", "call": 0}]}
        if conversational:
            outputs["simulated_user"] = {"persona": "cooperative", "ended_by": "user_done", "user_turns": 2}
        results.append(ExperimentResult(example_id=f"q{i}", outputs=outputs, scores={"contains": 1.0}))
    exp = Experiment(id="exp-0001", dataset_name="orders",
                     dataset_version=mgr.store.resolve_version("orders", "latest"),
                     agent={"name": "bot", "version": ""}, results=results,
                     evaluators=[{"key": "contains", "name": "contains",
                                  "params": {"substring": "Tuesday"}}])
    mgr.experiments.save(exp)
    return exp


def wait(mgr, job):
    for _ in range(300):
        state = mgr.job(job["id"])
        if state["status"] != "running":
            return mgr.experiments.get(job["experiment_id"])
        time.sleep(0.02)
    raise AssertionError("the run did not finish")


def test_the_same_change_free_rerun_matches_and_tools_are_replayed(manager):
    from potato.experiments.counterfactual import start
    base = baseline(manager)
    exp = wait(manager, start(manager, "exp-0001", "bot"))
    cf = exp.metadata["counterfactual"]
    assert cf["baseline"] == "exp-0001" and cf["tools_replayed"] == ["lookup"]
    # The lookup answered with the baseline's recorded "Tuesday".
    assert exp.results[0].outputs["tool_calls"][0]["result"] == "Tuesday"
    assert exp.results[0].scores["contains"] == 1.0
    report = cf["comparison"]
    assert report["passed"] and report["metrics"]["contains"]["verdict"] == "no_significant_change"
    assert exp.dataset_version == base.dataset_version


def test_a_variant_that_regresses_is_reported(manager):
    from potato.experiments.counterfactual import start
    baseline(manager)
    exp = wait(manager, start(manager, "exp-0001", "bot@hasty"))
    assert exp.agent["name"] == "bot@hasty"
    report = exp.metadata["counterfactual"]["comparison"]
    assert report["regressions"] == ["contains"] and not report["passed"]
    assert report["metrics"]["contains"]["newly_failing"] == 25


def test_a_call_the_baseline_never_made_gets_an_error(manager):
    from potato.experiments.counterfactual import start
    baseline(manager)
    exp = wait(manager, start(manager, "exp-0001", "bot@curious"))
    calls = exp.results[0].outputs["tool_calls"]
    assert calls[0]["result"] == "Tuesday"
    assert calls[1]["tool"] == "refund" and calls[1].get("error")


def test_a_conversation_replays_the_recorded_user(manager):
    from potato.experiments.counterfactual import RecordedUser, start
    base = baseline(manager, conversational=True)
    base.results[5].outputs["messages"][2]["content"] = "Where is it now?"
    manager.experiments.save(base)
    assert RecordedUser(base).max_turns == 2
    exp = wait(manager, start(manager, "exp-0001", "bot"))
    # Each example's own script, even though the scripts differ.
    five = exp.results[5].outputs["messages"]
    assert [m["content"] for m in five if m["role"] == "user"][1] == "Where is it now?"
    messages = exp.results[3].outputs["messages"]
    assert [m["content"] for m in messages if m["role"] == "user"] == [
        "When does order 3 ship?", "Actually, cancel it."]
    assert messages[-1]["content"] == "Cancelled."
    assert exp.metadata["counterfactual"]["user"] == "replay"
    assert exp.run["simulated_user"]["replay"] == "exp-0001"


def test_each_example_keeps_its_own_script(manager):
    """Scripts are looked up by the example being run, not by its opening."""
    from potato.experiments.counterfactual import RecordedUser
    base = baseline(manager, conversational=True)
    base.results[1].outputs["messages"][2]["content"] = "Make it express."
    user = RecordedUser(base)
    assert user.scripts["q1"] == ["Make it express."] and user.scripts["q2"] == ["Actually, cancel it."]


@pytest.mark.parametrize("kwargs, error, message", [
    ({"baseline_id": "nope", "agent": "bot"}, KeyError, "Unknown experiment"),
    ({"baseline_id": "exp-0001", "agent": "bot@nope"}, KeyError, "no variant"),
    ({"baseline_id": "exp-0001", "agent": "other"}, KeyError, "Unknown agent"),
    ({"baseline_id": "exp-0001", "agent": "bot", "user": "imagine"}, ValueError, "user must be"),
])
def test_bad_requests(manager, kwargs, error, message):
    from potato.experiments.counterfactual import start
    baseline(manager)
    with pytest.raises(error, match=message):
        start(manager, **kwargs)


def test_a_run_without_an_agent_has_no_session_to_replay(manager):
    from potato.experiments.counterfactual import start
    base = baseline(manager)
    base.agent = {}
    manager.experiments.save(base)
    with pytest.raises(ValueError, match="not an agent run"):
        start(manager, "exp-0001", "bot")


def test_simulate_needs_recorded_user_settings(manager):
    from potato.experiments.counterfactual import start
    baseline(manager, conversational=True)
    with pytest.raises(ValueError, match="did not record"):
        start(manager, "exp-0001", "bot", user="simulate")


class TestVariants:
    def test_a_variant_overlays_the_agent_and_merges_nested_settings(self):
        from potato.experiments.agents import _with_variant
        base = {"type": "http", "url": "http://a", "headers": {"X-A": "1", "X-B": "2"},
                "variants": {"v": {}}}
        merged = _with_variant(base, {"headers": {"X-B": "3"}, "version": "2"})
        assert merged == {"type": "http", "url": "http://a", "headers": {"X-A": "1", "X-B": "3"},
                          "version": "2"}

    @pytest.mark.parametrize("variants, message", [
        ("x", "variants maps"), ({"a@b": {}}, "cannot be empty or contain @"),
        ({"v": {"type": "nope"}}, "type must be"), ({"v": {"variants": {}}}, "cannot have variants"),
    ])
    def test_variants_are_checked(self, variants, message):
        from potato.experiments.agents import settings_problem
        problem = settings_problem("bot", {"type": "python", "function": "m:f", "variants": variants})
        assert message in problem

    def test_variants_are_not_sent_to_the_agent(self):
        from potato.experiments.agents import RUNNER_KEYS
        assert "variants" in RUNNER_KEYS


def test_a_call_recorded_only_for_another_example_gets_an_error(manager):
    """lookup(order 7) was recorded for q0 alone: on q1 it has no answer of its
    own, and another example's answer would be wrong for a stateful tool."""
    from potato.experiments.counterfactual import start
    base = baseline(manager)
    for result in base.results[1:]:
        result.outputs["tool_calls"] = [{"tool": "lookup", "arguments": {"order": 8},
                                         "result": "Friday", "call": 0}]
    manager.experiments.save(base)
    exp = wait(manager, start(manager, "exp-0001", "bot"))
    assert exp.results[0].outputs["tool_calls"][0]["result"] == "Tuesday"
    other = exp.results[1]
    assert other.status == "error" and "no recorded answer" in other.error["message"]
    assert other.runs[0]["tool_calls"][0]["error"]["status"] == 404


def test_the_recording_limits_are_reported(manager):
    from potato.experiments.counterfactual import start
    base = baseline(manager)
    base.results[0].outputs["tool_calls"][0].update(result="mail [EMAIL]", result_truncated=90000)
    manager.experiments.save(base)
    exp = wait(manager, start(manager, "exp-0001", "bot"))
    assert exp.metadata["counterfactual"]["recording"] == {"answers_cut": 1, "answers_with_masked_data": 1}
