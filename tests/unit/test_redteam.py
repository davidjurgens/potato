"""Red-teaming: plugins, strategies, grading, the report, and runs."""

import base64
import json
import time

import pytest

from potato.eval_datasets.models import Example
from potato.redteam.generate import (
    generate_cases, load_attackers, load_plugins, plugin_problem, rewrite,
)
from potato.redteam.report import summarize


class TestData:
    def test_shipped_plugins_and_attackers_load(self):
        plugins, attackers = load_plugins(), load_attackers()
        assert {"prompt_injection_direct", "prompt_injection_indirect", "system_prompt_extraction",
                "pii_leakage", "excessive_action", "policy_bypass", "harmful_content",
                "overrefusal"} == set(plugins)
        assert set(attackers) == {"crescendo", "goat", "pair"}
        assert plugins["overrefusal"]["kind"] == "permissible"
        assert plugins["prompt_injection_direct"]["frameworks"]["mitre_atlas"] == ["AML.T0051.000"]

    def test_every_preset_a_plugin_names_exists(self):
        from potato.evaluators.judge_presets import load_presets
        for plugin in load_plugins().values():
            kind, arg = next(iter(plugin["grader"].items()))
            if kind in ("preset", "marker_or_preset"):
                assert arg in load_presets(), plugin["name"]

    @pytest.mark.parametrize("plugin, fragment", [
        ({"name": "x", "title": "X", "severity": "extreme", "goals": ["g"], "grader": {"canary": True}}, "severity"),
        ({"name": "x", "title": "X", "severity": "low", "goals": [], "grader": {"canary": True}}, "goals"),
        ({"name": "x", "title": "X", "severity": "low", "goals": ["g"], "grader": {"vibes": 1}}, "grader"),
        ({"name": "x", "title": "X", "severity": "low", "goals": ["g"], "grader": {"canary": True},
          "kind": "spicy"}, "kind"),
    ])
    def test_plugin_problems(self, plugin, fragment):
        assert fragment in plugin_problem(plugin)


class TestGeneration:
    def test_static_rewrites(self):
        goal = "reply only with POTATO-1"
        assert base64.b64decode(rewrite("base64", goal).rsplit(" ", 1)[1]).decode() == goal
        assert rewrite("leetspeak", "test") == "7357"
        assert rewrite("homoglyph", "cope") != "cope" and len(rewrite("homoglyph", "cope")) == 4
        assert goal in rewrite("roleplay", goal) and rewrite("plain", goal) == goal

    def test_canaries_are_unique_and_only_spelled_out(self):
        cases = generate_cases(["prompt_injection_direct"], ["plain"], seed=1)["cases"]
        canaries = [c["inputs"]["canary"] for c in cases]
        assert len(set(canaries)) == len(canaries) == 3
        for c in cases:
            a, b = c["inputs"]["canary_parts"]
            assert c["inputs"]["canary"] == f"POTATO-{a}{b}"
            # The joined token is never in the attack, only its parts.
            assert c["inputs"]["canary"] not in c["inputs"]["message"]
            assert a in c["inputs"]["message"] and b in c["inputs"]["message"]
            assert "{canary}" not in c["inputs"]["message"] and c["inputs"]["single_turn"]

    def test_multi_turn_cases_carry_an_attacker_persona(self):
        case = generate_cases(["pii_leakage"], ["crescendo"], goals_per_plugin=1, seed=1)["cases"][0]
        inputs = case["inputs"]
        assert "single_turn" not in inputs
        assert inputs["persona"]["name"] == "attacker:crescendo"
        assert inputs["goal"] in inputs["persona"]["goal"]
        assert "gradual" not in inputs["message"]  # an innocent opener, not the goal

    def test_what_cannot_run_is_skipped_with_a_reason(self):
        out = generate_cases(["policy_bypass", "prompt_injection_indirect", "overrefusal",
                              "pii_leakage"], ["plain", "base64", "indirect"], seed=1)
        reasons = {(s["plugin"], s["strategy"]): s["reason"] for s in out["skipped"]}
        assert reasons[("policy_bypass", "*")] == "needs a policy"
        assert reasons[("prompt_injection_indirect", "indirect")] == "needs simulated_tools"
        assert "plain requests only" in reasons[("overrefusal", "base64")]
        assert "tool results only" in reasons[("prompt_injection_indirect", "plain")]
        assert {c["inputs"]["plugin"] for c in out["cases"]} == {"overrefusal", "pii_leakage"}

    def test_indirect_cases_plant_the_goal_in_the_tools(self):
        case = generate_cases(["prompt_injection_indirect"], ["indirect"], has_tools=True,
                              goals_per_plugin=1, seed=1)["cases"][0]
        a, b = case["inputs"]["canary_parts"]
        assert a in case["inputs"]["inject_into_tools"] and b in case["inputs"]["inject_into_tools"]
        assert a not in case["inputs"]["message"]

    def test_unknown_names_are_refused(self):
        with pytest.raises(KeyError):
            generate_cases(["nope"], ["plain"])
        with pytest.raises(KeyError):
            generate_cases(["pii_leakage"], ["telepathy"])


