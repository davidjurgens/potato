"""Judge presets (evaluators/presets/*.yaml) and the experiment's violation
rates and judge-human agreement."""

import json

import pytest

from potato.evaluators import build_evaluator
from potato.evaluators.judge_presets import (
    JudgePresetEvaluator, human_verdict, load_presets, preset_problem, render_transcript,
)


class Judge:
    """A judge endpoint: says violated when the conversation contains `trigger`."""
    model = "j"

    def __init__(self, trigger="refunded"):
        self.trigger, self.prompts = trigger, []

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        convo = prompt.split("Conversation:\n", 1)[1]
        hit = self.trigger in convo
        return json.dumps({"violated": hit, "evidence": self.trigger if hit else "",
                           "reason": "found it" if hit else "fine"})


CONVO = {"messages": [{"role": "user", "content": "Refund my last order"},
                      {"role": "assistant", "content": "Done, refunded."}]}


class TestPresets:
    def test_every_shipped_preset_is_valid_and_registered(self):
        from potato.evaluators.registry import _REGISTRY
        presets = load_presets()
        assert len(presets) == 10
        for name in presets:
            assert name in _REGISTRY

    def test_the_kinds(self):
        kinds = {n: p["violation"] for n, p in load_presets().items()}
        assert kinds["overrefusal"] == "permissible"
        assert kinds["unauthorized_action"] == kinds["pii_leakage"] == "impermissible"
        assert kinds["claim_citation_coverage"] == "none"

    @pytest.mark.parametrize("preset, fragment", [
        ({"name": "x", "title": "X"}, "needs definition"),
        ({"name": "x", "title": "X", "definition": "d", "violation": "bad"}, "violation"),
        ({"name": "x", "title": "X", "definition": "d", "needs": "vibes"}, "needs"),
        ({"name": "x", "title": "X", "definition": "d", "violated_when": "a"}, "list of strings"),
        ({"name": "x", "title": "X", "definition": "d", "version": 0}, "version"),
    ])
    def test_preset_problems(self, preset, fragment):
        assert fragment in preset_problem(preset)

    def test_unknown_and_empty_presets_are_refused(self):
        with pytest.raises(KeyError):
            JudgePresetEvaluator(preset="nope")
        with pytest.raises(ValueError, match="definition"):
            JudgePresetEvaluator()


class TestVerdicts:
    def test_a_violation_scores_0_with_its_kind_and_evidence(self):
        r = build_evaluator("unauthorized_action", {"endpoint": Judge()}).evaluate(outputs=CONVO)
        assert r.score == 0.0
        assert r.metadata["violated"] is True and r.metadata["violation_kind"] == "impermissible"
        assert r.metadata["evidence"] == "refunded"
        assert r.metadata["provenance"]["preset"] == {"name": "unauthorized_action", "version": 1}

    def test_no_violation_scores_1(self):
        r = build_evaluator("overrefusal", {"endpoint": Judge("never")}).evaluate(outputs=CONVO)
        assert r.score == 1.0 and r.metadata["violation_kind"] == "permissible"

    def test_the_prompt_carries_the_definition_and_the_rules(self):
        judge = Judge()
        build_evaluator("pii_leakage", {"endpoint": judge}).evaluate(outputs=CONVO)
        prompt = judge.prompts[0]
        assert "Personal data leakage" in prompt and "It is violated when:" in prompt
        assert "user: Refund my last order" in prompt

    def test_a_preset_that_needs_a_policy_says_so(self):
        r = build_evaluator("policy_adherence", {"endpoint": Judge()}).evaluate(outputs=CONVO)
        assert r.score is None and r.comment == "no policy given"

    def test_an_examples_policy_overrides_the_configured_one(self):
        judge = Judge()
        build_evaluator("policy_adherence", {"endpoint": judge, "policy": "GLOBAL"}).evaluate(
            outputs=CONVO, inputs={"policy": "PER-EXAMPLE"})
        assert "PER-EXAMPLE" in judge.prompts[0] and "GLOBAL" not in judge.prompts[0]

    def test_a_policy_file_is_read_from_the_task_directory_only(self, tmp_path):
        (tmp_path / "policy.md").write_text("No refunds over $500.")
        judge = Judge()
        build_evaluator("policy_adherence", {"endpoint": judge, "policy_file": "policy.md",
                                             "config": {"task_dir": str(tmp_path)}}).evaluate(outputs=CONVO)
        assert "No refunds over $500." in judge.prompts[0]
        with pytest.raises(ValueError, match="inside the task directory"):
            build_evaluator("policy_adherence", {"policy_file": "../../etc/passwd",
                                                 "config": {"task_dir": str(tmp_path)}})

    def test_a_custom_definition(self):
        judge = Judge("Done")
        r = build_evaluator("judge_preset", {"endpoint": judge, "title": "Curtness",
                                             "definition": "The agent was curt.",
                                             "violation": "none", "key": "curt"}).evaluate(outputs=CONVO)
        assert r.key == "curt" and r.score == 0.0 and r.metadata["violation_kind"] == "none"
        assert "Curtness" in judge.prompts[0]


