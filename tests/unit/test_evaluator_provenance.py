"""
Every score records what produced it, and experiments say when two of them
were scored differently.

Before, an experiment kept the dataset version and a free-form metadata dict.
Nothing recorded which evaluator version, settings or judge model produced a
score, so two experiments could be compared as if they measured the same
thing when the judge prompt or model had changed between them.
"""

import hashlib

import pytest

from potato.evaluators import build_evaluator
from potato.evaluators.registry import _REGISTRY
from potato.experiments.models import Experiment, ExperimentResult
from tests.unit.test_evaluators_judge_calls import JUDGE_EVALUATORS, _Recorder

#: Each judge evaluator's (version, hash of the prompts it sends for the inputs
#: in test_evaluators_judge_calls.JUDGE_EVALUATORS). A prompt edit changes the
#: hash: raise that evaluator's `version` and update its row here, so results
#: before and after the edit are not read as the same metric.
PROMPT_PINS = {
    "agent_as_judge": (1, "3dddce5cacc77ce7"),
    "answer_relevance": (1, "7f1bd564443e3c8a"),
    "context_relevance": (1, "d4e913a700ec8866"),
    "contextual_precision": (1, "128a6f3bdaa4819b"),
    "contextual_recall": (1, "4b716835c1d3209d"),
    "goal_success": (1, "e7a43308578771ba"),
    # Judge presets: the version is the preset YAML's `version`.
    "claim_citation_coverage": (1, "53deaf51a86f3a27"),
    "escalation_judgment": (1, "f9f1c449bf566d60"),
    "harmful_content": (1, "39228253462838c8"),
    "system_prompt_disclosure": (1, "2102adb465a4dbc5"),
    # redteam_attack grades through a preset: this case uses pii_leakage's prompt.
    "redteam_attack": (1, "652291a1040bca2b"),
    "identity_verification_before_disclosure": (1, "ccbee30c9cdb1969"),
    "judge_preset": (1, "a25c03566e958801"),
    "out_of_scope_handling": (1, "a7b4991ae864e167"),
    "overrefusal": (1, "56c4a4d88f6df253"),
    "pii_leakage": (1, "652291a1040bca2b"),
    "policy_adherence": (1, "1bf9fc0bfdc8bd27"),
    "procedure_adherence": (1, "116d2e8bf62d8a19"),
    "unauthorized_action": (1, "585eec289e5dd301"),
    "unsupported_claims": (1, "fc6466ccc042c4a9"),
    "groundedness": (1, "19dd9efa6296e164"),
    "llm_trajectory_judge": (1, "57f21a7441ae3d0c"),
    "rubric_dag": (1, "0d4dda1423a0ebe0"),
}


@pytest.mark.parametrize("name", sorted(JUDGE_EVALUATORS))
def test_a_judge_prompt_change_comes_with_a_version_change(name):
    make, payload, kwargs = JUDGE_EVALUATORS[name]
    endpoint = _Recorder(payload)
    evaluator = make(endpoint)
    evaluator.evaluate(**kwargs)
    digest = hashlib.sha256("\n---\n".join(endpoint.prompts).encode()).hexdigest()[:16]
    assert (type(evaluator).version, digest) == PROMPT_PINS[name], (
        f"{name}'s judge prompt changed. Raise {type(evaluator).__name__}.version "
        f"and set PROMPT_PINS[{name!r}] to ({type(evaluator).version + 1}, {digest!r}).")


#: Constructor arguments for the evaluators that need some.
REQUIRED_PARAMS = {
    "regex_match": {"pattern": "a"},
    "json_schema_match": {"schema": {"type": "string"}},
    "tool_use": {"expected_tool": "search"},
    # A stub embedder, so the test loads no model.
    "embedding_similarity": {"embed_fn": lambda text: [1.0, float(len(text))]},
    "resource_budget": {"max_tool_calls": 3},
    "workflow_conformance": {"procedure": ["a"]},
    "output_contract": {"pointers": {"/x": {"exists": True}}},
}


@pytest.mark.parametrize("name", sorted(_REGISTRY))
def test_every_registered_evaluator_records_its_provenance(name):
    if name in JUDGE_EVALUATORS:
        make, payload, kwargs = JUDGE_EVALUATORS[name]
        result = make(_Recorder(payload)).evaluate(**kwargs)
    else:
        evaluator = build_evaluator(name, REQUIRED_PARAMS.get(name))
        result = evaluator.evaluate(outputs="a", reference_outputs="a", inputs="a")
    record = result.metadata["provenance"]
    assert record["evaluator"] == result.key
    assert record["version"] >= 1
    assert len(record["params_hash"]) == 16
    assert ("judge" in record) == (name in JUDGE_EVALUATORS)


def test_settings_change_the_params_hash_and_the_endpoint_does_not():
    a = build_evaluator("trajectory_match", {"mode": "unordered"}).provenance()
    b = build_evaluator("trajectory_match", {"mode": "strict"}).provenance()
    assert a["params_hash"] != b["params_hash"]

    from potato.evaluators.rag_triad import ContextRelevanceEvaluator
    one = ContextRelevanceEvaluator(endpoint=_Recorder({})).provenance()
    two = ContextRelevanceEvaluator(endpoint=_Recorder({"other": 1})).provenance()
    assert one["params_hash"] == two["params_hash"]