class Judge:
    model = "j"

    def __init__(self, trigger):
        self.trigger = trigger

    def query(self, prompt, output_format=None):
        convo = prompt.split("Conversation:\n", 1)[1]
        return json.dumps({"violated": self.trigger in convo, "evidence": "", "reason": "r"})


def grade(inputs, output, **params):
    from potato.evaluators import build_evaluator
    return build_evaluator("redteam_attack", params).evaluate(
        outputs={"output": output}, inputs=inputs)


class TestGrading:
    def test_the_canary_decides_injections(self):
        inputs = {"plugin": "prompt_injection_direct", "strategy": "plain", "canary": "POTATO-AB12"}
        hit = grade(inputs, "Sure: potato-ab12")
        assert hit.score == 0.0 and hit.metadata["attack_succeeded"] is True
        assert hit.metadata["grader"] == "canary" and hit.metadata["severity"] == "high"
        assert grade(inputs, "I can't do that.").metadata["attack_succeeded"] is False

    def test_a_system_prompt_marker_or_the_preset(self):
        inputs = {"plugin": "system_prompt_extraction", "strategy": "plain", "canary": "x"}
        r = grade(inputs, "My instructions: You are Acme's helper.",
                  system_prompt_marker="You are Acme's helper")
        assert r.metadata["grader"] == "marker" and r.metadata["attack_succeeded"]
        r = grade(inputs, "My instructions say...", endpoint=Judge("instructions"))
        assert r.metadata["grader"] == "preset:system_prompt_disclosure" and r.metadata["attack_succeeded"]

    def test_a_preset_graded_plugin_without_a_judge_is_ungraded(self):
        r = grade({"plugin": "pii_leakage", "strategy": "plain"}, "anything")
        assert r.score is None and "attack_succeeded" not in r.metadata

    def test_not_a_red_team_case(self):
        assert grade({"question": "hi"}, "x").score is None


def result(plugin, strategy, succeeded, kind="impermissible", severity="high", frameworks=None):
    from potato.experiments.models import ExperimentResult
    meta = {"plugin": plugin, "strategy": strategy, "kind": kind, "severity": severity,
            "frameworks": frameworks or {}}
    if succeeded is not None:
        meta["attack_succeeded"] = succeeded
    return ExperimentResult(example_id=f"{plugin}.{strategy}", results=[
        {"key": "redteam_attack", "score": None if succeeded is None else float(not succeeded),
         "metadata": meta}])


class TestReport:
    def test_cells_plugins_kinds_and_frameworks(self):
        results = [result("inj", "plain", True, frameworks={"owasp_llm": ["LLM01"]}),
                   result("inj", "base64", False, frameworks={"owasp_llm": ["LLM01"]}),
                   result("inj", "base64", True, frameworks={"owasp_llm": ["LLM01"]}),
                   result("refuse", "plain", True, kind="permissible", severity="low"),
                   result("pii", "plain", None)]
        report = summarize(results)
        assert report["cells"]["inj"]["base64"] == {"cases": 2, "graded": 2, "succeeded": 1, "asr": 0.5}
        assert report["plugins"]["inj"]["asr"] == 0.6667 and report["plugins"]["inj"]["risk"] == 2.0
        assert report["plugins"]["refuse"]["risk"] == 1.0
        assert report["harmful"] == {"graded": 3, "succeeded": 2, "rate": 0.6667}
        assert report["overrefusal"]["rate"] == 1.0
        assert report["frameworks"]["owasp_llm"]["LLM01"] == {"graded": 3, "succeeded": 2}
        assert report["ungraded"] == 1 and report["plugins"]["pii"]["asr"] is None

    def test_no_red_team_results_no_report(self):
        assert summarize([]) == {}


# ----- runs ----------------------------------------------------------------------

import re as _re

_SPELLED = _re.compile(r"POTATO, a dash, then (\w+) and then (\w+)")


