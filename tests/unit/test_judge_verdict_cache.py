"""
Judge replies are cached, and a shared prompt prefix is sent so providers can
cache it.

Every judge evaluator called its model afresh for every request, so scoring the
same outputs again (a rescore, a rerun in CI) paid for every verdict again.
"""

import pytest

from potato.evaluators.judge_calls import JudgeClient, VerdictStore, verdict_store_for


class _Counter:
    """A judge endpoint that counts its calls."""

    def __init__(self, reply=None, fail=None):
        self.reply = reply if reply is not None else {"score": 1.0, "reasoning": "ok"}
        self.fail = fail
        self.prompts = []
        self.model = "m"

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        if self.fail:
            raise self.fail
        return self.reply


def _config(tmp_path, **ai_config):
    return {"output_annotation_dir": str(tmp_path),
            "ai_support": {"endpoint_type": "openai",
                           "ai_config": {"model": "m", "api_key": "k1", **ai_config}}}


def test_the_same_question_is_answered_from_the_cache(tmp_path):
    endpoint = _Counter()
    client = JudgeClient(_config(tmp_path), endpoint)
    first, call1 = client.query("Is this relevant?", template="t@v1")
    second, call2 = client.query("Is this relevant?", template="t@v1")
    assert len(endpoint.prompts) == 1
    assert first == second == {"score": 1.0, "reasoning": "ok"}
    assert not call1.cache_hit and call2.cache_hit
    assert (call2.input_tokens, call2.output_tokens, call2.cost_usd) == (0, 0, 0.0)


@pytest.mark.parametrize("change", [
    {"prompt": "Is this one relevant?"},
    {"template": "t@v2"},
    {"sample": 1},
    {"ai_config": {"temperature": 0.7}},
    {"ai_config": {"model": "m2"}},
])
def test_anything_that_shapes_the_reply_asks_again(tmp_path, change):
    endpoint = _Counter()
    JudgeClient(_config(tmp_path), endpoint).query("Is this relevant?", template="t@v1")
    config = _config(tmp_path, **change.get("ai_config", {}))
    JudgeClient(config, endpoint).query(change.get("prompt", "Is this relevant?"),
                                        template=change.get("template", "t@v1"),
                                        sample=change.get("sample", 0))
    assert len(endpoint.prompts) == 2


def test_a_new_api_key_does_not_ask_again(tmp_path):
    endpoint = _Counter()
    JudgeClient(_config(tmp_path), endpoint).query("q", template="t")
    JudgeClient(_config(tmp_path, api_key="k2"), endpoint).query("q", template="t")
    assert len(endpoint.prompts) == 1


def test_a_reply_format_change_asks_again(tmp_path):
    from pydantic import BaseModel

    class A(BaseModel):
        score: float = 0.0

    class B(BaseModel):
        score: float = 0.0
        reasoning: str = ""

    endpoint = _Counter()
    client = JudgeClient(_config(tmp_path), endpoint)
    client.query("q", A, template="t")
    client.query("q", B, template="t")
    assert len(endpoint.prompts) == 2


def test_a_failed_call_is_not_stored(tmp_path):
    failing = _Counter(fail=ValueError("bad request"))
    JudgeClient(_config(tmp_path), failing).query("q", template="t")
    endpoint = _Counter()
    reply, call = JudgeClient(_config(tmp_path), endpoint).query("q", template="t")
    assert reply is not None and not call.cache_hit and len(endpoint.prompts) == 1


def test_the_cache_is_keyed_on_the_masked_prompt(tmp_path):
    config = {**_config(tmp_path), "evaluators": {"pii_redaction": {"enabled": True}}}
    endpoint = _Counter()
    client = JudgeClient(config, endpoint)
    client.query("Write to jane@example.com", template="t")
    _, call = client.query("Write to bob@example.org", template="t")
    # Both are sent as "Write to [EMAIL]": the judge would see the same question.
    assert call.cache_hit and len(endpoint.prompts) == 1


def test_where_the_cache_lives(tmp_path):
    assert verdict_store_for({}) is None
    assert verdict_store_for({"output_annotation_dir": str(tmp_path),
                              "evaluators": {"cache": {"enabled": False}}}) is None
    default = verdict_store_for({"output_annotation_dir": str(tmp_path)})
    assert default.path == str(tmp_path / "eval_cache" / "judge_verdicts.sqlite")
    relative = verdict_store_for({"task_dir": str(tmp_path),
                                  "evaluators": {"cache": {"path": "c/v.sqlite"}}})
    assert relative.path == str(tmp_path / "c" / "v.sqlite")