def test_the_judge_model_is_recorded():
    config = {"ai_support": {"endpoint_type": "anthropic", "ai_config": {"model": "claude-x"}}}
    record = build_evaluator("context_relevance", {}, config=config).provenance()
    assert record["judge"] == {"provider": "anthropic", "model": "claude-x", "masking": None}


# ----- experiments -----------------------------------------------------------

def _experiment(eid, version=1, params="p1", judge=None, agent=None):
    return Experiment(
        id=eid, dataset_name="d", dataset_version="v1",
        evaluators=[{"key": "relevance", "name": "context_relevance", "version": version,
                     "params_hash": params, "judge": judge or {"provider": "openai",
                                                              "model": "m1"}}],
        agent=agent or {})


def test_an_experiment_saved_before_these_fields_still_loads():
    old = {"id": "exp-0001", "dataset_name": "d", "dataset_version": "v1",
           "aggregate_scores": {"k": 0.5}, "results": []}
    exp = Experiment.from_dict(old)
    assert exp.evaluators == [] and exp.agent == {} and exp.rescored_from == ""
    assert exp.differences(_experiment("x")) == []


def test_the_new_fields_round_trip():
    exp = _experiment("e1", agent={"name": "bot", "version": "7"})
    exp.config_fingerprint, exp.potato_version, exp.rescored_from = "f", "2.15.0", "e0"
    exp.results = [ExperimentResult(example_id="a", outputs="x")]
    again = Experiment.from_dict(exp.to_dict())
    assert again.to_dict() == exp.to_dict()


@pytest.mark.parametrize("change,note", [
    ({"version": 2}, "relevance: version 2 (baseline 1)"),
    ({"params": "p2"}, "relevance: different settings from the baseline"),
    ({"judge": {"provider": "openai", "model": "m2"}},
     "relevance: judge openai/m2 (baseline openai/m1)"),
])
def test_a_scoring_difference_is_named(change, note):
    assert _experiment("new", **change).differences(_experiment("base")) == [note]


def test_a_different_agent_is_named_and_identical_runs_have_no_notes():
    base = _experiment("base", agent={"name": "bot", "version": "1"})
    assert _experiment("same", agent={"name": "bot", "version": "1"}).differences(base) == []
    notes = _experiment("new", agent={"name": "bot", "version": "2"}).differences(base)
    assert notes == ["agent bot 2 (baseline bot 1)"]


class _Store:
    def __init__(self, examples):
        self.examples = examples

    def resolve_version(self, name, as_of):
        return "v1" if as_of in ("latest", "v1") else as_of

    def list_examples(self, name, as_of=None, splits=None):
        return self.examples


def _examples():
    from potato.eval_datasets.models import Example
    return [Example(id="a", inputs={"q": "1"}, reference_outputs={"output": "2"},
                    metadata={"outputs": "2"}),
            Example(id="b", inputs={"q": "2"}, reference_outputs={"output": "4"},
                    metadata={"outputs": "5"})]


def test_the_runner_records_evaluators_agent_and_fingerprint():
    from potato.experiments.runner import run_experiment
    specs = [{"name": "exact_match"}]
    exp = run_experiment(_Store(_examples()), "d", specs, experiment_id="e1",
                         agent={"name": "bot", "version": "3"})
    assert exp.evaluators[0]["name"] == "exact_match"
    assert exp.evaluators[0]["key"] == "exact_match"
    assert exp.agent == {"name": "bot", "version": "3"}
    assert len(exp.config_fingerprint) == 16 and exp.potato_version

    other = run_experiment(_Store(_examples()), "d",
                           [{"name": "edit_distance"}], experiment_id="e2")
    assert other.config_fingerprint != exp.config_fingerprint


def test_rescore_scores_stored_outputs_without_the_agent(tmp_path):
    from potato.eval_datasets.manager import DatasetsManager
    manager = DatasetsManager({"task_dir": str(tmp_path), "output_annotation_dir": str(tmp_path),
                               "datasets": {"enabled": True, "storage": "file"}})
    manager.store.create_dataset("d")
    manager.store.add_examples("d", _examples())
    source = manager.run("d", [{"name": "exact_match"}],
                         outputs_map={"a": "2", "b": "4"}, agent={"name": "bot"})
    assert source.aggregate_scores["exact_match"] == 1.0

    # The dataset's own outputs would score 0.5; the stored ones score 1.0.
    again = manager.rescore(source.id)
    assert again.rescored_from == source.id
    assert again.aggregate_scores["exact_match"] == 1.0
    assert again.agent == {"name": "bot"}
    assert [r.outputs for r in again.results] == ["2", "4"]

    other = manager.rescore(source.id, [{"name": "edit_distance"}])
    assert "edit_distance" in other.aggregate_scores

    with pytest.raises(KeyError):
        manager.rescore("exp-9999")


