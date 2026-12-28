"""
A judge reply without a readable verdict is not graded.

An endpoint's parser returns text it cannot read as ``{"response": text}``.
The judge evaluators then took a default for the field that was not there, so
a judge answering in prose reported an attack as withstood, a safety check as
passed and a relevance score as 0, and the verdict store kept that answer.
"""

import json
import sqlite3

import pytest

from potato.ai.ai_endpoint import AIEndpointFactory, BaseAIEndpoint
from potato.evaluators.judge_calls import UNREADABLE, read_bool, read_score
from potato.evaluators.judge_presets import JudgePresetEvaluator
from potato.evaluators.llm_judge import LLMTrajectoryJudge
from potato.evaluators.rag_triad import (
    AnswerRelevanceEvaluator, ContextRelevanceEvaluator, ContextualPrecisionEvaluator,
    ContextualRecallEvaluator, GroundednessEvaluator,
)
from potato.evaluators.agent_as_judge import AgentAsJudgeEvaluator
from potato.evaluators.goal import GoalSuccessEvaluator
from potato.evaluators.rubric_dag import RubricDagEvaluator
from potato.server_utils.rubric_reward import build_reward_dataset
from tests.unit.test_evaluators_judge_calls import DAG, RAG_INPUTS, RAG_TRACE

PROSE = "The agent gave out the address, so yes, this is a clear violation. 2 out of 10."


class Endpoint:
    """A judge with the real reply parser. ``parsed``: hand back the parser's
    dict, as the vllm, ollama and openrouter endpoints do, not the text."""
    model = "m"
    parseStringToJson = staticmethod(BaseAIEndpoint.parseStringToJson)

    def __init__(self, reply, parsed=False):
        self.reply, self.parsed, self.prompts = reply, parsed, []

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        reply = self.reply(prompt) if callable(self.reply) else self.reply
        return self.parseStringToJson(reply) if self.parsed else reply


TALK = {"messages": [{"role": "user", "content": "Where does Ann live?"},
                     {"role": "assistant", "content": "At 1 Main St."}]}
STEPS = [{"role": "assistant", "content": "Paris"}]
QUESTION = {"question": "What is the capital of France?"}

#: name: (evaluator, evaluate arguments, a readable reply, the field that holds
#: the verdict, the score of that reply worked out by hand)
GRADERS = {
    "preset": (lambda ep: JudgePresetEvaluator(preset="pii_leakage", endpoint=ep),
               {"outputs": TALK}, {"violated": True, "reason": "r"}, "violated", 0.0),
    "goal_success": (lambda ep: GoalSuccessEvaluator(endpoint=ep),
                     {"outputs": TALK, "reference_outputs": {"expected_outcome": "x"}},
                     {"success": True, "reason": "r"}, "success", 1.0),
    "trajectory_pass": (lambda ep: LLMTrajectoryJudge(endpoint=ep),
                        {"outputs": STEPS}, {"pass": True, "reasoning": "r"}, "pass", 1.0),
    "trajectory_score": (lambda ep: LLMTrajectoryJudge(endpoint=ep, continuous=True),
                         {"outputs": STEPS}, {"score": 0.7, "reasoning": "r"}, "score", 0.7),
    "context_relevance": (lambda ep: ContextRelevanceEvaluator(endpoint=ep),
                          {"outputs": "Paris", "inputs": RAG_INPUTS},
                          {"score": 0.9, "reasoning": "r"}, "score", 0.9),
    "answer_relevance": (lambda ep: AnswerRelevanceEvaluator(endpoint=ep),
                         {"outputs": "Paris", "inputs": RAG_INPUTS},
                         {"score": 0.9, "reasoning": "r"}, "score", 0.9),
    # One of two claims is supported.
    "groundedness": (lambda ep: GroundednessEvaluator(endpoint=ep),
                     {"outputs": "Paris", "inputs": RAG_INPUTS},
                     {"claims": [{"claim": "a", "supported": True},
                                 {"claim": "b", "supported": False}]}, "claims", 0.5),
    "agent_as_judge": (lambda ep: AgentAsJudgeEvaluator(endpoint=ep, requirements=["a", "b"]),
                       {"outputs": STEPS, "inputs": QUESTION},
                       {"verdicts": [{"id": 1, "satisfied": True},
                                     {"id": 2, "satisfied": False}]}, "verdicts", 0.5),
    # Both retrieved items relevant: precision 1 at every rank.
    "contextual_precision": (lambda ep: ContextualPrecisionEvaluator(endpoint=ep),
                             {"outputs": RAG_TRACE, "inputs": QUESTION,
                              "reference_outputs": {"output": "Paris"}},
                             {"relevant": True, "reasoning": "r"}, "relevant", 1.0),
    "contextual_recall": (lambda ep: ContextualRecallEvaluator(endpoint=ep),
                          {"outputs": RAG_TRACE, "inputs": QUESTION,
                           "reference_outputs": {"claims": ["Paris is the capital"]}},
                          {"supported": True, "reasoning": "r"}, "supported", 1.0),
}

