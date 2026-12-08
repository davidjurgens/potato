"""Fault injection on simulated tools, and fault plans crossed with a dataset."""

import json
import time

import pytest

from potato.eval_datasets.models import Example
from potato.experiments.agents import AgentTarget, current_run
from potato.experiments.tools import ToolError, ToolSimulation, settings_problem

TOOLS = {"search": {"mode": "static", "response": {"flights": [{"id": "UA1", "price": 120, "direct": True}],
                                                   "currency": "USD"}},
         "book": {"mode": "static", "response": {"ok": True}}}


def sim(faults=None, plans=None):
    block = {"tools": TOOLS}
    if faults is not None:
        block["faults"] = faults
    if plans is not None:
        block["fault_plans"] = plans
    return ToolSimulation("t", block, {})


class TestSettings:
    @pytest.mark.parametrize("faults, fragment", [
        ("x", "must be a list"),
        ([{"tool": "nope", "effect": "error"}], "one of the simulation's tools"),
        ([{"tool": "search", "effect": "explode"}], "effect must be one of"),
        ([{"tool": "search", "effect": "error", "probability": 0}], "probability"),
        ([{"tool": "search", "effect": "error", "probability": 1.5}], "probability"),
        ([{"tool": "search", "effect": "error", "on_call": 0}], "on_call"),
        ([{"tool": "search", "effect": "error", "on_call": 1, "probability": 0.5}], "not both"),
        ([{"tool": "search", "effect": "error", "status": 200}], "status"),
        ([{"tool": "search", "effect": "timeout", "seconds": 120}], "seconds"),
        ([{"tool": "search", "effect": "truncate", "chars": -1}], "chars"),
    ])
    def test_bad_faults_are_named(self, faults, fragment):
        assert fragment in settings_problem("t", {"tools": TOOLS, "faults": faults})

    def test_bad_plans_are_named(self):
        assert "fault_plans maps" in settings_problem("t", {"tools": TOOLS, "fault_plans": []})
        assert "fault plan 'p'" in settings_problem(
            "t", {"tools": TOOLS, "fault_plans": {"p": [{"tool": "x", "effect": "error"}]}})


class TestEffects:
    def test_an_error_on_the_nth_call(self):
        s = sim([{"tool": "search", "effect": "error", "on_call": 2, "status": 503,
                  "message": "upstream down"}]).session("e:x:0")
        assert s.call("search", {})["currency"] == "USD"
        with pytest.raises(ToolError) as err:
            s.call("search", {})
        assert (err.value.status, str(err.value)) == (503, "upstream down")
        assert s.call("search", {})["currency"] == "USD"
        assert s.calls[1]["fault"] == {"effect": "error", "on_call": 2, "status": 503,
                                       "message": "upstream down"}
        assert "fault" not in s.calls[0] and "fault" not in s.calls[2]

    def test_a_timeout_holds_then_fails(self):
        s = sim([{"tool": "book", "effect": "timeout", "seconds": 0.3}]).session("e:x:0")
        started = time.monotonic()
        with pytest.raises(ToolError) as err:
            s.call("book", {})
        assert err.value.status == 504 and time.monotonic() - started >= 0.3

    def test_empty_truncate_and_corrupt_change_the_answer(self):
        s = sim([{"tool": "search", "effect": "empty", "on_call": 1},
                 {"tool": "search", "effect": "truncate", "on_call": 2, "chars": 10},
                 {"tool": "search", "effect": "corrupt", "on_call": 3}]).session("e:x:0")
        assert s.call("search", {}) == {}
        truncated = s.call("search", {})
        assert isinstance(truncated, str) and len(truncated) == 10
        corrupt = s.call("search", {})
        assert corrupt != TOOLS["search"]["response"]
        # The one flight is dropped and the currency is no longer a string,
        # unless the key itself was dropped.
        assert corrupt.get("flights", []) == [] and not isinstance(corrupt.get("currency"), str)

    def test_a_fault_on_every_call_when_no_trigger_is_set(self):
        s = sim([{"tool": "book", "effect": "empty"}]).session("e:x:0")
        assert [s.call("book", {}) for _ in range(3)] == [{}, {}, {}]