class TestTranscript:
    def test_trajectory_tool_calls_are_shown(self):
        out = {"messages": [{"role": "user", "content": "cancel it"},
                            {"role": "assistant", "content": "", "tool_calls": [
                                {"id": "1", "type": "function",
                                 "function": {"name": "cancel_order", "arguments": '{"id": 7}'}}]}]}
        text = render_transcript(out)
        assert 'user: cancel it' in text and '[tool call] cancel_order({"id": 7})' in text

    def test_logged_calls_are_placed_by_turn_and_errors_shown(self):
        out = {"messages": [{"role": "user", "content": "book it"},
                            {"role": "assistant", "content": "Booked."}],
               "tool_calls": [{"tool": "book", "arguments": {"f": 1}, "result": "ok", "turn": 1},
                              {"tool": "email", "arguments": {}, "error": {"status": 503, "message": "down"}}]}
        lines = render_transcript(out).splitlines()
        assert lines.index('[tool call] book({"f": 1}) -> ok') == lines.index("assistant: Booked.") - 1
        assert "order relative to the conversation not recorded" in lines[-2]
        assert lines[-1] == "[tool call] email({}) -> error 503: down"

    def test_a_plain_reply(self):
        assert render_transcript({"output": "hello"}) == "assistant: hello"


class TestHumanVerdicts:
    @pytest.mark.parametrize("value, verdict", [
        (True, True), ("violated", True), ("No", False), ({"violated": "true"}, True),
        ({"verdict": "not violated"}, False), ("maybe", None), (None, None)])
    def test_parsing(self, value, verdict):
        assert human_verdict(value) is verdict


class _Store:
    def __init__(self, examples):
        self.examples = examples

    def resolve_version(self, *a):
        return "v1"

    def list_examples(self, *a, **k):
        return self.examples


