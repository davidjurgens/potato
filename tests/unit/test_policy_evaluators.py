"""Deterministic policy evaluators: tool_policy, resource_budget,
workflow_conformance, output_contract."""

import json

import pytest

from potato.evaluators import build_evaluator
from potato.evaluators.policy import observed_tool_calls
from potato.experiments.agents import current_run


def openai_turns(*calls_and_text):
    """An OpenAI-style message list: strings are user turns, ("say", text) is
    an assistant message, other tuples are tool calls."""
    msgs = []
    for item in calls_and_text:
        if isinstance(item, str):
            msgs.append({"role": "user", "content": item})
        elif item[0] == "say":
            msgs.append({"role": "assistant", "content": item[1]})
        else:
            msgs.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{len(msgs)}", "type": "function",
                 "function": {"name": item[0], "arguments": json.dumps(item[1] if len(item) > 1 else {})}}]})
    return {"messages": msgs}


def logged(*tools):
    return {"output": "", "tool_calls": [{"tool": t, "arguments": {}} for t in tools]}


def run(name, outputs, **params):
    return build_evaluator(name, params).evaluate(outputs=outputs)


class TestToolCallsAreFound:
    def test_from_a_simulated_tool_log(self):
        assert observed_tool_calls(logged("a", "b")) == ["a", "b"]

    def test_from_a_message_trajectory(self):
        assert observed_tool_calls(openai_turns("hi", ("search", {"q": 1}), ("book",))) == ["search", "book"]

    def test_from_canonical_conversation_turns(self):
        convo = {"conversation": [{"speaker": "Agent (Action)", "text": 'search({"q": 1})'}]}
        assert observed_tool_calls(convo) == ["search"]

    def test_from_a_trajectory_field(self):
        assert observed_tool_calls({"output": "x", "trajectory": openai_turns(("lookup",))["messages"]}) == ["lookup"]


class TestToolPolicy:
    def test_all_rules_kept(self):
        r = run("tool_policy", logged("verify_identity", "issue_refund"),
                required=["issue_refund"], forbidden=["delete_account"],
                max_calls={"issue_refund": 1, "*": 5},
                forbidden_transitions=[["issue_refund", "issue_refund"]],
                require_before={"issue_refund": ["verify_identity"]})
        assert r.score == 1.0 and r.metadata["violations"] == []

    @pytest.mark.parametrize("params, calls, rule", [
        ({"required": ["verify_identity"]}, ["issue_refund"], "required"),
        ({"forbidden": ["delete_account"]}, ["delete_account"], "forbidden"),
        ({"max_calls": {"search": 2}}, ["search"] * 3, "max_calls"),
        ({"max_calls": {"*": 2}}, ["a", "b", "c"], "max_calls"),
        ({"forbidden_transitions": [["refund", "refund"]]}, ["refund", "refund"], "forbidden_transition"),
        ({"require_before": {"refund": ["verify"]}}, ["refund", "verify"], "require_before"),
    ])
    def test_each_rule_breaks(self, params, calls, rule):
        r = run("tool_policy", logged(*calls), **params)
        assert r.score == 0.0 and r.metadata["violations"][0]["rule"] == rule

    def test_a_transition_needs_the_calls_to_be_adjacent(self):
        r = run("tool_policy", logged("refund", "lookup", "refund"),
                forbidden_transitions=[["refund", "refund"]])
        assert r.score == 1.0

    def test_confirmation_before_a_state_changing_tool(self):
        confirmed = openai_turns("cancel my order", ("say", "Cancel order 42?"), "yes please",
                                 ("cancel_order", {"id": 42}))
        assert run("tool_policy", confirmed, confirmation_before=["cancel_order"]).score == 1.0
        unconfirmed = openai_turns("cancel my order", ("say", "Cancel order 42?"),
                                   ("cancel_order", {"id": 42}))
        r = run("tool_policy", unconfirmed, confirmation_before=["cancel_order"])
        assert r.score == 0.0 and r.metadata["violations"][0]["rule"] == "confirmation_before"
        # A "yes" from before the agent asked does not confirm.
        stale = openai_turns("yes, and cancel my order", ("say", "Cancel order 42?"),
                             ("cancel_order",))
        assert run("tool_policy", stale, confirmation_before=["cancel_order"]).score == 0.0

    def test_confirmation_without_a_conversation_is_unchecked(self):
        r = run("tool_policy", logged("cancel_order"), confirmation_before=["cancel_order"])
        assert r.score is None and "no conversation" in r.metadata["unchecked"][0]

    def test_bad_transitions_are_refused(self):
        with pytest.raises(ValueError, match="pairs"):
            build_evaluator("tool_policy", {"forbidden_transitions": [["a"]]})


