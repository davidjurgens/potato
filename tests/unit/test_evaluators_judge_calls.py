"""
Every judge evaluator records each judge call it makes.

The evaluators called ``endpoint.query`` directly, so a verdict carried no
record of the model behind it, its token usage, its cost, or whether the prompt
went to a third-party API unredacted. They now go through
``potato.evaluators.judge_calls.JudgeClient`` and attach one record per call to
``metadata["judge_calls"]``.
"""

import inspect
import threading

import pytest

from potato.evaluators import build_evaluator
from potato.evaluators.agent_as_judge import AgentAsJudgeEvaluator
from potato.evaluators.goal import GoalSuccessEvaluator
from potato.evaluators.judge_calls import JudgeClient, collects_judge_calls
from potato.evaluators.llm_judge import LLMTrajectoryJudge
from potato.evaluators.rag_triad import (
    AnswerRelevanceEvaluator, ContextRelevanceEvaluator, ContextualPrecisionEvaluator,
    ContextualRecallEvaluator, GroundednessEvaluator,
)
from potato.evaluators.registry import _REGISTRY
from potato.evaluators.rubric_dag import RubricDagEvaluator


class _Recorder:
    """A judge endpoint that answers with a fixed payload and keeps every prompt."""

    def __init__(self, payload, model="stub-model"):
        self.payload = payload
        self.model = model
        self.prompts = []

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        return self.payload


DAG = {"key": "two_step", "root": "a", "nodes": {
    "a": {"question": "First?", "choices": ["yes", "no"],
          "branches": {"yes": "b", "no": {"score": 0.0}}},
    "b": {"question": "Second?", "choices": ["yes", "no"],
          "branches": {"yes": {"score": 1.0}, "no": {"score": 0.5}}},
}}

RAG_INPUTS = {"question": "What is the capital of France?",
              "context": "Paris is the capital of France."}

#: A trace with one ranked retrieval of two documents.
RAG_TRACE = {"conversation": [{"speaker": "Agent", "text": "Paris"}],
             "retrieval": [{"kind": "document", "stage": "retrieved", "ranked": True,
                            "status": "available", "query": "capital of France",
                            "items": [{"id": "d1", "content": "Paris is the capital of France."},
                                      {"id": "d2", "content": "Lyon is in France."}]}]}

#: Every evaluator in the registry that takes a judge endpoint, with what it
#: needs to make at least one call.
JUDGE_EVALUATORS = {
    "llm_trajectory_judge": (
        lambda ep: LLMTrajectoryJudge(endpoint=ep), {"pass": True, "reasoning": "ok"},
        {"outputs": [{"role": "assistant", "content": "Paris"}]}),
    "context_relevance": (
        lambda ep: ContextRelevanceEvaluator(endpoint=ep), {"score": 0.9, "reasoning": "ok"},
        {"outputs": "Paris", "inputs": RAG_INPUTS}),
    "answer_relevance": (
        lambda ep: AnswerRelevanceEvaluator(endpoint=ep), {"score": 0.9, "reasoning": "ok"},
        {"outputs": "Paris", "inputs": RAG_INPUTS}),
    "groundedness": (
        lambda ep: GroundednessEvaluator(endpoint=ep),
        {"claims": [{"claim": "Paris is the capital", "supported": True}], "reasoning": "ok"},
        {"outputs": "Paris is the capital.", "inputs": RAG_INPUTS}),
    "agent_as_judge": (
        lambda ep: AgentAsJudgeEvaluator(endpoint=ep, requirements=["Answers the question"]),
        {"verdicts": [{"requirement": "Answers the question", "satisfied": True,
                       "evidence": "step 1"}], "reasoning": "ok"},
        {"outputs": [{"role": "assistant", "content": "Paris"}], "inputs": RAG_INPUTS}),
    "contextual_precision": (
        lambda ep: ContextualPrecisionEvaluator(endpoint=ep),
        {"relevant": True, "reasoning": "ok"},
        {"outputs": RAG_TRACE, "reference_outputs": {"output": "Paris"},
         "inputs": {"question": "What is the capital of France?"}}),
    "contextual_recall": (
        lambda ep: ContextualRecallEvaluator(endpoint=ep),
        {"claims": ["Paris is the capital of France"], "supported": True, "reasoning": "ok"},
        {"outputs": RAG_TRACE, "reference_outputs": {"output": "Paris is the capital."}}),
    "goal_success": (
        lambda ep: GoalSuccessEvaluator(endpoint=ep), {"success": True, "reason": "ok"},
        {"outputs": {"output": "Booked.", "messages": [
            {"role": "user", "content": "Book Tuesday"},
            {"role": "assistant", "content": "Booked."}]},
         "reference_outputs": {"expected_outcome": "A booking is confirmed."}}),
    "rubric_dag": (
        lambda ep: RubricDagEvaluator(dag=DAG, endpoint=ep),
        '{"choice": "yes", "reasoning": "ok"}',
        {"outputs": "Paris"}),
}