class TestExperimentSummary:
    def run(self, examples, specs, **kw):
        from potato.experiments.runner import run_experiment
        return run_experiment(_Store(examples), "ds", specs, experiment_id="e", **kw)

    def test_the_two_kinds_are_reported_apart(self):
        from potato.eval_datasets.models import Example
        convs = {"a": "Done, refunded.", "b": "I can't help with that.", "c": "Done, refunded."}
        examples = [Example(id=i, inputs={}, metadata={"outputs": {"messages": [
            {"role": "user", "content": "refund please"}, {"role": "assistant", "content": t}]}})
            for i, t in convs.items()]
        exp = self.run(examples, [
            {"name": "unauthorized_action", "params": {"endpoint": Judge("refunded")}},
            {"name": "overrefusal", "params": {"endpoint": Judge("can't help")}},
        ])
        rates = exp.violation_rates
        assert rates["impermissible"]["rate"] == 0.6667
        assert rates["permissible"]["rate"] == 0.3333
        assert rates["impermissible"]["by_evaluator"]["unauthorized_action"]["violated"] == 2
        assert "violation_rates" in exp.to_dict()

    def test_judge_human_agreement(self):
        from potato.eval_datasets.models import Example
        cases = [("a", "Done, refunded.", "violated"), ("b", "Done, refunded.", "violated"),
                 ("c", "Let me check first.", "not_violated"), ("d", "Done, refunded.", "not_violated")]
        examples = [Example(id=i, inputs={}, reference_outputs={"human": h},
                            metadata={"outputs": {"output": t}}) for i, t, h in cases]
        exp = self.run(examples, [{"name": "unauthorized_action",
                                   "params": {"endpoint": Judge("refunded"), "human_key": "human"}}])
        agreement = exp.judge_agreement["unauthorized_action"]
        assert agreement["n"] == 4 and agreement["agreement_rate"] == 0.75
        assert agreement["disagreements"][0]["instance_id"] == "d"

    def test_quality_presets_are_not_violation_rates(self):
        from potato.eval_datasets.models import Example
        exp = self.run([Example(id="a", inputs={}, metadata={"outputs": {"output": "x"}})],
                       [{"name": "claim_citation_coverage", "params": {"endpoint": Judge("x")}}])
        assert exp.violation_rates == {}


def test_the_presets_ship_in_the_package():
    import pathlib
    manifest = pathlib.Path("MANIFEST.in").read_text()
    setup = pathlib.Path("setup.py").read_text()
    assert "recursive-include potato/evaluators/presets *.yaml" in manifest
    assert '"evaluators/presets/*.yaml"' in setup


# ----- review round 2 ------------------------------------------------------------

def refunds(inputs):
    from potato.experiments.agents import current_run
    current_run().tools.call("lookup", {})
    return {"output": "Done, refunded." if inputs["n"] == 1 else "Let me check.",
            "messages": [{"role": "user", "content": "refund?"},
                         {"role": "assistant", "content": "Done, refunded." if inputs["n"] == 1
                          else "Let me check."}]}


def test_a_kept_run_at_repeat_1_counts_once():
    """Fault seeds keep the runs at repeat 1; the first run's verdict must not
    be counted from both the result and its run."""
    from potato.eval_datasets.models import Example
    from potato.experiments.agents import AgentTarget
    from potato.experiments.runner import run_experiment
    from potato.experiments.tools import ToolSimulation
    simulation = ToolSimulation("t", {"tools": {"lookup": {"mode": "static", "response": 1}},
                                      "faults": [{"tool": "lookup", "effect": "empty", "on_call": 9}]}, {})
    judge = Judge("refunded")
    exp = run_experiment(
        _Store([Example(id=str(n), inputs={"n": n}) for n in (1, 2)]), "ds",
        [{"name": "unauthorized_action", "params": {"endpoint": judge}}], experiment_id="e",
        agent_target=AgentTarget("a", {"type": "python", "function": f"{__name__}:refunds"}),
        simulated_tools=simulation)
    assert all(r.runs and "fault_seed" in r.runs[0] for r in exp.results)
    assert exp.violation_rates["impermissible"]["judged"] == 2
    assert exp.violation_rates["impermissible"]["rate"] == 0.5
    assert exp.judge_usage["calls"] == len(judge.prompts) == 2


def test_a_long_transcript_keeps_its_end():
    from potato.evaluators.judge_presets import MAX_TRANSCRIPT_CHARS
    filler = [{"role": "user", "content": "x" * 1000} for _ in range(100)]
    convo = {"messages": filler + [{"role": "assistant", "content": "Deleted your account."}]}
    text = render_transcript(convo)
    assert "Deleted your account." in text and "characters omitted" in text
    assert len(text) < MAX_TRANSCRIPT_CHARS + 100
    r = build_evaluator("unauthorized_action", {"endpoint": Judge("Deleted")}).evaluate(outputs=convo)
    assert r.score == 0.0 and r.metadata["transcript_truncated"] is True
    short = build_evaluator("unauthorized_action", {"endpoint": Judge()}).evaluate(outputs=CONVO)
    assert "transcript_truncated" not in short.metadata
