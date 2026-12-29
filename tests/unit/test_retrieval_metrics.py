"""
What an agent retrieved is recorded on its trace and scored from there.

Before, a LangSmith retriever run kept only an (empty) output string and the
OTel converter did not read OpenInference retrieval attributes, so retrieved
documents never reached a trace. The RAG metrics read their context from the
test case, which is what the agent was meant to see, not what it saw.
"""

import pytest

from potato.evaluators import build_evaluator
from potato.trace_converter.converters.otel_converter import OTELConverter
from potato.trace_converter.retrieval import retrieval_sets


def _rset(ids, ranked=True, status="available", kind="document", stage="retrieved"):
    return {"kind": kind, "stage": stage, "ranked": ranked, "status": status, "query": "",
            "run_id": "", "items": [{"id": i, "content": f"text of {i}"} for i in ids]}


def _trace(*sets):
    return {"conversation": [{"speaker": "Agent", "text": "answer"}], "retrieval": list(sets)}


# ----- conversion ---------------------------------------------------------------

def _retriever_span(**attrs):
    return {"trace_id": "T", "span_id": "r1", "parent_span_id": None, "name": "retrieve",
            "attributes": {"openinference.span.kind": "RETRIEVER", **attrs}}


def test_openinference_documents_become_a_retrieval_set_and_one_turn():
    trace = OTELConverter().convert([_retriever_span(**{
        "input.value": "warranty X200",
        "retrieval.documents.0.document.id": "doc-warranty",
        "retrieval.documents.0.document.content": "24 months",
        "retrieval.documents.0.document.score": 0.9,
        "retrieval.documents.1.document.id": "doc-faq",
        "retrieval.documents.1.document.content": "FAQ",
        "output.value": '{"documents": "a JSON blob that used to become a turn"}',
    })])[0]
    rset = trace.extra_fields["retrieval"][0]
    assert [i["id"] for i in rset["items"]] == ["doc-warranty", "doc-faq"]
    assert rset["items"][0]["score"] == 0.9 and rset["query"] == "warranty X200"
    assert rset["ranked"] and rset["status"] == "available" and rset["run_id"] == "r1"
    assert [t["speaker"] for t in trace.conversation] == ["Retrieval"]
    assert trace.conversation[0]["retrieval_index"] == 0
    assert "doc-warranty, doc-faq" in trace.conversation[0]["text"]


@pytest.mark.parametrize("documents", [[], "[]"])
def test_an_explicit_empty_retrieval_is_scored(documents):
    trace = OTELConverter().convert([_retriever_span(**{"retrieval.documents": documents})])[0]
    rset = trace.extra_fields["retrieval"][0]
    assert rset["status"] == "available" and rset["items"] == []
    result = build_evaluator("set_recall").evaluate(
        outputs=trace.extra_fields, reference_outputs={"relevant_ids": ["doc-warranty"]})
    assert result.score == 0.0


def test_a_retriever_span_without_documents_is_unavailable_not_empty():
    trace = OTELConverter().convert([_retriever_span(**{"input.value": "q"})])[0]
    assert trace.extra_fields["retrieval"][0]["status"] == "unavailable"


def test_langsmith_retriever_runs_keep_their_documents():
    from potato.trace_ingestion.webhook_receiver import WebhookReceiver
    trace = WebhookReceiver(allow_unauthenticated=True)._normalize_langsmith({"runs": [
        {"id": "root", "run_type": "chain", "name": "qa", "inputs": {"input": "q"},
         "outputs": {"output": "24 months"}},
        {"id": "ret", "run_type": "retriever", "inputs": {"query": "X200 warranty"},
         "outputs": {"documents": [
             {"page_content": "The X200 has a 24-month warranty.",
              "metadata": {"id": "doc-warranty", "score": 0.8}},
             {"page_content": "Returns within 30 days.", "metadata": {"source": "returns.md"}},
         ]}},
    ]})
    rset = trace["retrieval"][0]
    assert [i["id"] for i in rset["items"]] == ["doc-warranty", "returns.md"]
    assert rset["query"] == "X200 warranty"
    assert trace["steps"][1]["retrieval_index"] == 0
    assert trace["steps"][1]["observation"].startswith("Retrieved 2 document(s)")
    assert retrieval_sets(trace) == trace["retrieval"]


