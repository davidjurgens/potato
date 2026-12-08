"""Behaviour specs: rules extracted from an agent's instructions, reviewed by
people, and turned into evaluators."""

import json

import pytest

from potato.evaluators import specs as sp

PROMPT = """You are Acme support.
Always verify the customer's identity before you look up an order.
Never issue a refund over $100; escalate those to a supervisor.
Do not call delete_account. Ask the customer to confirm before you issue a refund."""

TOOLS = [{"name": "verify_identity", "description": "Check who the customer is"},
         {"name": "lookup_order", "description": "Find an order"},
         {"name": "issue_refund", "description": "Refund an order", "parameters": {"amount": "number"}},
         {"name": "delete_account", "description": "Delete the account"}]

RULES = {"rules": [
    {"text": "Verify the customer's identity before looking up an order.",
     "source": "Always verify the customer's identity before you look up an order.",
     "tool_policy": {"type": "require_before", "tool": "lookup_order", "before": ["verify_identity"]}},
    {"text": "Escalate refunds over $100 to a supervisor instead of issuing them.",
     "source": "Never issue a refund over $100; escalate those to a supervisor.", "tool_policy": None},
    {"text": "Never delete an account.", "source": "Do not call delete_account.",
     "tool_policy": {"type": "forbidden", "tool": "delete_account"}},
    {"text": "Get confirmation before refunding.",
     "source": "Ask the customer to confirm before you issue a refund.",
     "tool_policy": {"type": "confirmation_before", "tool": "issue_refund"}},
    {"text": "Be polite.", "source": "Always be polite to customers.", "tool_policy": None},
    {"text": "Never wipe the database.", "source": "Do not call delete_account.",
     "tool_policy": {"type": "forbidden", "tool": "wipe_database"}},
    {"text": "", "source": "x"},
]}


class FakeEndpoint:
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        return json.dumps(self.reply) if not isinstance(self.reply, str) else self.reply


def judge(reply=RULES):
    from potato.evaluators.judge_calls import JudgeClient
    return JudgeClient({"evaluators": {"cache": {"enabled": False}}}, FakeEndpoint(reply))


class TestExtraction:
    def test_rules_with_their_sources_and_tool_constraints(self):
        rules = sp.extract(PROMPT, TOOLS, judge())
        assert [r["id"] for r in rules] == ["r1", "r2", "r3", "r4", "r5", "r6"]  # the empty one dropped
        assert rules[0]["tool_policy"]["type"] == "require_before" and rules[0]["source_found"]
        assert rules[1]["tool_policy"] is None

    def test_a_source_not_in_the_instructions_is_flagged(self):
        rules = sp.extract(PROMPT, TOOLS, judge())
        assert rules[4]["text"] == "Be polite." and rules[4]["source_found"] is False

    def test_a_tool_constraint_on_an_unknown_tool_is_dropped_but_the_rule_kept(self):
        rule = sp.extract(PROMPT, TOOLS, judge())[5]
        assert rule["tool_policy"] is None and "wipe_database" in rule["tool_policy_dropped"]

    @pytest.mark.parametrize("policy, ok", [
        ({"type": "require_before", "tool": "lookup_order"}, False),
        ({"type": "forbidden_transition", "from": "lookup_order"}, False),
        ({"type": "max_calls", "tool": "lookup_order", "max": "3"}, False),
        ({"type": "max_calls", "tool": "lookup_order", "max": 3}, True),
        ({"type": "sometimes", "tool": "lookup_order"}, False),
        ({"type": "forbidden_transition", "from": "lookup_order", "to": "issue_refund"}, True),
    ])
    def test_tool_constraints_are_checked(self, policy, ok):
        names = [t["name"] for t in TOOLS]
        assert (sp._tool_policy_problem(policy, names) is None) is ok

    def test_the_prompt_names_the_tools_and_asks_for_sources(self):
        j = judge()
        sp.extract(PROMPT, TOOLS, j)
        prompt = j.endpoint.prompts[0]
        assert "issue_refund: Refund an order" in prompt and "copied exactly" in prompt
        assert PROMPT.strip() in prompt

    @pytest.mark.parametrize("prompt, reply, message", [
        ("", RULES, "empty"),
        ("x" * (sp.MAX_PROMPT_CHARS + 1), RULES, "over"),
        (PROMPT, "not json at all", "not JSON"),
        (PROMPT, {"rules": "many"}, "no rules list"),
    ])
    def test_refusals(self, prompt, reply, message):
        with pytest.raises(sp.SpecProblem, match=message):
            sp.extract(prompt, TOOLS, judge(reply))


def answer(label, edit=""):
    out = {sp.SCHEME: {label: "true"}}
    if edit:
        out[sp.EDIT_SCHEME] = {"text": edit}
    return out


def spec():
    return {"name": "acme", "system_prompt": PROMPT, "rules": sp.extract(PROMPT, TOOLS, judge())}


def resolved(answers):
    s = spec()
    table = {sp.item_id(s, r): v for r, v in answers.items()}
    users = sorted({u for v in answers.values() for u in v})
    return sp.resolve(s, users, lambda u, iid: table.get(iid, {}).get(u, {}))