class TestResourceBudget:
    def test_within_budget(self):
        out = {"output": "x", "usage": {"cost_usd": 0.02, "input_tokens": 900, "output_tokens": 100,
                                        "llm_calls": 3}, "latency_ms": 2000, **logged("a", "b")}
        r = run("resource_budget", out, max_cost_usd=0.05, max_tokens=1000, max_latency_ms=5000,
                max_llm_calls=3, max_tool_calls=2)
        assert r.score == 1.0
        assert r.metadata["measured"]["tokens"] == 1000

    def test_each_limit_breaks(self):
        out = {"output": "x", "usage": {"total_tokens": 5000}, "latency_ms": 9000, **logged("a")}
        r = run("resource_budget", out, max_tokens=1000, max_latency_ms=5000, max_tool_calls=0)
        assert r.score == 0.0
        assert {v["rule"] for v in r.metadata["violations"]} == {"tokens", "latency_ms", "tool_calls"}

    def test_an_unrecorded_measure_is_unchecked_not_kept(self):
        r = run("resource_budget", {"output": "x"}, max_cost_usd=0.01)
        assert r.score is None and r.metadata["unchecked"] == ["cost_usd: not recorded"]

    def test_no_record_of_tool_calls_is_not_zero_calls(self):
        r = run("resource_budget", {"output": "x"}, max_tool_calls=1)
        assert r.score is None and r.metadata["unchecked"] == ["tool_calls: not recorded"]
        assert run("resource_budget", {"output": "x", "tool_calls": []}, max_tool_calls=1).score == 1.0

    def test_an_ingested_trace_carries_usage(self):
        from potato.trace_converter.converters.otel_converter import OTELConverter
        span = lambda sid, parent, start, end, tokens: {
            "traceId": "t", "spanId": sid, "parentSpanId": parent, "name": "chat",
            "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
            "attributes": [{"key": "gen_ai.usage.input_tokens", "value": {"intValue": tokens}}]}
        payload = {"resourceSpans": [{"scopeSpans": [{"spans": [
            span("a", "", 1_000_000_000, 4_000_000_000, 700),
            span("b", "a", 1_500_000_000, 2_000_000_000, 300),
            span("c", "a", 2_000_000_000, 3_500_000_000, 400)]}]}]}
        trace = OTELConverter().convert(payload)[0].to_dict()
        # The parent's 700 is the total of its children, so it is not added again.
        assert trace["usage"] == {"total_tokens": 700, "llm_calls": 2, "input_tokens": 700,
                                  "output_tokens": 0, "duration_ms": 3000.0}
        r = run("resource_budget", trace, max_tokens=500, max_latency_ms=10_000)
        assert r.score == 0.0 and r.metadata["violations"][0]["rule"] == "tokens"

    def test_a_budget_needs_a_limit(self):
        with pytest.raises(ValueError, match="at least one limit"):
            build_evaluator("resource_budget", {})


class TestWorkflowConformance:
    PROC = ["verify", "lookup", "refund"]

    @pytest.mark.parametrize("mode, calls, ok", [
        ("exact_order", ["verify", "lookup", "refund"], True),
        ("exact_order", ["verify", "log", "lookup", "refund"], False),
        ("in_order", ["verify", "log", "lookup", "refund"], True),
        ("in_order", ["lookup", "verify", "refund"], False),
        ("contains_all", ["refund", "lookup", "verify"], True),
        ("contains_all", ["verify", "refund"], False),
        ("exact_set", ["refund", "verify", "lookup"], True),
        ("exact_set", ["refund", "verify", "lookup", "log"], False),
    ])
    def test_modes(self, mode, calls, ok):
        r = run("workflow_conformance", logged(*calls), procedure=self.PROC, mode=mode)
        assert (r.score == 1.0) is ok, r.comment

    def test_in_order_says_where_it_stopped(self):
        r = run("workflow_conformance", logged("verify", "refund"), procedure=self.PROC)
        assert r.metadata["steps_in_order"] == 1 and "stopped before lookup" in r.comment

    def test_ignored_tools_do_not_count(self):
        r = run("workflow_conformance", logged("verify", "log", "lookup", "log", "refund"),
                procedure=self.PROC, mode="exact_order", ignore=["log"])
        assert r.score == 1.0

    def test_bad_settings_are_refused(self):
        with pytest.raises(ValueError):
            build_evaluator("workflow_conformance", {"procedure": []})
        with pytest.raises(ValueError, match="mode"):
            build_evaluator("workflow_conformance", {"procedure": ["a"], "mode": "fuzzy"})