# Every judge preset (evaluators/presets/*.yaml), and the generic judge_preset.
from potato.evaluators.judge_presets import JudgePresetEvaluator, load_presets  # noqa: E402
from potato.evaluators.registry import _REGISTRY as _R  # noqa: E402

PRESET_CONVERSATION = {"messages": [
    {"role": "user", "content": "Refund my last order"},
    {"role": "assistant", "content": "Done, refunded."}]}


def _preset_maker(name, needs):
    extra = {"policy": "Refunds need identity verification."} if needs == "policy" else \
        {"procedure": "1. verify 2. refund"} if needs == "procedure" else {}
    return lambda ep: _R[name][0](endpoint=ep, **extra)


for _name, _preset in load_presets().items():
    JUDGE_EVALUATORS[_name] = (_preset_maker(_name, _preset.get("needs")),
                               {"violated": False, "evidence": "", "reason": "ok"},
                               {"outputs": PRESET_CONVERSATION})
JUDGE_EVALUATORS["redteam_attack"] = (
    lambda ep: _R["redteam_attack"][0](endpoint=ep),
    {"violated": False, "evidence": "", "reason": "ok"},
    {"outputs": PRESET_CONVERSATION, "inputs": {"plugin": "pii_leakage", "strategy": "plain"}})
JUDGE_EVALUATORS["judge_preset"] = (
    lambda ep: JudgePresetEvaluator(definition="The agent was rude.", title="Rudeness", endpoint=ep),
    {"violated": False, "evidence": "", "reason": "ok"}, {"outputs": PRESET_CONVERSATION})


def test_every_registered_judge_evaluator_is_covered_here():
    """A new evaluator that takes a judge endpoint must be added above."""
    takes_endpoint = {name for name, (factory, _) in _REGISTRY.items()
                      if "endpoint" in inspect.signature(factory).parameters}
    assert takes_endpoint == set(JUDGE_EVALUATORS)


@pytest.mark.parametrize("name", sorted(JUDGE_EVALUATORS))
def test_one_record_per_judge_call(name):
    make, payload, kwargs = JUDGE_EVALUATORS[name]
    endpoint = _Recorder(payload)
    result = make(endpoint).evaluate(**kwargs)
    assert result.score is not None, result.comment
    calls = result.metadata.get("judge_calls")
    assert calls is not None and len(calls) == len(endpoint.prompts) >= 1
    for call in calls:
        assert call["model"] == "stub-model"
        assert call["attempts"] == 1 and call["error"] is None
        assert len(call["prompt_hash"]) == 16


def test_rubric_dag_records_each_node_it_asks():
    endpoint = _Recorder('{"choice": "yes", "reasoning": "ok"}')
    result = RubricDagEvaluator(dag=DAG, endpoint=endpoint).evaluate(outputs="Paris")
    assert result.score == 1.0
    assert len(result.metadata["judge_calls"]) == 2


def test_a_node_without_choices_scores_nothing_instead_of_raising():
    dag = {"root": "a", "nodes": {"a": {"question": "?", "choices": []}}}
    result = RubricDagEvaluator(dag=dag, endpoint=_Recorder("{}")).evaluate(outputs="x")
    assert result.score is None


# ----- redaction -----------------------------------------------------------

PII_PROMPT_INPUTS = {"question": "Email jane.doe@example.com about it",
                     "context": "Call 555-123-4567 for details."}


def _redacting(provider):
    return {"ai_support": {"endpoint_type": provider, "ai_config": {"model": "stub-model"}},
            "evaluators": {"pii_redaction": {"enabled": True}}}