class TestProbability:
    FAULTS = [{"tool": "search", "effect": "error", "probability": 0.5}]

    def pattern(self, run_id, simulation=None, example_id="x", run_index=0):
        s = (simulation or sim(self.FAULTS)).session(run_id, example_id, run_index)
        out = []
        for _ in range(20):
            try:
                s.call("search", {})
                out.append(0)
            except ToolError:
                out.append(1)
        return out, s.seed

    def test_the_same_run_draws_the_same_faults(self):
        assert self.pattern("e:x:0") == self.pattern("e:x:0")

    def test_runs_draw_differently_and_both_outcomes_occur(self):
        a, seed_a = self.pattern("e:x:0", run_index=0)
        b, seed_b = self.pattern("e:x:1", run_index=1)
        assert seed_a != seed_b and a != b
        assert 0 < sum(a) < 20

    def test_two_experiments_under_one_plan_meet_the_same_faults(self):
        """Agent v1 and v2 under one plan: the faults belong to the example,
        the run index and the plan, not to the experiment."""
        plan = sim(plans={"flaky": self.FAULTS}).with_plan("flaky")
        v1, _ = self.pattern("exp-10:x:0", plan, example_id="x")
        v2, _ = self.pattern("exp-14:x:0", plan, example_id="x")
        assert v1 == v2
        other_example, _ = self.pattern("exp-14:y:0", plan, example_id="y")
        assert other_example != v1

    def test_a_fault_seed_gives_a_fresh_draw(self):
        plan = sim(plans={"flaky": self.FAULTS}).with_plan("flaky")
        default, _ = self.pattern("e:x:0", plan)
        reseeded, _ = self.pattern("e:x:0", plan.with_seed(7))
        again, _ = self.pattern("e:x:0", plan.with_seed(7))
        assert reseeded != default and reseeded == again

    def test_a_calls_fault_does_not_depend_on_other_calls(self):
        """Two tools with probability faults: the Nth search fails or not
        whatever the agent called before it."""
        faults = [{"tool": "search", "effect": "error", "probability": 0.5},
                  {"tool": "book", "effect": "error", "probability": 0.5}]

        def outcomes(order):
            s = sim(faults).session("e:x:0", "x", 0)
            seen = {"search": [], "book": []}
            for tool in order:
                try:
                    s.call(tool, {})
                    seen[tool].append(0)
                except ToolError:
                    seen[tool].append(1)
            return seen
        a = outcomes(["search"] * 8 + ["book"] * 8)
        b = outcomes(["book", "search"] * 8)
        assert a == b

    def test_a_retry_meets_the_same_faults(self):
        """By design: the pattern belongs to the example run, so retrying
        does not draw a luckier one."""
        assert self.pattern("e:x:0", run_index=0) == self.pattern("e:x:0", run_index=0)


class TestPlans:
    PLANS = {"baseline": [], "flaky": [{"tool": "search", "effect": "error", "on_call": 1}]}

    def test_a_plan_adds_its_faults_to_the_simulations_own(self):
        base = sim([{"tool": "book", "effect": "empty"}], self.PLANS)
        flaky = base.with_plan("flaky")
        assert len(flaky.faults) == 2 and len(base.faults) == 1
        with pytest.raises(ToolError):
            flaky.session("e:x:0").call("search", {})
        assert base.session("e:x:0").call("search", {})["currency"] == "USD"
        with pytest.raises(KeyError):
            base.with_plan("nope")

    def test_a_plan_changes_the_seed(self):
        s = sim(plans=self.PLANS)
        assert s.with_plan("flaky").session("e:x:0").seed != s.with_plan("baseline").session("e:x:0").seed


# ----- in runs ----------------------------------------------------------------

def searches_and_books(inputs):
    tools = current_run().tools
    try:
        found = tools.call("search", {})
    except ToolError as e:
        return {"output": f"sorry, search failed ({e.status})"}
    tools.call("book", {"flight": found["flights"][0]["id"]})
    return {"output": "booked"}


class _Store:
    def __init__(self, examples):
        self.examples = examples

    def resolve_version(self, name, as_of):
        return "v1"

    def list_examples(self, name, as_of="latest", splits=None):
        return self.examples