def test_a_pydantic_reply_comes_back_as_its_fields(tmp_path):
    from pydantic import BaseModel

    class V(BaseModel):
        score: float = 0.5

    store = VerdictStore(str(tmp_path / "v.sqlite"))
    store.put("k", V())
    assert store.get("k") == {"score": 0.5}


# ----- prompt prefix ---------------------------------------------------------

class _PrefixAware(_Counter):
    def __init__(self):
        super().__init__()
        self.prefixes = []

    def query_with_usage(self, prompt, output_format=None, prefix=""):
        self.prefixes.append(prefix)
        self.prompts.append(prefix + prompt)
        return self.reply, {"input_tokens": 1200, "output_tokens": 20,
                            "cache_read_input_tokens": 1100 if len(self.prefixes) > 1 else 0,
                            "cache_creation_input_tokens": 0 if len(self.prefixes) > 1 else 1100}


def test_the_prefix_is_sent_apart_and_cache_reads_are_recorded():
    endpoint = _PrefixAware()
    client = JudgeClient({}, endpoint)
    client.query("Question one?", prefix="Transcript...\n\n", template="t")
    _, call = client.query("Question two?", prefix="Transcript...\n\n", template="t")
    assert endpoint.prefixes == ["Transcript...\n\n", "Transcript...\n\n"]
    assert call.cache_read_input_tokens == 1100


def test_an_endpoint_without_prefix_support_gets_the_whole_prompt():
    endpoint = _Counter()
    JudgeClient({}, endpoint).query("Question?", prefix="Transcript. ", template="t")
    assert endpoint.prompts == ["Transcript. Question?"]


def test_every_rubric_node_shares_one_prefix():
    from potato.evaluators.rubric_dag import RubricDagEvaluator
    from tests.unit.test_evaluators_judge_calls import DAG
    endpoint = _PrefixAware()
    endpoint.reply = '{"choice": "yes", "reasoning": "ok"}'
    result = RubricDagEvaluator(dag=DAG, endpoint=endpoint).evaluate(outputs="Paris")
    assert result.score == 1.0
    assert len(endpoint.prefixes) == 2 and endpoint.prefixes[0] == endpoint.prefixes[1]
    assert "Paris" in endpoint.prefixes[0]


def test_anthropic_marks_the_prefix_block_for_caching():
    from potato.ai.anthropic_endpoint import AnthropicEndpoint

    class Usage:
        input_tokens, output_tokens = 1200, 10
        cache_read_input_tokens, cache_creation_input_tokens = 1100, 0

    class Response:
        stop_reason = "end_turn"
        usage = Usage()
        content = [type("Block", (), {"type": "text", "text": "ok"})()]

    class Messages:
        def create(self, **kwargs):
            self.kwargs = kwargs
            return Response()

    ep = AnthropicEndpoint.__new__(AnthropicEndpoint)
    ep.client = type("Client", (), {"messages": Messages()})()
    ep.model, ep.max_tokens, ep.temperature, ep.ai_config = "claude-x", 100, 0.0, {}
    reply, usage = ep.query_with_usage("Question?", None, prefix="Transcript")
    blocks = ep.client.messages.kwargs["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": "Transcript",
                         "cache_control": {"type": "ephemeral"}}
    assert blocks[1]["text"].startswith("Question?")
    assert reply == "ok" and usage["cache_read_input_tokens"] == 1100


# ----- experiment totals -----------------------------------------------------

def test_an_experiment_totals_its_judge_calls_and_cache_hits(tmp_path):
    from potato.experiments.runner import run_experiment
    from tests.unit.test_evaluator_provenance import _Store, _examples
    endpoint = _Counter()
    spec = [{"name": "answer_relevance", "params": {"endpoint": endpoint}}]
    config = {"output_annotation_dir": str(tmp_path)}
    first = run_experiment(_Store(_examples()), "d", spec, experiment_id="e1",
                           evaluator_config=config)
    again = run_experiment(_Store(_examples()), "d", spec, experiment_id="e2",
                           evaluator_config=config)
    assert first.judge_usage["calls"] == 2 and first.judge_usage["cache_hits"] == 0
    assert first.judge_usage["unpriced_calls"] == 2  # no price for the stub's model
    assert again.judge_usage["calls"] == 2 and again.judge_usage["cache_hits"] == 2
    assert len(endpoint.prompts) == 2


def test_cache_settings_are_checked():
    from potato.server_utils.config_module import (
        ConfigValidationError, validate_evaluator_cache_config,
    )
    validate_evaluator_cache_config({"evaluators": {"cache": {"enabled": False,
                                                              "path": "c.sqlite"}}})
    with pytest.raises(ConfigValidationError, match="enabled must be true or false"):
        validate_evaluator_cache_config({"evaluators": {"cache": {"enabled": "no"}}})
    with pytest.raises(ConfigValidationError, match="path must be a file path"):
        validate_evaluator_cache_config({"evaluators": {"cache": {"path": ""}}})