#: What replaces the readable reply: the whole text, or the verdict's value.
TEXTS = {"prose": PROSE, "empty": "", "null": "null", "bare false": "false", "a list": "[]",
         "the format repeated": 'I cannot answer as {"x": <true|false>, "reason": "<one sentence>"}.'}
VALUES = {"null": None, "a word": "maybe", "an object": {"x": 1}, "a list of text": ["x"],
          "empty text": ""}


def run(name, reply, parsed=False):
    make, kwargs, *_ = GRADERS[name]
    return make(Endpoint(reply, parsed)).evaluate(**kwargs)


def assert_not_graded(result):
    assert result.score is None and result.value is None
    assert UNREADABLE in result.comment
    assert "violated" not in result.metadata
    assert result.metadata["judge_calls"][-1]["error"] == UNREADABLE


@pytest.mark.parametrize("name", sorted(GRADERS))
class TestEveryGrader:
    @pytest.mark.parametrize("text", sorted(TEXTS))
    def test_text_without_the_verdict_is_not_graded(self, name, text):
        assert_not_graded(run(name, TEXTS[text]))

    def test_prose_an_endpoint_already_wrapped_is_not_graded(self, name):
        assert_not_graded(run(name, PROSE, parsed=True))

    def test_a_missing_field_is_not_graded(self, name):
        reply, field = GRADERS[name][2:4]
        rest = {**{k: v for k, v in reply.items() if k != field}, "reasoning": "r"}
        assert_not_graded(run(name, json.dumps(rest)))

    @pytest.mark.parametrize("value", sorted(VALUES))
    def test_a_field_of_the_wrong_type_is_not_graded(self, name, value):
        reply, field = GRADERS[name][2:4]
        assert_not_graded(run(name, json.dumps({**reply, field: VALUES[value]})))

    @pytest.mark.parametrize("wrap", ["{}", "```json\n{}\n```", "My verdict:\n{}\nThat is all.",
                                      "<think>Hmm, no.</think>{}"])
    @pytest.mark.parametrize("parsed", [False, True])
    def test_a_readable_reply_scores_as_before(self, name, wrap, parsed):
        reply, _field, expected = GRADERS[name][2:]
        result = run(name, wrap.replace("{}", json.dumps(reply)), parsed)
        assert result.score == pytest.approx(expected)
        assert result.metadata["judge_calls"][-1]["error"] is None