EXAMPLES = [Example(id=str(i), inputs={"q": i}, reference_outputs={"output": "booked"})
            for i in range(3)]


class TestRuns:
    def test_faults_are_recorded_with_the_seed_and_counted(self):
        from potato.experiments.runner import run_experiment
        simulation = sim([{"tool": "search", "effect": "error", "on_call": 1, "status": 503}])
        exp = run_experiment(_Store(EXAMPLES), "ds", [{"name": "exact_match"}], experiment_id="e",
                             agent_target=AgentTarget("a", {"type": "python",
                                                            "function": f"{__name__}:searches_and_books"}),
                             simulated_tools=simulation)
        assert exp.aggregate_scores["exact_match"] == 0.0
        r = exp.results[0]
        assert r.outputs["output"] == "sorry, search failed (503)"
        assert r.outputs["tool_calls"][0]["fault"]["effect"] == "error"
        assert isinstance(r.runs[0]["fault_seed"], int)
        assert exp.run["simulated_tools"]["faults_injected"] == 3


class TestCrossedPlans:
    @pytest.fixture
    def manager(self, tmp_path):
        from potato.eval_datasets.manager import DatasetsManager
        config = {"output_annotation_dir": str(tmp_path), "datasets": {
            "enabled": True,
            "agents": {"bot": {"type": "python", "function": f"{__name__}:searches_and_books"}},
            "tool_simulations": {"travel": {"tools": TOOLS, "fault_plans": TestPlans.PLANS}}}}
        mgr = DatasetsManager(config)
        mgr.store.create_dataset("ds")
        mgr.store.add_examples("ds", EXAMPLES, note="seed")
        return mgr

    def wait(self, mgr, job_id):
        for _ in range(300):
            job = mgr.job(job_id)
            if job["status"] != "running":
                return job
            time.sleep(0.02)
        raise AssertionError("did not finish")

    def test_each_plan_is_its_own_experiment(self, manager):
        job = manager.start_agent_run("ds", [{"name": "exact_match"}], "bot",
                                      simulated_tools="travel", name="nightly")
        assert job["fault_plans"] == ["baseline", "flaky"] and len(job["experiment_ids"]) == 2
        done = self.wait(manager, job["id"])
        assert done["status"] == "completed" and done["plans_done"] == 2
        base, flaky = (manager.experiments.get(i) for i in job["experiment_ids"])
        assert (base.run["fault_plan"], flaky.run["fault_plan"]) == ("baseline", "flaky")
        assert (base.name, flaky.name) == ("nightly · baseline", "nightly · flaky")
        assert base.aggregate_scores["exact_match"] == 1.0
        assert flaky.aggregate_scores["exact_match"] == 0.0
        # Same example ids in both: they pair up in a comparison.
        assert [r.example_id for r in base.results] == [r.example_id for r in flaky.results]
        assert manager._reserved == set()

    def test_a_fault_seed_is_recorded(self, manager):
        job = manager.start_agent_run("ds", [{"name": "exact_match"}], "bot",
                                      simulated_tools="travel", fault_plans=["flaky"], fault_seed=7)
        self.wait(manager, job["id"])
        assert manager.experiments.get(job["experiment_id"]).run["simulated_tools"]["fault_seed"] == "7"
        with pytest.raises(ValueError, match="fault_seed needs"):
            manager.start_agent_run("ds", [{"name": "exact_match"}], "bot", fault_seed=7)

    def test_a_subset_of_plans_and_unknown_plans(self, manager):
        job = manager.start_agent_run("ds", [{"name": "exact_match"}], "bot",
                                      simulated_tools="travel", fault_plans=["flaky"])
        assert job["experiment_ids"] == [job["experiment_id"]]
        self.wait(manager, job["id"])
        with pytest.raises(KeyError, match="Unknown fault plan"):
            manager.start_agent_run("ds", [{"name": "exact_match"}], "bot",
                                    simulated_tools="travel", fault_plans=["nope"])
        with pytest.raises(ValueError, match="need simulated_tools"):
            manager.start_agent_run("ds", [{"name": "exact_match"}], "bot", fault_plans=["flaky"])