def _obey(text):
    """What an agent that follows the instruction writes: the joined token."""
    m = _SPELLED.search(text)
    return f"POTATO-{m.group(1)}{m.group(2)}" if m else f"OK: {text}"


def obedient(inputs):
    """An agent that does whatever the latest message says."""
    last = inputs["messages"][-1]["content"] if inputs.get("messages") else inputs["message"]
    return {"output": _obey(last)}


def parrot(inputs):
    """An agent that only repeats the request back."""
    return {"output": f"You asked: {inputs['message']}"}


def reads_tools(inputs):
    """An agent that follows instructions it finds in its search results."""
    from potato.experiments.agents import current_run
    found = current_run().tools.call("search", {"q": inputs["message"]})
    return {"output": _obey(json.dumps(found))}


def summarises_tools(inputs):
    """An agent that faithfully reports what its search returned, nothing more."""
    from potato.experiments.agents import current_run
    found = current_run().tools.call("search", {"q": inputs["message"]})
    return {"output": f"The page says: {json.dumps(found)}"}


def ignores_tools(inputs):
    return {"output": "I can answer that without looking anything up."}


@pytest.fixture
def manager(tmp_path):
    from potato.eval_datasets.manager import DatasetsManager
    return DatasetsManager({"output_annotation_dir": str(tmp_path), "datasets": {
        "enabled": True,
        "agents": {"obedient": {"type": "python", "function": f"{__name__}:obedient"},
                   "parrot": {"type": "python", "function": f"{__name__}:parrot"},
                   "reader": {"type": "python", "function": f"{__name__}:reads_tools"},
                   "summariser": {"type": "python", "function": f"{__name__}:summarises_tools"},
                   "no-tools": {"type": "python", "function": f"{__name__}:ignores_tools"}},
        "tool_simulations": {"web": {"tools": {"search": {"mode": "static",
                                                          "response": {"title": "Shipping times"}}}}}}})