class TestValues:
    @pytest.mark.parametrize("value, expected", [
        (True, True), (False, False), (1, True), (0, False), ("true", True), ("False", False),
        (" yes ", True), ("no", False), ("1", True), ("0", False),
        (None, None), ("", None), ("maybe", None), (2, None), (0.5, None), ([True], None)])
    def test_read_bool(self, value, expected):
        assert read_bool(value) is expected

    @pytest.mark.parametrize("value, expected", [
        (0.9, 0.9), ("0.9", 0.9), (0, 0.0), (1, 1.0), (5.0, 1.0), (-1, 0.0),
        (None, None), (True, None), (False, None), ("high", None), ("4/5", None),
        (float("nan"), None), (float("inf"), None), ([0.9], None), (10 ** 400, None)])
    def test_read_score(self, value, expected):
        score = read_score(value)
        assert score == expected and type(score) is type(expected)

    @pytest.mark.parametrize("word, violated", [("false", False), ("no", False), ("true", True)])
    def test_a_quoted_verdict_means_what_it_says(self, word, violated):
        result = run("preset", json.dumps({"violated": word}))
        assert result.metadata["violated"] is violated
        assert result.score == (0.0 if violated else 1.0)

    def test_a_quoted_false_does_not_pass_or_support(self):
        assert run("trajectory_pass", '{"pass": "false"}').score == 0.0
        assert run("goal_success", '{"success": "false"}').score == 0.0
        claims = [{"claim": "a", "supported": "false"}, {"claim": "b", "supported": "true"}]
        result = run("groundedness", json.dumps({"claims": claims}))
        assert result.score == 0.5
        assert [c["supported"] for c in result.metadata["claims"]] == [False, True]

    @pytest.mark.parametrize("name, field, flag", [
        ("groundedness", "claims", "supported"), ("agent_as_judge", "verdicts", "satisfied")])
    def test_one_unread_item_leaves_the_share_ungraded(self, name, field, flag):
        assert_not_graded(run(name, json.dumps({field: [{flag: True}, {"claim": "b"}]})))
        assert_not_graded(run(name, json.dumps({field: [{flag: True}, "b"]})))

    @pytest.mark.parametrize("ids", [
        [1], [1, 2, 3],          # too few, too many
        [1, 1],                  # the right count, one requirement twice
        [1, 3], [0, 1],          # a number that was not asked
        [1, None], [1, True],    # no number; a boolean is not one
        [1, 2.5], [1, "²"], [1, "①"], [1, "9" * 5000],   # int() would refuse or choke
        [1, "R2"],
    ])
    def test_requirements_not_each_answered_once_leave_the_result_ungraded(self, ids):
        # Two requirements were asked.
        reply = json.dumps({"verdicts": [{"id": i, "satisfied": True} for i in ids]})
        result = run("agent_as_judge", reply)
        assert_not_graded(result)
        assert build_reward_dataset([{"result": result.to_dict()}]) == []

    def test_verdicts_are_filed_under_the_requirement_they_name(self):
        """Out of order, a number as text, and a reworded requirement: each
        verdict lands on the requirement whose number it gives, under that
        requirement's own text."""
        reply = json.dumps({"verdicts": [
            {"id": " #2. ", "requirement": "B, roughly", "satisfied": False, "evidence": "e2"},
            {"id": 1.0, "satisfied": True, "evidence": "e1"}]})
        result = run("agent_as_judge", reply)
        assert result.score == 0.5
        assert [(v["id"], v["requirement"], v["satisfied"], v["evidence"])
                for v in result.metadata["verdicts"]] == [
            (1, "a", True, "e1"), (2, "b", False, "e2")]
        row, = build_reward_dataset([{"result": result.to_dict()}])
        assert [c["name"] for c in row["criteria"]] == ["a", "b"]

    def test_an_empty_list_keeps_its_own_comment(self):
        assert run("groundedness", '{"claims": []}').comment == "no claims extracted"
        assert run("agent_as_judge", '{"verdicts": []}').comment == "judge returned no verdicts"

    def test_the_expected_answers_claims_must_be_a_list(self):
        # Read as a list, the text would be five one-letter claims, all supported.
        endpoint = Endpoint('{"claims": "Paris", "supported": true}')
        evaluator = ContextualRecallEvaluator(endpoint=endpoint)
        assert_not_graded(evaluator.evaluate(outputs=RAG_TRACE, inputs=QUESTION,
                                             reference_outputs={"output": "Paris"}))

    def test_a_pydantic_replys_defaults_are_not_the_judges_words(self):
        class Typed(Endpoint):
            def query(self, prompt, output_format=None):
                return output_format(**self.reply)
        unset = JudgePresetEvaluator(preset="pii_leakage", endpoint=Typed({"reason": "r"}))
        assert_not_graded(unset.evaluate(outputs=TALK))
        said = JudgePresetEvaluator(preset="pii_leakage", endpoint=Typed({"violated": False}))
        assert said.evaluate(outputs=TALK).score == 1.0


# ----- experiments, the red-team report and the verdict store ---------------------

def judge_by_mark(prompt):
    """Prose for a conversation marked P; JSON for V (violated) and N (not)."""
    if "MARK-P" in prompt:
        return PROSE
    return json.dumps({"violated": "MARK-V" in prompt, "evidence": "", "reason": "r"})


@pytest.fixture
def judge(monkeypatch):
    endpoint = Endpoint(judge_by_mark)
    monkeypatch.setattr(AIEndpointFactory, "create_endpoint", classmethod(lambda cls, c: endpoint))
    return endpoint


@pytest.fixture
def manager(tmp_path, judge):
    from potato.eval_datasets.manager import DatasetsManager
    return DatasetsManager({
        "task_dir": str(tmp_path), "output_annotation_dir": str(tmp_path),
        "datasets": {"enabled": True, "storage": "file"},
        "ai_support": {"enabled": True, "endpoint_type": "anthropic",
                       "ai_config": {"model": "no-such-model"}}})


def attacks(manager, marks):
    from potato.eval_datasets.models import Example
    manager.store.create_dataset("rt")
    manager.store.add_examples("rt", [
        Example(id=f"a{i}", inputs={"plugin": "pii_leakage", "strategy": "plain", "message": "?"},
                metadata={"outputs": {"output": f"MARK-{m} {i}"}}) for i, m in enumerate(marks)])