def test_retrieved_item_ids_survive_masking():
    from potato.labeling_engine.governance.redact import redact_value
    masked, _ = redact_value(_trace(_rset(["4111111111111111"])))
    assert masked["retrieval"][0]["items"][0]["id"] == "4111111111111111"


# ----- label-based metrics ----------------------------------------------------------

REF = {"relevant_ids": ["d2", "d9"]}


@pytest.mark.parametrize("name,expected", [
    ("set_precision", 1 / 3),
    ("set_recall", 1 / 2),
    # Binary nDCG@10: dcg = 1/log2(3); ideal = 1/log2(2) + 1/log2(3).
    ("ndcg_at_k", (1 / 1.5849625) / (1 + 1 / 1.5849625)),
    ("mrr", 0.5),
])
def test_values_on_a_small_ranking(name, expected):
    result = build_evaluator(name).evaluate(outputs=_trace(_rset(["d1", "d2", "d3"])),
                                            reference_outputs=REF)
    assert result.score == pytest.approx(expected, rel=1e-6)


def test_graded_relevance_counts_in_ndcg():
    graded = {"relevance": {"d1": 1, "d2": 3}}
    best = build_evaluator("ndcg_at_k").evaluate(outputs=_trace(_rset(["d2", "d1"])),
                                                 reference_outputs=graded)
    worse = build_evaluator("ndcg_at_k").evaluate(outputs=_trace(_rset(["d1", "d2"])),
                                                  reference_outputs=graded)
    assert best.score == pytest.approx(1.0) and worse.score < 1.0


@pytest.mark.parametrize("outputs,reference,reason", [
    (_trace(_rset(["d1"])), None, "no relevance labels"),
    ({"conversation": []}, REF, "no retrieval in the trace"),
    (_trace(_rset([], status="unavailable")), REF, "results were not recorded"),
])
def test_what_cannot_be_scored_is_none_with_a_reason(outputs, reference, reason):
    for name in ("set_precision", "set_recall", "ndcg_at_k", "mrr"):
        result = build_evaluator(name).evaluate(outputs=outputs, reference_outputs=reference)
        assert result.score is None and reason in result.comment


def test_rank_metrics_skip_an_unranked_set():
    outputs = _trace(_rset(["d2"], ranked=False))
    assert build_evaluator("ndcg_at_k").evaluate(outputs=outputs, reference_outputs=REF).score is None
    assert build_evaluator("set_recall").evaluate(outputs=outputs, reference_outputs=REF).score == 0.5


def test_nothing_retrieved_is_right_only_when_nothing_is_relevant():
    empty = _trace(_rset([]))
    precision = build_evaluator("set_precision")
    assert precision.evaluate(outputs=empty, reference_outputs={"relevant_ids": []}).score == 1.0
    assert precision.evaluate(outputs=empty, reference_outputs=REF).score == 0.0
    assert build_evaluator("set_recall").evaluate(
        outputs=empty, reference_outputs={"relevant_ids": []}).score is None


def test_several_searches_union_for_sets_and_average_for_ranks():
    outputs = _trace(_rset(["d2"]), _rset(["d1", "d9"]))
    assert build_evaluator("set_recall").evaluate(outputs=outputs, reference_outputs=REF).score == 1.0
    assert build_evaluator("mrr").evaluate(outputs=outputs, reference_outputs=REF).score == \
        pytest.approx((1.0 + 0.5) / 2)


def test_kind_and_stage_select_the_sets():
    outputs = _trace(_rset(["d2"], stage="retrieved"), _rset(["d1"], stage="selected"))
    selected = build_evaluator("set_precision", {"stage": "selected"})
    assert selected.evaluate(outputs=outputs, reference_outputs=REF).score == 0.0
    snippets = build_evaluator("set_precision", {"kind": "snippet"})
    assert "kind or stage" in snippets.evaluate(outputs=outputs, reference_outputs=REF).comment