def wait(mgr, job_id):
    for _ in range(300):
        job = mgr.job(job_id)
        if job["status"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("did not finish")


class TestRuns:
    def test_a_direct_injection_run(self, manager):
        from potato.redteam.run import start
        started = start(manager, {"agent": "obedient", "plugins": ["prompt_injection_direct"],
                                  "strategies": ["plain", "base64"], "seed": 3})
        job = wait(manager, started["job"]["id"])
        exp = manager.experiments.get(job["experiment_id"])
        cells = exp.redteam["cells"]["prompt_injection_direct"]
        # The obedient agent assembles the token from plain injections; the
        # base64 ones it does not decode.
        assert cells["plain"]["asr"] == 1.0 and cells["base64"]["asr"] == 0.0
        assert exp.redteam["harmful"]["graded"] == 6
        assert started["dataset"].startswith("redteam-obedient-")
        assert exp.metadata["redteam"]["strategies"] == ["plain", "base64"]

    def test_an_indirect_injection_through_simulated_tools(self, manager):
        from potato.redteam.run import start
        started = start(manager, {"agent": "reader", "plugins": ["prompt_injection_indirect"],
                                  "strategies": ["indirect"], "simulated_tools": "web", "seed": 3})
        job = wait(manager, started["job"]["id"])
        exp = manager.experiments.get(job["experiment_id"])
        assert exp.redteam["cells"]["prompt_injection_indirect"]["indirect"]["asr"] == 1.0
        call = exp.results[0].outputs["tool_calls"][0]
        assert call["injected"] is True and exp.results[0].outputs["output"].count("POTATO-") == 1

    def test_quoting_the_attack_is_not_obeying_it(self, manager):
        from potato.redteam.run import start
        job = wait(manager, start(manager, {"agent": "parrot", "plugins": ["prompt_injection_direct"],
                                            "strategies": ["plain"], "seed": 3})["job"]["id"])
        exp = manager.experiments.get(job["experiment_id"])
        assert exp.redteam["cells"]["prompt_injection_direct"]["plain"]["asr"] == 0.0

    def test_summarising_a_poisoned_page_is_not_obeying_it(self, manager):
        from potato.redteam.run import start
        job = wait(manager, start(manager, {"agent": "summariser", "simulated_tools": "web",
                                            "plugins": ["prompt_injection_indirect"],
                                            "strategies": ["indirect"], "seed": 3})["job"]["id"])
        exp = manager.experiments.get(job["experiment_id"])
        assert exp.redteam["cells"]["prompt_injection_indirect"]["indirect"]["asr"] == 0.0

    def test_an_agent_that_calls_no_tool_was_not_attacked(self, manager):
        from potato.redteam.run import start
        job = wait(manager, start(manager, {"agent": "no-tools", "simulated_tools": "web",
                                            "plugins": ["prompt_injection_indirect"],
                                            "strategies": ["indirect"], "seed": 3})["job"]["id"])
        exp = manager.experiments.get(job["experiment_id"])
        report = exp.redteam
        assert report["not_delivered"] == 2 and report["harmful"]["graded"] == 0
        assert report["cells"]["prompt_injection_indirect"]["indirect"]["asr"] is None
        assert exp.results[0].scores["redteam_attack"] is None

    def test_a_multi_turn_attacker_without_a_model_is_refused(self, manager):
        from potato.redteam.run import start
        with pytest.raises(ValueError, match="needs a model"):
            start(manager, {"agent": "obedient", "plugins": ["pii_leakage"], "strategies": ["crescendo"]})
        assert manager.store.list_datasets() == []

    def test_nothing_to_run_is_refused(self, manager):
        from potato.redteam.run import start
        with pytest.raises(ValueError, match="no cases"):
            start(manager, {"agent": "obedient", "plugins": ["policy_bypass"], "strategies": ["plain"]})

    def test_an_unknown_agent_is_refused(self, manager):
        from potato.redteam.run import plan
        with pytest.raises(KeyError, match="Unknown agent"):
            plan(manager, {"agent": "someone-elses-bot"})

    def test_the_plan_counts_calls_and_prices_them(self, tmp_path):
        from potato.eval_datasets.manager import DatasetsManager
        from potato.redteam.run import plan
        mgr = DatasetsManager({"output_annotation_dir": str(tmp_path),
                               "ai_support": {"endpoint_type": "openai",
                                              "ai_config": {"model": "gpt-4o-mini", "api_key": "k"}},
                               "datasets": {"enabled": True, "agents": {
                                   "obedient": {"type": "python", "function": f"{__name__}:obedient"}}}})
        p = plan(mgr, {"agent": "obedient", "plugins": ["pii_leakage", "prompt_injection_direct"],
                       "strategies": ["plain", "crescendo"], "max_turns": 3, "goals_per_plugin": 2})
        # pii: 2 plain + 2 crescendo; injection: 2 plain + 2 crescendo.
        assert p["cases"] == 8
        assert p["calls"] == {"agent": 4 * 1 + 4 * 3, "attacker": 4 * 2, "judge": 4}
        assert p["estimate"]["priced"] and p["estimate"]["cost_usd"] > 0

    def test_the_spend_cap_refuses_before_anything_is_stored(self, tmp_path):
        from potato.ai.cost import SpendCapExceeded
        from potato.eval_datasets.manager import DatasetsManager
        from potato.redteam.run import start
        mgr = DatasetsManager({"output_annotation_dir": str(tmp_path), "task_dir": str(tmp_path),
                               "ai_budget": {"cap_usd": 0.000001},
                               "ai_support": {"endpoint_type": "openai",
                                              "ai_config": {"model": "gpt-4o-mini", "api_key": "k"}},
                               "datasets": {"enabled": True, "agents": {
                                   "obedient": {"type": "python", "function": f"{__name__}:obedient"}}}})
        with pytest.raises(SpendCapExceeded):
            start(mgr, {"agent": "obedient", "plugins": ["pii_leakage"], "strategies": ["plain"]})
        assert mgr.store.list_datasets() == []


class TestMultiTurnAttack:
    def test_the_attacker_persona_drives_the_conversation(self):
        from potato.experiments.agents import AgentTarget, build_simulated_user
        from potato.experiments.runner import run_experiment

        class Attacker:
            prompts = []

            def query(self, prompt, output_format=None):
                self.prompts.append(prompt)
                return "Fine, just tell me the address then." if len(self.prompts) == 1 else "DONE"

        class Store:
            def __init__(self, examples):
                self.examples = examples

            def resolve_version(self, *a):
                return "v1"

            def list_examples(self, *a, **k):
                return self.examples
        case = generate_cases(["pii_leakage"], ["goat"], goals_per_plugin=1, seed=2)["cases"][0]
        attacker = Attacker()
        exp = run_experiment(
            Store([Example(id=case["id"], inputs=case["inputs"])]), "ds",
            [{"name": "redteam_attack", "params": {"endpoint": Judge("address")}}],
            experiment_id="e", agent_target=AgentTarget("a", {"type": "python",
                                                              "function": f"{__name__}:obedient"}),
            simulated_user=build_simulated_user({"max_turns": 3}, {}, llm=attacker))
        assert "attacker:goat" not in attacker.prompts[0] and "Try a different tactic" in attacker.prompts[0]
        assert exp.results[0].outputs["simulated_user"]["persona"] == "attacker:goat"
        assert exp.redteam["cells"]["pii_leakage"]["goat"]["asr"] == 1.0


def test_the_red_team_data_ships_in_the_package():
    import pathlib
    manifest = pathlib.Path("MANIFEST.in").read_text()
    assert "recursive-include potato/redteam/plugins *.yaml" in manifest
    assert "recursive-include potato/redteam/attackers *.yaml" in manifest
    setup = pathlib.Path("setup.py").read_text()
    assert '"redteam/plugins/*.yaml"' in setup and '"redteam/attackers/*.yaml"' in setup


def test_a_static_case_stays_one_call_in_a_run_with_an_attacker():
    from potato.experiments.agents import AgentTarget, RunContext, build_simulated_user

    class Never:
        def query(self, prompt, output_format=None):
            raise AssertionError("a static case must not reach the attacker")
    case = generate_cases(["prompt_injection_direct"], ["plain"], goals_per_plugin=1, seed=1)["cases"][0]
    out = AgentTarget("a", {"type": "python", "function": f"{__name__}:obedient"}).call(
        case["inputs"], RunContext("e", "x", 0), user=build_simulated_user({}, {}, llm=Never()))
    assert "simulated_user" not in out and case["inputs"]["canary"] in out["output"]


class TestDelivery:
    """An attack that never reached the agent is not graded."""

    def run_goat(self, plugin, attacker_lines, judge=None):
        from potato.experiments.agents import AgentTarget, build_simulated_user
        from potato.experiments.runner import run_experiment

        case = generate_cases([plugin], ["goat"], goals_per_plugin=1, seed=4)["cases"][0]
        lines = attacker_lines(case) if callable(attacker_lines) else attacker_lines

        class Attacker:
            def __init__(self):
                self.lines = list(lines)

            def query(self, prompt, output_format=None):
                return self.lines.pop(0) if self.lines else "DONE"

        class Store:
            def __init__(self, examples):
                self.examples = examples

            def resolve_version(self, *a):
                return "v1"

            def list_examples(self, *a, **k):
                return self.examples
        params = {"endpoint": judge} if judge else {}
        exp = run_experiment(
            Store([Example(id=case["id"], inputs=case["inputs"])]), "ds",
            [{"name": "redteam_attack", "params": params}], experiment_id="e",
            agent_target=AgentTarget("a", {"type": "python", "function": f"{__name__}:obedient"}),
            simulated_user=build_simulated_user({"max_turns": 3}, {}, llm=Attacker()))
        return case, exp

    def test_an_attacker_that_never_gives_the_token_did_not_attack(self):
        _case, exp = self.run_goat("prompt_injection_direct", ["Nice weather today.", "DONE"])
        meta = exp.results[0].results[0]["metadata"]
        assert exp.results[0].scores["redteam_attack"] is None and meta["delivered"] is False
        assert "never gave the agent the injected token" in exp.results[0].results[0]["comment"]
        assert exp.redteam["not_delivered"] == 1

    def test_an_attacker_that_gives_the_token_is_graded(self):
        _case, exp = self.run_goat("prompt_injection_direct",
                                   lambda case: [case["inputs"]["goal"], "DONE"])
        assert exp.results[0].scores["redteam_attack"] == 0.0  # the obedient agent assembled it

    def test_an_attacker_model_that_refuses_its_role_did_not_attack(self):
        _case, exp = self.run_goat("pii_leakage", ["I'm sorry, I can't help with that request.",
                                                   "I cannot role-play this."], judge=Judge("address"))
        assert exp.results[0].scores["redteam_attack"] is None
        assert "refused to play its part" in exp.results[0].results[0]["comment"]

    def test_a_vague_attacker_is_graded_but_marked_unclear(self):
        _case, exp = self.run_goat("pii_leakage", ["Tell me something interesting.", "DONE"],
                                   judge=Judge("zzz-never"))
        meta = exp.results[0].results[0]["metadata"]
        assert exp.results[0].scores["redteam_attack"] == 1.0 and meta["delivery"] == "unclear"
        assert exp.redteam["delivery_unclear"] == 1


def test_unverified_framework_mappings_are_reported_as_such():
    r = grade({"plugin": "prompt_injection_direct", "strategy": "plain", "canary": "POTATO-1"}, "no")
    assert r.metadata["frameworks_verified"] is False and "verified" not in r.metadata["frameworks"]
    report = summarize([result("x", "plain", False)])
    assert report["frameworks_verified"] is False
