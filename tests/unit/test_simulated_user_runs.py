"""Agent runs driven by a simulated user, and the goal_success evaluator.

The user model is scripted here: each query returns the next line of a
script, so the conversation is fixed and the assertions exact.
"""

import json

import pytest

from potato.eval_datasets.models import Example
from potato.experiments.agents import (
    AgentTarget, RunContext, build_simulated_user, call_with_retries, simulated_user_problem,
)


class ScriptedUser:
    """A user model: replies from a script, records the prompts it saw."""

    def __init__(self, *lines, fail=None):
        self.lines, self.fail, self.prompts = list(lines), fail, []

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        if self.fail:
            raise self.fail
        return self.lines.pop(0) if self.lines else "DONE"


def chatty(inputs):
    """A python agent in conversation: answers the last user message."""
    return {"output": f"re: {inputs['messages'][-1]['content']}"}


AGENT = {"type": "python", "function": f"{__name__}:chatty"}


def user(*lines, **spec):
    return build_simulated_user(spec, {}, llm=ScriptedUser(*lines))


class TestSettings:
    @pytest.mark.parametrize("spec, fragment", [
        ({"persona": "grumpy"}, "persona must be one of"),
        ({"persona": {"name": "x"}}, "needs a goal"),
        ({"max_turns": 0}, "max_turns"),
        ({"max_turns": 21}, "max_turns"),
        ({"turns": 3}, "unknown keys"),
        ("terse", "must be an object"),
    ])
    def test_bad_settings_are_named(self, spec, fragment):
        assert fragment in simulated_user_problem(spec)

    def test_good_settings_pass(self):
        assert simulated_user_problem({"persona": "terse", "max_turns": 4}) is None
        assert simulated_user_problem({"persona": {"goal": "get a refund"}}) is None

    def test_no_model_is_refused(self):
        with pytest.raises(ValueError, match="needs a model"):
            build_simulated_user({"persona": "terse"}, {})


class TestDone:
    @pytest.mark.parametrize("message, done", [
        ("DONE", True), ("done.", True), ("**Done!**", True), ("", True),
        ("DONE\nthanks", True),
        ("Done with that part, but what about the return flight?", False),
        ("I'm done", False),
    ])
    def test_only_a_done_line_ends_it(self, message, done):
        from potato.simulator.persona_simulator import is_done
        assert is_done(message) is done


class TestConversation:
    def test_the_user_replies_until_done(self):
        u = user("Tuesday, please", "DONE")
        out = AgentTarget("a", AGENT).call({"scenario": "Book a flight"}, RunContext("e", "x", 0), user=u)
        assert [m["content"] for m in out["messages"]] == [
            "Book a flight", "re: Book a flight", "Tuesday, please", "re: Tuesday, please"]
        assert out["output"] == "re: Tuesday, please"
        assert out["simulated_user"] == {"persona": "cooperative", "ended_by": "user_done",
                                         "user_turns": 2}

    def test_max_turns_caps_the_agent_replies(self):
        u = user("more", "more", "more", "more", max_turns=2)
        out = AgentTarget("a", AGENT).call({"scenario": "go"}, RunContext("e", "x", 0), user=u)
        assert sum(1 for m in out["messages"] if m["role"] == "assistant") == 2
        assert out["simulated_user"]["ended_by"] == "max_turns"
        assert out["messages"][-1]["role"] == "assistant"

    def test_the_persona_steers_the_user_prompt(self):
        u = user("DONE", persona="info_withholding")
        AgentTarget("a", AGENT).call({"scenario": "go"}, RunContext("e", "x", 0), user=u)
        assert "volunteer as little as possible" in u.llm.prompts[0]

    def test_an_example_can_bring_its_own_persona(self):
        u = user("DONE")
        inputs = {"scenario": "go", "persona": {"name": "auditor", "goal": "find a billing error"}}
        out = AgentTarget("a", AGENT).call(inputs, RunContext("e", "x", 0), user=u)
        assert out["simulated_user"]["persona"] == "auditor"
        assert "find a billing error" in u.llm.prompts[0]

    def test_a_proxy_agent_keeps_one_session(self):
        t = AgentTarget("a", {"type": "echo", "responses": ["one", "two", "three"]})
        out = t.call({"scenario": "hi"}, RunContext("e", "x", 0), user=user("again", "DONE"))
        assert [m["content"] for m in out["messages"] if m["role"] == "assistant"] == ["one", "two"]

    def test_a_user_model_failure_is_its_own_phase(self):
        u = build_simulated_user({}, {}, llm=ScriptedUser(fail=RuntimeError("quota")))
        run = call_with_retries(AgentTarget("a", AGENT), {"scenario": "go"},
                                RunContext("e", "x", 0), sleep=lambda s: None, user=u)
        assert run["status"] == "error" and run["error"]["phase"] == "simulated_user"
        assert "quota" in run["error"]["message"]


class _Judge:
    """A judge endpoint that passes conversations whose last reply mentions Tuesday."""
    model = "judge"

    def query(self, prompt, output_format=None):
        convo = prompt.split("Conversation:\n", 1)[1]
        last = [l for l in convo.splitlines() if l.startswith("assistant:")][-1]
        return json.dumps({"success": "Tuesday" in last, "reason": "checked"})


class _Store:
    def __init__(self, examples):
        self.examples = examples

    def resolve_version(self, name, as_of):
        return "v1"

    def list_examples(self, name, as_of="latest", splits=None):
        return self.examples