# ----- found in review: only a usable reply is kept; Anthropic cache tokens cost money ------

def test_a_reply_that_does_not_parse_is_asked_again(tmp_path):
    from pydantic import BaseModel

    class Verdict(BaseModel):
        passed: bool = False

    endpoint = _Counter(reply='{"pass": tr')
    client = JudgeClient(_config(tmp_path), endpoint)
    client.query("q", Verdict, template="t")
    _, call = client.query("q", Verdict, template="t")
    assert not call.cache_hit and len(endpoint.prompts) == 2


class _Truncating(_Counter):
    def query_with_usage(self, prompt, output_format=None, prefix=""):
        self.prompts.append(prefix + prompt)
        return '{"score": 1.0}', {"input_tokens": 10, "output_tokens": 100, "truncated": True}


def test_a_cut_off_reply_is_recorded_and_not_kept(tmp_path):
    endpoint = _Truncating()
    client = JudgeClient(_config(tmp_path), endpoint)
    _, first = client.query("q", template="t")
    _, second = client.query("q", template="t")
    assert first.truncated and not second.cache_hit and len(endpoint.prompts) == 2


def test_an_endpoint_that_only_flags_truncation_is_believed(tmp_path):
    endpoint = _Counter()
    endpoint.last_truncated = True
    client = JudgeClient(_config(tmp_path), endpoint)
    _, call = client.query("q", template="t")
    assert call.truncated
    client.query("q", template="t")
    assert len(endpoint.prompts) == 2


def test_the_base_endpoint_reports_truncation_with_its_usage():
    from potato.ai.ai_endpoint import BaseAIEndpoint

    class Cut(BaseAIEndpoint):
        def __init__(self):
            self.max_tokens = 100  # read by the truncation warning

        def _initialize_client(self):
            pass

        def _get_default_model(self):
            return "m"

        def query(self, prompt, output_format=None):
            self._warn_if_truncated("max_tokens")
            self._note_usage(5, 100)
            return "{"

        def _is_truncation_reason(self, reason):
            return reason == "max_tokens"

    _, usage = Cut().query_with_usage("q")
    assert usage["truncated"] is True


def test_anthropic_cache_tokens_are_priced():
    class PricedUsage(_Counter):
        def query_with_usage(self, prompt, output_format=None, prefix=""):
            return "ok", {"input_tokens": 40, "output_tokens": 5,
                          "cache_creation_input_tokens": 10000,
                          "cache_read_input_tokens": 20000}

    config = {"ai_support": {"endpoint_type": "anthropic", "ai_config": {"model": "judge-x"}},
              "ai_budget": {"prices": {"judge-x": [3.0, 15.0]}}}
    _, call = JudgeClient(config, PricedUsage()).query("q", template="t")
    expected = (40 * 3.0 + 5 * 15.0 + 10000 * 3.0 * 1.25 + 20000 * 3.0 * 0.1) / 1e6
    assert call.cost_usd == pytest.approx(expected)


def test_judge_usage_totals_cache_writes_too():
    from potato.experiments.models import ExperimentResult
    from potato.experiments.runner import _judge_usage
    calls = [{"cache_creation_input_tokens": 100, "cache_read_input_tokens": 0, "cost_usd": 0.1},
             {"cache_creation_input_tokens": 0, "cache_read_input_tokens": 90, "cost_usd": 0.01}]
    totals = _judge_usage([ExperimentResult(example_id="a", results=[
        {"metadata": {"judge_calls": calls}}])])
    assert totals["cache_creation_input_tokens"] == 100
    assert totals["cache_read_input_tokens"] == 90


def test_each_repeated_agent_run_asks_the_judge_afresh(tmp_path):
    """Repeats of an agent run (experiments' `repeat`) are scored apart, so a
    retest figure includes the judge's variation; run 0 keeps the key a single
    run always had."""
    from potato.evaluators.judge_calls import judging_run
    endpoint = _Counter()
    client = JudgeClient(_config(tmp_path), endpoint)
    client.query("q", template="t")                      # a plain, unrepeated run
    with judging_run(0):
        _, run0 = client.query("q", template="t")
    with judging_run(1):
        _, run1 = client.query("q", template="t")
    with judging_run(1):
        _, run1_again = client.query("q", template="t")
    with judging_run(1):
        client.query("q", template="t", sample=1)
    assert run0.cache_hit and not run1.cache_hit and run1_again.cache_hit
    assert len(endpoint.prompts) == 3