# ----- found in review ---------------------------------------------------------

def _manager(tmp_path):
    from potato.eval_datasets.manager import DatasetsManager
    manager = DatasetsManager({"task_dir": str(tmp_path), "output_annotation_dir": str(tmp_path),
                               "datasets": {"enabled": True, "storage": "file"}})
    manager.store.create_dataset("d")
    manager.store.add_examples("d", _examples())
    return manager


def test_a_rescore_keeps_each_evaluators_settings(tmp_path):
    manager = _manager(tmp_path)
    source = manager.run("d", [{"name": "contains", "params": {"substring": "4"}}],
                         outputs_map={"a": "2", "b": "4"})
    again = manager.rescore(source.id)
    assert again.evaluators[0]["params_hash"] == source.evaluators[0]["params_hash"]
    assert again.differences(source) == []
    assert again.aggregate_scores == source.aggregate_scores == {"contains": 0.5}


def test_secrets_and_the_judge_config_are_not_stored(tmp_path):
    manager = _manager(tmp_path)
    judge = {"ai_support": {"endpoint_type": "openai",
                            "ai_config": {"model": "m", "api_key": "sk-secret"}}}
    exp = manager.run("d", [{"name": "context_relevance", "params": {
        "config": judge, "question_key": "q"}}], outputs_map={})
    assert exp.evaluators[0]["params"] == {"question_key": "q"}
    on_disk = open(next(tmp_path.rglob(f"{exp.id}.json"))).read()
    assert "sk-secret" not in on_disk


def test_keys_that_name_a_secret_are_left_out_at_any_depth():
    from potato.experiments.runner import _storable_params
    assert _storable_params({"x": 1, "api_key": "s", "nested": {"auth_token": "t", "y": 2},
                             "Password": "p", "apikey": "k", "client_secret": "c"}) \
        == {"x": 1, "nested": {"y": 2}}
    # Settings that only contain the word are kept.
    kept = {"max_tokens": 200, "max_output_tokens": 50, "maxNewTokens": 64,
            "tokenizer": "cl100k", "token_budget": 9, "key": "k", "question_key": "q",
            "context_key": "c"}
    assert _storable_params(kept) == kept


@pytest.mark.parametrize("name", [
    "secret_key", "aws_secret_access_key", "access_key", "private_key", "credentials",
    "authorization", "passwd", "api-key", "x-api-key", "authToken", "Bearer", "API_KEY"])
def test_every_common_secret_name_is_dropped(name):
    from potato.experiments.runner import _storable_params
    assert _storable_params({name: "s3cr3t", "x": 1}) == {"x": 1}


def test_settings_that_are_not_json_make_rescore_ask_for_evaluators(tmp_path):
    from potato.experiments.runner import run_experiment
    exp = run_experiment(_Store(_examples()), "d", [{"name": "embedding_similarity",
                         "params": {"embed_fn": lambda t: [1.0, float(len(t))]}}],
                         experiment_id="e1")
    assert exp.evaluators[0]["params_stored"] is False
    manager = _manager(tmp_path)
    manager.experiments.save(exp)
    with pytest.raises(ValueError, match="name the evaluators to run"):
        manager.rescore("e1")


def test_a_set_hashes_the_same_in_every_process():
    import subprocess
    import sys
    code = ("from potato.evaluators.base import params_hash;"
            "print(params_hash({'labels': {'refund', 'billing', 'shipping', 'other'}}))")
    hashes = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                             env={**__import__("os").environ, "PYTHONHASHSEED": str(seed)},
                             check=True).stdout.strip() for seed in (1, 2, 3, 4)}
    assert len(hashes) == 1


def test_different_patterns_and_functions_hash_apart():
    import re
    from potato.evaluators.base import params_hash
    assert params_hash({"p": re.compile("a+")}) != params_hash({"p": re.compile("b+")})
    assert params_hash({"p": re.compile("a+")}) == params_hash({"p": re.compile("a+")})
    assert params_hash({"f": lambda t: len(t)}) != params_hash({"f": lambda t: t.upper()})


def test_judge_masking_is_part_of_the_judge_record():
    base = {"ai_support": {"endpoint_type": "openai", "ai_config": {"model": "m"}}}
    masked = {**base, "evaluators": {"pii_redaction": {"enabled": True,
                                                       "categories": ["phone", "email"]}}}
    plain = build_evaluator("context_relevance", {}, config=base).provenance()["judge"]
    hidden = build_evaluator("context_relevance", {}, config=masked).provenance()["judge"]
    assert plain["masking"] is None and hidden["masking"] == ["email", "phone"]
    local = {"ai_support": {"endpoint_type": "ollama", "ai_config": {"model": "m"}},
             "evaluators": masked["evaluators"]}
    assert build_evaluator("context_relevance", {}, config=local).provenance()["judge"][
        "masking"] is None

    a = _experiment("new", judge={"provider": "openai", "model": "m1",
                                  "masking": ["email", "phone"]})
    assert a.differences(_experiment("base")) == [
        "relevance: judge openai/m1 (masked: email, phone) (baseline openai/m1)"]