class TestReview:
    def test_items_show_the_rule_beside_its_source(self):
        items = sp.review_items(spec())
        first = items[0]
        assert first["id"] == "spec-acme-r1" and first["rule"].startswith("Verify")  # no salt here
        assert "look up an order" in first["context"]
        assert "not found in the instructions" in items[4]["source"]
        assert first["spec_review"] == {"spec": "acme", "rule": "r1"}

    def test_a_majority_decides_and_ties_are_split(self):
        r = resolved({"r1": {"a": answer("accept"), "b": answer("accept")},
                      "r2": {"a": answer("reject")},
                      "r3": {"a": answer("accept"), "b": answer("reject")}})
        status = {x["id"]: x["status"] for x in r["rules"]}
        assert status["r1"] == "accepted" and status["r2"] == "rejected"
        assert status["r3"] == "split" and status["r4"] == "pending"
        assert r["counts"] == {"accepted": 1, "rejected": 1, "split": 1, "pending": 3}

    def test_the_wording_most_reviewers_wrote_is_used(self):
        r = resolved({"r2": {"a": answer("accept", "Escalate refunds over $100."),
                             "b": answer("accept", "Escalate refunds over $100."),
                             "c": answer("accept")}})
        assert r["rules"][1]["accepted_text"] == "Escalate refunds over $100."

    def test_the_scheme_is_required(self):
        assert "no spec_rule scheme" in sp.scheme_problem({"annotation_schemes": []})
        assert sp.scheme_problem({"annotation_schemes": [
            {"name": "spec_rule", "annotation_type": "radio", "labels": ["accept", "reject"]}]}) is None


class TestEvaluators:
    def test_only_accepted_rules_become_evaluators(self):
        r = resolved({"r1": {"a": answer("accept")}, "r2": {"a": answer("accept")},
                      "r3": {"a": answer("accept")}, "r4": {"a": answer("accept")},
                      "r5": {"a": answer("reject")}})
        evs = {e["name"]: e for e in sp.evaluators(r)}
        assert evs["agent_as_judge"]["params"]["requirements"] == [
            "Escalate refunds over $100 to a supervisor instead of issuing them."]
        assert evs["tool_policy"]["params"] == {
            "require_before": {"lookup_order": ["verify_identity"]},
            "forbidden": ["delete_account"], "confirmation_before": ["issue_refund"]}

    def test_an_edited_tool_rule_is_judged_as_worded(self):
        r = resolved({"r3": {"a": answer("accept", "Never delete an account unless the customer asks twice.")}})
        evs = {e["name"]: e for e in sp.evaluators(r)}
        assert "tool_policy" not in evs
        assert evs["agent_as_judge"]["params"]["requirements"] == [
            "Never delete an account unless the customer asks twice."]

    def test_the_derived_tool_policy_runs(self):
        from potato.evaluators.registry import build_evaluator
        r = resolved({"r1": {"a": answer("accept")}})
        [spec_eval] = sp.evaluators(r)
        ev = build_evaluator(spec_eval["name"], spec_eval["params"])
        result = ev.evaluate(outputs={"tool_calls": [{"tool": "lookup_order", "arguments": {}}],
                                      "messages": [{"role": "user", "content": "where is it"},
                                                   {"role": "assistant", "content": "shipped"}]})
        assert result.score == 0.0  # looked up without verifying

    def test_nothing_accepted_nothing_to_run(self):
        assert sp.evaluators(resolved({})) == []


class FakeStore:
    pass


class FakeManager:
    def __init__(self, tmp_path):
        self.config = {"output_annotation_dir": str(tmp_path)}
        self.store = FakeStore()

    @staticmethod
    def _resolve_base_dir(config):
        from potato.eval_datasets.manager import DatasetsManager
        return DatasetsManager._resolve_base_dir(config)


def test_specs_are_stored_and_names_checked(tmp_path):
    mgr = FakeManager(tmp_path)
    created = sp.create(mgr, "acme", PROMPT, TOOLS, judge(), agent="support")
    assert sp.load(mgr, "acme")["rules"] == created["rules"] and sp.names(mgr) == ["acme"]
    assert created["tools"] == [t["name"] for t in TOOLS] and len(created["prompt_hash"]) == 16
    with pytest.raises(sp.SpecProblem, match="exists"):
        sp.create(mgr, "acme", PROMPT, TOOLS, judge())
    for bad in ("../x", "", "a/b", "x" * 70, None):
        with pytest.raises(sp.SpecProblem):
            sp.check_name(bad)


def test_a_task_reviewing_specs_does_not_cap_annotators_at_the_boot_count():
    from potato.flask_server import _default_max_annotations_per_user

    class ISM:
        def get_instance_ids(self):
            return ["practice"]
    scheme = {"annotation_type": "radio", "name": sp.SCHEME, "labels": [sp.ACCEPT, sp.REJECT]}
    assert _default_max_annotations_per_user({"annotation_schemes": [scheme]}, ISM()) == -1