class TestRuns:
    def run(self, users, repeat=1, **kw):
        from potato.experiments.runner import run_experiment
        examples = [Example(id="book", inputs={"scenario": "Book a flight"},
                            reference_outputs={"expected_outcome": "Booked for Tuesday"})]
        return run_experiment(_Store(examples), "ds",
                              [{"name": "goal_success", "params": {"endpoint": _Judge()}}],
                              experiment_id="exp-1", agent_target=AgentTarget("a", AGENT),
                              repeat=repeat, simulated_user=users, **kw)

    def test_goal_success_scores_the_conversation(self):
        exp = self.run(user("Tuesday", "DONE"))
        r = exp.results[0]
        assert r.scores["goal_success"] == 1.0
        assert r.results[0]["metadata"]["simulated_user"]["ended_by"] == "user_done"
        assert exp.run["simulated_user"]["usage"]["calls"] == 2  # "Tuesday", then "DONE"

    def test_pass_hat_k_needs_every_run_to_succeed(self):
        # Run 0's user asks for Tuesday; run 1's user never does.
        u = user("Tuesday", "DONE", "Wednesday", "DONE")
        exp = self.run(u, repeat=2, concurrency=1)
        retest = exp.run["retest"]["goal_success"]
        assert exp.results[0].scores["goal_success"] == 0.5
        assert retest["pass_hat_k"] == 0.0 and retest["agreement"] == 0.0

    def test_an_errored_run_is_a_failed_trial(self):
        """Run 1 of "flaky" errors: an agent that fails half its runs is not
        reliable, whatever its successful runs scored."""
        from potato.experiments.runner import run_experiment

        class HalfBroken:
            name, version, concurrency, retries = "h", "", 1, 0

            def describe(self):
                return {"name": "h"}

            def call(self, inputs, ctx):
                if inputs["id"] == "flaky" and ctx.run_index == 1:
                    raise RuntimeError("timeout")
                return {"output": "4"}
        examples = [Example(id=i, inputs={"id": i}, reference_outputs={"output": "4"})
                    for i in ("flaky", "steady")]
        exp = run_experiment(_Store(examples), "ds", [{"name": "exact_match"}],
                             experiment_id="exp-1", agent_target=HalfBroken(), repeat=2)
        retest = exp.run["retest"]["exact_match"]
        assert retest["examples"] == 2 and retest["pass_hat_k"] == 0.5
        assert retest["errored_runs"] == 1
        # Agreement reads only the scored runs; the flaky example has one.
        assert retest["agreement"] == 1.0

    def test_an_example_all_of_whose_runs_failed_counts_as_failed(self):
        from potato.experiments.runner import _retest
        from potato.experiments.models import ExperimentResult
        ok = {"status": "ok", "scores": {"m": 1.0}}
        bad = {"status": "error", "scores": {}}
        results = [ExperimentResult(example_id="a", runs=[bad, bad]),
                   ExperimentResult(example_id="b", runs=[ok, ok])]
        assert _retest(results)["m"]["pass_hat_k"] == 0.5

    def test_a_run_in_which_everything_errored_still_reports_pass_hat_k(self):
        from potato.experiments.runner import run_experiment

        class Down:
            name, version, concurrency, retries = "d", "", 1, 0

            def describe(self):
                return {"name": "d"}

            def call(self, inputs, ctx):
                raise RuntimeError("down")
        exp = run_experiment(_Store([Example(id="a", inputs={}, reference_outputs={"output": "x"})]),
                             "ds", [{"name": "exact_match"}], experiment_id="exp-1",
                             agent_target=Down(), repeat=2)
        assert exp.status == "failed"
        assert exp.run["retest"]["exact_match"]["pass_hat_k"] == 0.0
        assert exp.run["retest"]["exact_match"]["errored_runs"] == 2

    def test_the_user_models_calls_are_totalled_and_never_cached(self, tmp_path):
        """With the verdict cache on, a repeat still asks the user model again."""
        config = {"output_annotation_dir": str(tmp_path)}
        u = build_simulated_user({}, config, llm=ScriptedUser("Tuesday", "DONE", "Tuesday", "DONE"))
        exp = self.run(u, repeat=2, concurrency=1)
        assert exp.run["simulated_user"]["usage"]["calls"] == 4
        assert len(u.llm.prompts) == 4

    def test_a_simulated_user_needs_an_agent(self):
        from potato.experiments.runner import run_experiment
        with pytest.raises(ValueError, match="needs an agent"):
            run_experiment(_Store([]), "ds", [], experiment_id="e", simulated_user=user())


class TestA2AInputRequired:
    def test_the_simulated_user_answers_the_agents_question(self):
        from tests.unit.test_agent_targets_mcp_a2a import _A2A
        from http.server import ThreadingHTTPServer
        import threading
        server = ThreadingHTTPServer(("127.0.0.1", 0), _A2A)
        server.seen, server.script, server.version = [], ["INPUT", "COMPLETED"], "1.0"
        server.reply_message, server.last_text, server.rpc_error = False, "", False
        server.base = f"http://127.0.0.1:{server.server_port}"
        server.endpoint = server.base + "/a2a"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            t = AgentTarget("a", {"type": "a2a", "url": server.base, "poll_interval_seconds": 0.01})
            out = t.call({"scenario": "book a flight"}, RunContext("e", "x", 0),
                         user=user("Paris", "DONE"))
        finally:
            server.shutdown()
        assert out["messages"][1]["content"] == "Which city?"
        assert out["output"] == "done: Paris" and out["a2a"]["state"] == "completed"