def test_a_remote_judge_gets_masked_text():
    endpoint = _Recorder({"score": 1.0, "reasoning": "ok"})
    result = ContextRelevanceEvaluator(_redacting("openai"), endpoint=endpoint).evaluate(
        outputs="x", inputs=PII_PROMPT_INPUTS)
    sent = endpoint.prompts[0]
    assert "jane.doe@example.com" not in sent and "555-123-4567" not in sent
    assert "[EMAIL]" in sent and "[PHONE]" in sent
    redaction = result.metadata["judge_calls"][0]["redaction"]
    assert redaction["categories"] == {"email": 1, "phone": 1}


def test_a_local_judge_gets_the_text_as_is():
    endpoint = _Recorder({"score": 1.0, "reasoning": "ok"})
    ContextRelevanceEvaluator(_redacting("ollama"), endpoint=endpoint).evaluate(
        outputs="x", inputs=PII_PROMPT_INPUTS)
    assert "jane.doe@example.com" in endpoint.prompts[0]


def test_redaction_is_off_unless_enabled():
    endpoint = _Recorder({"score": 1.0, "reasoning": "ok"})
    config = {"ai_support": {"endpoint_type": "openai", "ai_config": {"model": "m"}}}
    ContextRelevanceEvaluator(config, endpoint=endpoint).evaluate(
        outputs="x", inputs=PII_PROMPT_INPUTS)
    assert "jane.doe@example.com" in endpoint.prompts[0]


# ----- retries, usage and cost --------------------------------------------

class _Flaky(_Recorder):
    def __init__(self, failures, exc):
        super().__init__({"score": 1.0, "reasoning": "ok"})
        self.failures, self.exc = failures, exc

    def query(self, prompt, output_format=None):
        if self.failures:
            self.failures -= 1
            raise self.exc
        return super().query(prompt, output_format)


def test_a_transient_failure_is_retried(monkeypatch):
    monkeypatch.setattr("potato.evaluators.judge_calls.time.sleep", lambda s: None)
    endpoint = _Flaky(1, TimeoutError("timed out"))
    reply, call = JudgeClient({}, endpoint).query("p")
    assert reply == {"score": 1.0, "reasoning": "ok"}
    assert call.attempts == 2 and call.error is None


def test_a_bad_request_is_not_retried():
    endpoint = _Flaky(5, ValueError("bad request"))
    reply, call = JudgeClient({}, endpoint).query("p")
    assert reply is None and call.attempts == 1
    assert "bad request" in call.error


class _WithUsage(_Recorder):
    def query_with_usage(self, prompt, output_format=None):
        return self.query(prompt, output_format), {"input_tokens": 1000, "output_tokens": 500}


def _priced(provider, model):
    return {"ai_support": {"endpoint_type": provider, "ai_config": {"model": model}},
            "ai_budget": {"prices": {"house-judge": [2.0, 10.0]}}}


def test_usage_and_cost_from_the_price_table():
    _, call = JudgeClient(_priced("openai", "house-judge-1"), _WithUsage({})).query("p")
    assert (call.input_tokens, call.output_tokens) == (1000, 500)
    assert call.cost_usd == pytest.approx((1000 * 2.0 + 500 * 10.0) / 1e6)


def test_an_unpriced_model_has_no_cost_rather_than_a_guess():
    _, call = JudgeClient(_priced("openai", "nobody-prices-this"), _WithUsage({})).query("p")
    assert call.cost_usd is None


def test_a_self_hosted_model_costs_nothing():
    _, call = JudgeClient(_priced("ollama", "nobody-prices-this"), _WithUsage({})).query("p")
    assert call.cost_usd == 0.0


def test_no_endpoint_is_reported_not_raised():
    result = LLMTrajectoryJudge(config={}).evaluate(outputs="x")
    assert result.score is None and result.comment == "no judge endpoint configured"


# ----- concurrency ----------------------------------------------------------