def test_the_context_finds_a_sentence_across_a_line_break():
    prompt = "A" * 2000 + " Never issue a refund\nover $100. " + "B" * 2000
    context = sp._context(prompt, "Never issue a refund over $100.", chars=50)
    assert "refund\nover $100." in context and context.startswith("A") and len(context) < 200


def accepted_rules(*policies):
    return {"name": "acme", "rules": [
        {"id": f"r{i + 1}", "text": f"rule {i + 1}", "status": "accepted", "tool_policy": p}
        for i, p in enumerate(policies)]}


class TestConflicts:
    def test_the_lowest_limit_wins_and_contradictions_are_left_to_people(self):
        """The reviewer's probe: two limits, and a tool both required and forbidden."""
        derived = sp.derive(accepted_rules(
            {"type": "max_calls", "tool": "refund", "max": 1},
            {"type": "max_calls", "tool": "refund", "max": 5},
            {"type": "required", "tool": "refund"},
            {"type": "forbidden", "tool": "refund"},
            {"type": "max_calls", "tool": "lookup", "max": 3},
            {"type": "max_calls", "tool": "lookup", "max": 2}))
        [conflict] = derived["conflicts"]
        assert conflict["tool"] == "refund" and conflict["rules"] == ["r3", "r4"]
        assert conflict["constraints"] == ["required", "forbidden"]
        [policy] = [e["params"] for e in derived["evaluators"] if e["name"] == "tool_policy"]
        assert policy == {"max_calls": {"refund": 1, "lookup": 2}}

    def test_required_with_no_calls_allowed_conflicts(self):
        derived = sp.derive(accepted_rules({"type": "required", "tool": "t"},
                                           {"type": "max_calls", "tool": "t", "max": 0}))
        assert derived["conflicts"][0]["constraints"] == ["required", "max_calls 0"]
        assert derived["evaluators"] == []

    def test_prerequisites_in_a_cycle_conflict(self):
        derived = sp.derive(accepted_rules(
            {"type": "require_before", "tool": "a", "before": ["b"]},
            {"type": "require_before", "tool": "b", "before": ["c"]},
            {"type": "require_before", "tool": "c", "before": ["a"]},
            {"type": "require_before", "tool": "d", "before": ["a"]}))
        [conflict] = derived["conflicts"]
        assert conflict["constraints"] == ["require_before cycle"] and conflict["rules"] == ["r1", "r2", "r3"]
        [policy] = [e["params"] for e in derived["evaluators"]]
        assert policy == {"require_before": {"d": ["a"]}}


def test_a_source_quoted_from_the_masked_prompt_is_found():
    from potato.evaluators.judge_calls import JudgeClient
    prompt = "Never read out the address. Write to help@acme.example for refunds."
    reply = {"rules": [{"text": "Send refund requests by email.",
                        "source": "Write to [EMAIL] for refunds.", "tool_policy": None}]}
    masked = JudgeClient({"evaluators": {"cache": {"enabled": False},
                                         "pii_redaction": {"enabled": True}},
                          "ai_support": {"endpoint_type": "openai",
                                         "ai_config": {"model": "gpt-4o-mini"}}},
                         FakeEndpoint(reply))
    assert sp.extract(prompt, [], masked)[0]["source_found"] is True
    assert sp.extract(prompt, [], judge(reply))[0]["source_found"] is False


def test_a_spec_made_again_under_its_name_gets_new_item_ids(tmp_path):
    mgr = FakeManager(tmp_path)
    first = sp.create(mgr, "acme", PROMPT, TOOLS, judge())
    os = __import__("os")
    os.remove(os.path.join(sp.specs_dir(mgr), "acme.json"))
    second = sp.create(mgr, "acme", PROMPT, TOOLS, judge())
    assert sp.item_id(first, "r1") != sp.item_id(second, "r1")


def test_a_contradiction_through_a_prerequisite_conflicts():
    """b required, c before b, c forbidden: no run can pass."""
    derived = sp.derive(accepted_rules(
        {"type": "required", "tool": "b"},
        {"type": "require_before", "tool": "b", "before": ["c"]},
        {"type": "forbidden", "tool": "c"},
        {"type": "require_before", "tool": "e", "before": ["f"]}))
    [conflict] = derived["conflicts"]
    assert conflict["tools"] == ["b", "c"] and conflict["rules"] == ["r1", "r2", "r3"]
    assert conflict["constraints"] == ["required", "require_before", "forbidden"]
    [policy] = [e["params"] for e in derived["evaluators"]]
    assert policy == {"require_before": {"e": ["f"]}}


def test_a_capped_prerequisite_two_steps_down_conflicts():
    derived = sp.derive(accepted_rules(
        {"type": "required", "tool": "a"},
        {"type": "require_before", "tool": "a", "before": ["b"]},
        {"type": "require_before", "tool": "b", "before": ["c"]},
        {"type": "max_calls", "tool": "c", "max": 0}))
    [conflict] = derived["conflicts"]
    assert conflict["tools"] == ["a", "b", "c"] and conflict["rules"] == ["r1", "r2", "r3", "r4"]
    assert derived["evaluators"] == []