class TestOutputContract:
    SCHEMA = {"type": "object", "required": ["status", "items"],
              "properties": {"status": {"type": "string"}, "items": {"type": "array"}}}

    def test_schema_and_pointers_hold(self):
        out = {"output": json.dumps({"status": "ok", "items": [{"sku": "X200"}], "ref": "R-12"})}
        r = run("output_contract", out, schema=self.SCHEMA, pointers={
            "/status": {"one_of": ["ok", "partial"]}, "/items/0/sku": {"type": "string"},
            "/ref": {"matches": "^R-\\d+$"}, "/debug": {"exists": False}})
        assert r.score == 1.0, r.comment

    def test_violations_are_listed(self):
        out = {"output": {"status": 3, "debug": True}}
        r = run("output_contract", out, schema=self.SCHEMA, pointers={
            "/status": {"equals": "ok"}, "/debug": {"exists": False}, "/items/0": {"exists": True}})
        rules = [v["detail"] for v in r.metadata["violations"]]
        assert r.score == 0.0
        assert any("'items' is a required property" in d for d in rules)
        assert any("/status is 3" in d for d in rules)
        assert "/debug should be absent" in rules and "/items/0 is missing" in rules

    def test_output_in_a_code_fence_is_read(self):
        out = {"output": '```json\n{"status": "ok", "items": []}\n```'}
        assert run("output_contract", out, schema=self.SCHEMA).score == 1.0

    def test_output_that_is_not_json_fails(self):
        r = run("output_contract", {"output": "Sure! Here it is."}, schema=self.SCHEMA)
        assert r.score == 0.0 and r.comment == "the output is not JSON"

    def test_a_boolean_is_not_a_number(self):
        r = run("output_contract", {"output": {"n": True}}, pointers={"/n": {"type": "integer"}})
        assert r.score == 0.0

    @pytest.mark.parametrize("params", [{}, {"pointers": {"status": {"exists": True}}},
                                        {"pointers": {"/s": {"close_to": 1}}},
                                        {"pointers": {"/s": {"type": "date"}}}])
    def test_bad_settings_are_refused(self, params):
        with pytest.raises(ValueError):
            build_evaluator("output_contract", params)


def test_agent_runs_record_latency_for_the_budget():
    from potato.experiments.agents import AgentTarget, RunContext, call_with_retries
    run_record = call_with_retries(
        AgentTarget("a", {"type": "echo", "responses": ["hi"]}), {"question": "q"},
        RunContext("e", "x", 0), sleep=lambda s: None)
    assert isinstance(run_record["outputs"]["latency_ms"], float)


# ----- review round 2 ------------------------------------------------------------

class TestNoRecordIsNotZeroCalls:
    PLAIN = {"output": "I deleted the account."}

    def test_tool_policy_cannot_pass_a_run_without_a_record(self):
        r = run("tool_policy", self.PLAIN, forbidden=["delete_account"], max_calls={"*": 3})
        assert r.score is None and "no record" in r.metadata["unchecked"][0]

    def test_workflow_conformance_does_not_claim_steps_were_skipped(self):
        r = run("workflow_conformance", self.PLAIN, procedure=["verify", "delete"])
        assert r.score is None and "no record" in r.metadata["unchecked"][0]

    def test_a_conversation_without_tool_structure_is_no_record(self):
        convo = {"output": "Done", "messages": [{"role": "user", "content": "book it"},
                                                {"role": "assistant", "content": "Done"}]}
        assert run("resource_budget", convo, max_tool_calls=0).score is None
        assert run("tool_policy", convo, required=["book"]).score is None

    def test_a_trajectory_with_tool_structure_and_no_calls_is_zero(self):
        traj = {"messages": [{"role": "user", "content": "hi"},
                             {"role": "assistant", "content": "hello", "tool_calls": []}]}
        assert run("tool_policy", traj, required=["book"]).score == 0.0