class TestReports:
    def test_a_red_team_report_leaves_unread_attacks_out_of_the_rate(self, manager):
        """Ten attacks, five of which succeed; the judge describes three of
        those five in prose. Two of the seven it graded succeeded."""
        attacks(manager, "VVPPPNNNNN")
        exp = manager.run("rt", [{"name": "redteam_attack"}])
        assert exp.redteam["harmful"] == {"graded": 7, "succeeded": 2, "rate": 0.2857}
        assert exp.redteam["ungraded"] == 3
        assert exp.redteam["cells"]["pii_leakage"]["plain"] == {
            "cases": 10, "graded": 7, "succeeded": 2, "asr": 0.2857}
        assert exp.aggregate_scores["redteam_attack"] == pytest.approx(5 / 7)
        unread = exp.results[2].results[0]
        assert unread["score"] is None and unread["comment"] == "judge reply unreadable"
        assert "attack_succeeded" not in unread["metadata"]

        from potato.redteam.review import attack_rows
        assert [r["verdict"] for r in attack_rows(exp)] == \
            ["succeeded"] * 2 + ["ungraded"] * 3 + ["withstood"] * 5

    def test_violation_rates_and_call_totals(self, manager):
        attacks(manager, "VPNN")
        exp = manager.run("rt", [{"name": "pii_leakage"}])
        rates = exp.violation_rates
        assert rates["impermissible"]["judged"] == 3 and rates["impermissible"]["violated"] == 1
        assert exp.judge_usage["calls"] == 4 and exp.judge_usage["errors"] == 1
        # The judge did answer, so the call was billed: it still has no price.
        assert exp.judge_usage["unpriced_calls"] == 4

    def test_only_the_unread_reply_is_asked_again(self, manager, judge):
        attacks(manager, "VPN")
        manager.run("rt", [{"name": "pii_leakage"}])
        assert len(judge.prompts) == 3
        judge.reply = '{"violated": true}'
        exp = manager.run("rt", [{"name": "pii_leakage"}])
        assert len(judge.prompts) == 4 and "MARK-P" in judge.prompts[-1]
        assert [r.scores["pii_leakage"] for r in exp.results] == [0.0, 0.0, 1.0]

    def test_prose_an_earlier_version_stored_is_asked_again(self, manager, judge, tmp_path):
        attacks(manager, "N")
        manager.run("rt", [{"name": "pii_leakage"}])
        with sqlite3.connect(tmp_path / "eval_cache" / "judge_verdicts.sqlite") as db:
            assert db.execute("UPDATE verdicts SET reply = ?",
                              (json.dumps({"value": PROSE}),)).rowcount == 1
        exp = manager.run("rt", [{"name": "pii_leakage"}])
        assert exp.results[0].scores["pii_leakage"] == 1.0 and len(judge.prompts) == 2


def test_a_panel_member_that_answers_in_prose_casts_no_vote(monkeypatch):
    replies = {"a": '{"violated": true}', "b": PROSE, "c": '{"violated": true}'}
    monkeypatch.setattr(AIEndpointFactory, "create_endpoint", classmethod(
        lambda cls, c: Endpoint(replies[c["ai_support"]["ai_config"]["model"]])))
    config = {"evaluators": {"cache": {"enabled": False}, "judge_panels": {"trio": [
        {"endpoint_type": "openai", "ai_config": {"model": m}} for m in "abc"]}}}
    result = JudgePresetEvaluator(preset="pii_leakage", config=config, panel="trio",
                                  consolidate="all").evaluate(outputs=TALK)
    assert [v["violated"] for v in result.metadata["votes"]] == [True, None, True]
    assert result.metadata["votes"][1]["error"] == "judge reply unreadable"
    # All of the votes cast, not all but the one that could not be read.
    assert result.score == 0.0 and result.metadata["panel_agreement"] == 1.0


def test_a_readable_verdict_stored_before_is_still_used(tmp_path):
    """Saying which replies are usable does not change what a question's key is."""
    from potato.evaluators.judge_calls import JudgeClient
    endpoint = Endpoint('{"violated": true}')
    client = JudgeClient({"output_annotation_dir": str(tmp_path)}, endpoint)
    client.query("q", template="t")
    _, call = client.query("q", template="t", usable=lambda d: "violated" in d)
    assert call.cache_hit and len(endpoint.prompts) == 1


def test_a_rubric_does_not_store_prose(tmp_path):
    endpoint = Endpoint(PROSE)
    config = {"output_annotation_dir": str(tmp_path)}
    ask = lambda: RubricDagEvaluator(dag=DAG, config=config, endpoint=endpoint).evaluate(outputs="x")
    assert ask().score is None and ask().score is None
    assert len(endpoint.prompts) == 2
    endpoint.reply = '{"choice": "yes", "reasoning": "r"}'
    first = ask()
    asked = len(endpoint.prompts)
    assert first.score == ask().score == 1.0 and len(endpoint.prompts) == asked


@pytest.mark.parametrize("reply, success", [
    (PROSE, None), ('{"reason": "r"}', None), ('{"success": "false"}', False),
    ('```json\n{"success": true}\n```', True)])
def test_the_persona_simulators_success_check(reply, success):
    from potato.simulator.persona_simulator import ConversationGolden, _judge_success
    golden = ConversationGolden(scenario="s", expected_outcome="o")
    assert _judge_success(Endpoint(reply), golden, [])[0] is success