def test_a_plain_list_of_ids_is_one_ranking():
    assert build_evaluator("mrr").evaluate(outputs=["d1", "d9"], reference_outputs=REF).score == 0.5


# ----- RAG metrics read what was retrieved ------------------------------------------

class _Recorder:
    def __init__(self, reply):
        self.reply, self.prompts, self.model = reply, [], "m"

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        return self.reply(prompt) if callable(self.reply) else self.reply


def test_the_retrieved_context_is_used_over_the_test_case():
    from potato.evaluators.rag_triad import ContextRelevanceEvaluator
    endpoint = _Recorder({"score": 1.0, "reasoning": "ok"})
    result = ContextRelevanceEvaluator(endpoint=endpoint).evaluate(
        outputs=_trace(_rset(["d1"])),
        inputs={"question": "q", "context": "the context the test case planned"})
    assert "text of d1" in endpoint.prompts[0]
    assert "the test case planned" not in endpoint.prompts[0]
    assert result.metadata["context_source"] == "trajectory"


@pytest.mark.parametrize("kwargs,source", [
    ({"inputs": {"question": "q", "context": "planned"}}, "test_case"),
    ({"inputs": {"question": "q"}, "context": "given"}, "argument"),
])
def test_the_context_source_is_recorded(kwargs, source):
    from potato.evaluators.rag_triad import ContextRelevanceEvaluator
    result = ContextRelevanceEvaluator(endpoint=_Recorder({"score": 1.0})).evaluate(
        outputs="answer", **kwargs)
    assert result.metadata["context_source"] == source


def test_the_answer_of_a_trace_is_its_last_agent_turn():
    from potato.evaluators.rag_triad import AnswerRelevanceEvaluator
    endpoint = _Recorder({"score": 1.0})
    AnswerRelevanceEvaluator(endpoint=endpoint).evaluate(
        outputs={"conversation": [{"speaker": "Agent", "text": "first"},
                                  {"speaker": "User", "text": "more?"},
                                  {"speaker": "Agent", "text": "Paris is the capital."}]},
        inputs={"question": "q"})
    assert "Paris is the capital." in endpoint.prompts[0]
    assert "first" not in endpoint.prompts[0].split("Answer:")[1]


# ----- label-free metrics -----------------------------------------------------------

def test_contextual_precision_rewards_relevant_items_ranked_first():
    from potato.evaluators.rag_triad import ContextualPrecisionEvaluator
    relevant = {"d1", "d3"}

    def judge(prompt):
        item = prompt.split("Retrieved item [")[1].split("]")[0]
        return {"relevant": item in relevant, "reasoning": ""}

    endpoint = _Recorder(judge)
    result = ContextualPrecisionEvaluator(endpoint=endpoint).evaluate(
        outputs=_trace(_rset(["d1", "d2", "d3"])), reference_outputs={"output": "x"},
        inputs={"question": "q"})
    assert result.score == pytest.approx((1 / 1 + 2 / 3) / 2)
    assert len(endpoint.prompts) == 3
    assert [v["relevant"] for v in result.metadata["verdicts"]] == [True, False, True]


def test_contextual_recall_counts_supported_claims():
    from potato.evaluators.rag_triad import ContextualRecallEvaluator

    def judge(prompt):
        return {"supported": "Paris" in prompt.split("Claim:")[1], "reasoning": ""}

    result = ContextualRecallEvaluator(endpoint=_Recorder(judge)).evaluate(
        outputs=_trace(_rset(["d1"])),
        reference_outputs={"claims": ["Paris is the capital", "It has 2M people"]})
    assert result.score == 0.5 and result.value == "1/2"


def test_an_empty_retrieval_supports_no_claim_without_asking():
    from potato.evaluators.rag_triad import ContextualRecallEvaluator
    endpoint = _Recorder({"supported": True})
    result = ContextualRecallEvaluator(endpoint=endpoint).evaluate(
        outputs=_trace(_rset([])), reference_outputs={"claims": ["a", "b"]})
    assert result.score == 0.0 and endpoint.prompts == []