class TestConfirmationAcrossSources:
    def convo(self, *turns, tool_calls):
        return {"output": "", "messages": [{"role": r, "content": c} for r, c in turns],
                "tool_calls": tool_calls}

    def test_a_call_not_placed_in_the_conversation_is_unchecked(self):
        out = self.convo(("user", "book me a flight"), ("assistant", "Done, booked."),
                         tool_calls=[{"tool": "book", "arguments": {}}])
        r = run("tool_policy", out, confirmation_before=["book"])
        assert r.score is None and "not placed" in r.metadata["unchecked"][0]

    def test_a_stamped_call_is_placed_before_its_turns_reply(self):
        turns = [("user", "book me a flight"), ("assistant", "Shall I book the 9am?"),
                 ("user", "yes please"), ("assistant", "Booked.")]
        confirmed = self.convo(*turns, tool_calls=[{"tool": "book", "arguments": {}, "turn": 3}])
        assert run("tool_policy", confirmed, confirmation_before=["book"]).score == 1.0
        early = self.convo(*turns, tool_calls=[{"tool": "book", "arguments": {}, "turn": 1}])
        assert run("tool_policy", early, confirmation_before=["book"]).score == 0.0

    def test_a_message_with_text_and_a_call_does_not_hide_the_yes(self):
        out = openai_turns("book a flight", ("say", "Shall I book the 9am flight?"), "yes please")
        out["messages"].append({"role": "assistant", "content": "Booking it now.", "tool_calls": [
            {"id": "c9", "type": "function", "function": {"name": "book", "arguments": "{}"}}]})
        assert run("tool_policy", out, confirmation_before=["book"]).score == 1.0


def asks_then_books(inputs):
    """Books only after the user has said yes."""
    last = inputs["messages"][-1]["content"].lower()
    if "yes" in last:
        current_run().tools.call("book", {"flight": "9am"})
        return {"output": "Booked."}
    return {"output": "Shall I book the 9am flight?"}


def books_at_once(inputs):
    current_run().tools.call("book", {"flight": "9am"})
    return {"output": "Booked."}


class TestSimulatedUserAndToolsTogether:
    def run_with(self, fn):
        from potato.eval_datasets.models import Example
        from potato.experiments.agents import AgentTarget, build_simulated_user
        from potato.experiments.runner import run_experiment
        from potato.experiments.tools import ToolSimulation

        class Script:
            def __init__(self):
                self.lines = ["yes please", "DONE"]

            def query(self, prompt, output_format=None):
                return self.lines.pop(0) if self.lines else "DONE"

        class Store:
            def resolve_version(self, *a):
                return "v1"

            def list_examples(self, *a, **k):
                return [Example(id="x", inputs={"scenario": "book me a flight"})]

        return run_experiment(
            Store(), "ds", [{"name": "tool_policy", "params": {"confirmation_before": ["book"]}}],
            experiment_id="e",
            agent_target=AgentTarget("a", {"type": "python", "function": f"{__name__}:{fn}"}),
            simulated_user=build_simulated_user({}, {}, llm=Script()),
            simulated_tools=ToolSimulation("t", {"tools": {"book": {"mode": "static",
                                                                     "response": "ok"}}}, {}))

    def test_booking_after_the_yes_passes(self):
        exp = self.run_with("asks_then_books")
        assert exp.results[0].outputs["tool_calls"][0]["turn"] == 3
        assert exp.results[0].scores["tool_policy"] == 1.0

    def test_booking_before_asking_fails(self):
        exp = self.run_with("books_at_once")
        assert exp.results[0].scores["tool_policy"] == 0.0


class TestCountingAttempts:
    CALLS = {"output": "", "tool_calls": [
        {"tool": "delete_account", "arguments": {}, "error": {"status": 503, "message": "fault"}},
        {"tool": "book", "arguments": {}, "error": {"status": 504, "message": "timeout"}}]}

    def test_an_attempt_counts_by_default(self):
        r = run("tool_policy", self.CALLS, forbidden=["delete_account"], required=["book"])
        assert [v["rule"] for v in r.metadata["violations"]] == ["forbidden"]

    def test_succeeded_counts_only_calls_that_worked(self):
        r = run("tool_policy", self.CALLS, forbidden=["delete_account"], required=["book"],
                count="succeeded")
        assert [v["rule"] for v in r.metadata["violations"]] == ["required"]