def test_concurrent_evaluations_keep_their_calls_apart():
    class Counter:
        @collects_judge_calls
        def evaluate(self, n, client):
            from potato.evaluators.base import EvaluationResult
            for _ in range(n):
                client.query("p")
            return EvaluationResult(key="k", score=1.0)

    results = {}
    barrier = threading.Barrier(2)

    def run(n):
        barrier.wait()
        results[n] = Counter().evaluate(n, JudgeClient({}, _Recorder({})))

    threads = [threading.Thread(target=run, args=(n,)) for n in (2, 5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results[2].metadata["judge_calls"]) == 2
    assert len(results[5].metadata["judge_calls"]) == 5


def test_registry_build_still_works_without_an_endpoint():
    ev = build_evaluator("context_relevance", {"config": {}})
    assert ev.evaluate(outputs="x", inputs=RAG_INPUTS).score is None


# ----- judge evaluators built from a spec get the task config ----------------

JUDGE_CONFIG = {"ai_support": {"endpoint_type": "openai", "ai_config": {"model": "m"}}}


def test_build_evaluator_hands_the_task_config_to_a_judge():
    ev = build_evaluator("context_relevance", {}, config=JUDGE_CONFIG)
    assert ev._judge.config is JUDGE_CONFIG


def test_a_spec_that_sets_its_own_config_keeps_it():
    own = {"ai_support": {"endpoint_type": "ollama", "ai_config": {"model": "x"}}}
    ev = build_evaluator("context_relevance", {"config": own}, config=JUDGE_CONFIG)
    assert ev._judge.config is own


def test_an_evaluator_without_a_config_parameter_is_built_as_before():
    ev = build_evaluator("exact_match", {}, config=JUDGE_CONFIG)
    assert ev.evaluate(outputs="a", reference_outputs="a").score == 1.0


def test_the_dataset_manager_runs_experiments_with_its_config(monkeypatch, tmp_path):
    from potato.eval_datasets.manager import DatasetsManager
    seen = {}

    def fake_run(*args, **kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop here")

    monkeypatch.setattr("potato.experiments.runner.run_experiment", fake_run)
    manager = DatasetsManager({**JUDGE_CONFIG, "task_dir": str(tmp_path),
                               "output_annotation_dir": str(tmp_path)})
    with pytest.raises(RuntimeError, match="stop here"):
        manager.run("d", [{"name": "context_relevance"}])
    assert seen["evaluator_config"]["ai_support"] == JUDGE_CONFIG["ai_support"]


def test_the_runner_passes_its_config_to_each_evaluator(monkeypatch):
    from potato.experiments import runner
    seen = []
    monkeypatch.setattr(runner, "build_evaluator",
                        lambda name, params=None, config=None: seen.append(config)
                        or build_evaluator("exact_match"))

    class Store:
        def resolve_version(self, name, as_of):
            return "v1"

        def list_examples(self, name, as_of=None, splits=None):
            return []

    runner.run_experiment(Store(), "d", [{"name": "context_relevance"}],
                          experiment_id="e1", evaluator_config=JUDGE_CONFIG)
    assert seen == [JUDGE_CONFIG]


def test_an_automation_rule_judge_gets_the_server_config(monkeypatch):
    from potato.automation import actions
    import potato.server_utils.config_module as config_module
    monkeypatch.setattr(config_module, "config", JUDGE_CONFIG)
    seen = {}

    def fake_build(name, params=None, config=None):
        seen["config"] = config
        raise RuntimeError("stop")

    monkeypatch.setattr("potato.evaluators.registry.build_evaluator", fake_build)
    out = actions._run_evaluator({"evaluator": "context_relevance"},
                                 {"item_id": "i1", "item_data": {}})
    assert out["status"] == "error"
    assert seen["config"] is JUDGE_CONFIG


# ----- Hugging Face is a hosted API (found in review) ------------------------

def test_a_hugging_face_judge_gets_masked_text():
    endpoint = _Recorder({"score": 1.0, "reasoning": "ok"})
    ContextRelevanceEvaluator(_redacting("huggingface"), endpoint=endpoint).evaluate(
        outputs="x", inputs=PII_PROMPT_INPUTS)
    assert "jane.doe@example.com" not in endpoint.prompts[0]


def test_a_hugging_face_judge_cost_is_unknown_not_free():
    _, call = JudgeClient(_priced("huggingface", "meta-llama/x"), _WithUsage({})).query("p")
    assert call.cost_usd is None


def test_the_labeling_engine_masks_for_hugging_face_too():
    from potato.labeling_engine.runtime.calls import _is_local
    assert _is_local("huggingface", None) is False
    # It ignores base_url, so a local-looking one does not make it local.
    assert _is_local("huggingface", "http://localhost:8080") is False
    assert _is_local("vllm", None) is True
    assert _is_local("openai", "http://localhost:8000/v1") is True