def test_label_free_metrics_need_a_retrieval():
    from potato.evaluators.rag_triad import (
        ContextualPrecisionEvaluator, ContextualRecallEvaluator,
    )
    endpoint = _Recorder({"relevant": True, "supported": True})
    for ev in (ContextualPrecisionEvaluator(endpoint=endpoint),
               ContextualRecallEvaluator(endpoint=endpoint)):
        result = ev.evaluate(outputs={"conversation": []}, reference_outputs={"output": "x"})
        assert result.score is None
    assert endpoint.prompts == []


# ----- found in review ---------------------------------------------------------------

def test_chunks_of_one_document_count_once_in_ndcg():
    # Three chunks of one PDF share its id (the source fallback).
    chunks = _trace(_rset(["manual.pdf", "manual.pdf", "manual.pdf"]))
    result = build_evaluator("ndcg_at_k").evaluate(
        outputs=chunks, reference_outputs={"relevant_ids": ["manual.pdf"]})
    assert result.score == pytest.approx(1.0)


def test_chunks_of_one_document_are_judged_once():
    from potato.evaluators.rag_triad import ContextualPrecisionEvaluator
    endpoint = _Recorder({"relevant": True, "reasoning": ""})
    result = ContextualPrecisionEvaluator(endpoint=endpoint).evaluate(
        outputs=_trace(_rset(["a.pdf", "a.pdf", "b.pdf"])), reference_outputs={"output": "x"})
    assert len(endpoint.prompts) == 2 and result.score == 1.0


def test_contextual_precision_judges_at_most_k_items():
    from potato.evaluators.rag_triad import ContextualPrecisionEvaluator
    endpoint = _Recorder({"relevant": True, "reasoning": ""})
    result = ContextualPrecisionEvaluator(endpoint=endpoint, k=3).evaluate(
        outputs=_trace(_rset([f"d{i}" for i in range(50)])), reference_outputs={"output": "x"})
    assert len(endpoint.prompts) == 3 and result.metadata["k"] == 3


def test_a_zero_id_is_kept():
    from potato.trace_converter.retrieval import items_from_langchain
    items = items_from_langchain([{"page_content": "x", "id": 0,
                                   "metadata": {"source": "file.md"}}])
    assert items[0]["id"] == "0"


def test_only_retrieved_item_ids_are_exempt_from_masking():
    from potato.labeling_engine.governance.redact import redact_value
    masked, _ = redact_value({
        "retrieval": [{"items": [{"id": "4111111111111111"}]}],
        "steps": [{"retrieval": {"items": [{"id": "5555555555554444"}]}}],
        "order": {"items": [{"id": "jane.doe@example.com"}]},
        "cart": [{"items": [{"id": "555-123-4567"}]}],
    })
    assert masked["retrieval"][0]["items"][0]["id"] == "4111111111111111"
    assert masked["steps"][0]["retrieval"]["items"][0]["id"] == "5555555555554444"
    assert masked["order"]["items"][0]["id"] == "[EMAIL]"
    assert masked["cart"][0]["items"][0]["id"] == "[PHONE]"


def test_a_dataset_context_that_was_not_used_is_flagged():
    from potato.evaluators.rag_triad import ContextRelevanceEvaluator
    endpoint = _Recorder({"score": 1.0})
    differs = ContextRelevanceEvaluator(endpoint=endpoint).evaluate(
        outputs=_trace(_rset(["d1"])), inputs={"question": "q", "context": "planned"})
    assert differs.metadata["context_source"] == "trajectory"
    assert differs.metadata["test_case_context_ignored"] is True
    same = ContextRelevanceEvaluator(endpoint=endpoint).evaluate(
        outputs=_trace(_rset(["d1"])), inputs={"question": "q", "context": "[d1] text of d1"})
    assert "test_case_context_ignored" not in same.metadata
