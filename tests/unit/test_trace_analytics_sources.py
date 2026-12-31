"""Trace analytics reads what the ingestion routes store.

The analytics were tested on hand-made records. These tests start from what the
OpenTelemetry endpoint and the tracing SDK receive, so a field one side writes
and the other does not read shows up here.
"""

import pytest

from potato.server_utils.eval_analytics import (
    compute_analytics, detect_regressions, extract_metrics,
)
from potato.trace_converter.converters.otel_converter import OTELConverter
from potato.trace_ingestion.webhook_receiver import WebhookReceiver
from potato_trace.run_tree import Run, build_payload

PRICING = {"gpt-4o": {"in": 0.0025, "out": 0.01}}
NS = 1_700_000_000_000_000_000


def _span(span_id, parent="", start=0.0, end=1.0, code=None, **attributes):
    span = {
        "traceId": "t", "spanId": span_id, "parentSpanId": parent, "name": span_id,
        "startTimeUnixNano": str(NS + int(start * 1e9)),
        "endTimeUnixNano": str(NS + int(end * 1e9)),
        "attributes": [
            {"key": k.replace("__", "."),
             "value": {"stringValue": v} if isinstance(v, str) else {"intValue": str(v)}}
            for k, v in attributes.items()],
    }
    if code is not None:
        span["status"] = {"code": code}
    return span


def _otel(*spans):
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}
    return OTELConverter().convert(payload)[0].to_dict()


def _agent_trace(code=1, step_code=1):
    """An agent run of 4.2 s: two model calls, 8,000 tokens in and 1,000 out."""
    return _otel(
        _span("agent", end=4.2, code=code,
              gen_ai__usage__input_tokens=8000, gen_ai__usage__output_tokens=1000),
        _span("chat-1", "agent", 0, 1, 1, gen_ai__request__model="gpt-4o",
              gen_ai__usage__input_tokens=3000, gen_ai__usage__output_tokens=400),
        _span("tool", "agent", 1, 2, step_code, tool__name="search"),
        _span("chat-2", "agent", 2, 4, 1, gen_ai__request__model="gpt-4o",
              gen_ai__usage__input_tokens=5000, gen_ai__usage__output_tokens=600),
    )


def _sdk(*runs):
    payload = build_payload(list(runs), runs[0].id, "p")
    return WebhookReceiver(api_key="k").process_webhook(payload)


def _sdk_trace(status="success", step_status="success"):
    """The same run through the tracing SDK."""
    root = Run("agent", status=status, latency=4.2,
               extra={"prompt_tokens": 8000, "completion_tokens": 1000})
    return _sdk(
        root,
        Run("a", "llm", parent_run_id=root.id, status="success", latency=1.0,
            extra={"model": "gpt-4o", "prompt_tokens": 3000, "completion_tokens": 400}),
        Run("s", "tool", parent_run_id=root.id, status=step_status, latency=1.0),
        Run("b", "llm", parent_run_id=root.id, status="success", latency=2.0,
            extra={"model": "gpt-4o", "prompt_tokens": 5000, "completion_tokens": 600}),
    )


class TestBothRoutes:
    @pytest.mark.parametrize("trace", [_agent_trace, _sdk_trace])
    def test_a_trace_carries_every_metric(self, trace):
        m = extract_metrics(trace(), pricing=PRICING)
        assert m.model == "gpt-4o"
        assert (m.prompt_tokens, m.completion_tokens, m.total_tokens) == (8000, 1000, 9000)
        assert m.latency_ms == 4200
        assert m.cost == pytest.approx(0.03)
        assert m.is_error is False

    @pytest.mark.parametrize("ok, failed", [
        (_agent_trace(), _agent_trace(code=2)),
        (_sdk_trace(), _sdk_trace(status="error")),
    ])
    def test_a_run_of_failures_raises_an_alert(self, ok, failed):
        before, recent = [ok] * 90, [failed] * 10
        overall = compute_analytics(before + recent, pricing=PRICING)
        assert overall["total_cost"] == pytest.approx(3.0)
        assert overall["error_rate"] == 0.1
        assert overall["avg_latency_ms"] == 4200
        alerts = detect_regressions(compute_analytics(recent), compute_analytics(before))
        assert [(a["metric"], a["recent"]) for a in alerts] == [("error_rate", 1.0)]

    @pytest.mark.parametrize("trace", [
        _agent_trace(step_code=2), _sdk_trace(step_status="error")])
    def test_a_step_the_agent_recovered_from_is_not_a_failed_trace(self, trace):
        assert extract_metrics(trace).is_error is False


class TestOpenTelemetry:
    @pytest.mark.parametrize("code, is_error", [
        (2, True), ("STATUS_CODE_ERROR", True),
        (1, False), ("STATUS_CODE_OK", False), (0, False), (None, False)])
    def test_status_codes_from_json_and_protobuf(self, code, is_error):
        assert extract_metrics(_otel(_span("agent", code=code))).is_error is is_error

    def test_a_total_alone_has_no_cost(self):
        trace = _otel(_span("chat", llm__model_name="gpt-4o", llm__token_count__total=9000))
        m = extract_metrics(trace, pricing=PRICING)
        assert m.total_tokens == 9000
        assert m.cost is None

    def test_one_call_without_a_split_leaves_the_cost_unknown(self):
        # Pricing only the call that has a split would show too low a cost.
        trace = _otel(
            _span("agent"),
            _span("a", "agent", gen_ai__request__model="gpt-4o",
                  gen_ai__usage__input_tokens=1000, gen_ai__usage__output_tokens=100),
            _span("b", "agent", llm__token_count__total=9000))
        m = extract_metrics(trace, pricing=PRICING)
        assert m.total_tokens == 10100
        assert m.cost is None


class TestTracingSdk:
    def test_token_names_the_otel_exporter_sends(self):
        m = extract_metrics(_sdk(Run("chat", "llm", status="success", extra={
            "gen_ai.usage.input_tokens": 1000, "gen_ai.usage.output_tokens": 100,
            "gen_ai.request.model": "gpt-4o"})), pricing=PRICING)
        assert m.cost == pytest.approx(0.0035)

    def test_token_counts_on_the_run_itself(self):
        trace = WebhookReceiver(api_key="k").process_webhook({"runs": [{
            "id": "r", "run_type": "llm", "name": "chat", "status": "success",
            "prompt_tokens": 1000, "completion_tokens": 100}]})
        assert trace["usage"] == {"total_tokens": 1100, "llm_calls": 1,
                                  "input_tokens": 1000, "output_tokens": 100}

    def test_a_total_alone_has_no_cost(self):
        m = extract_metrics(_sdk(Run("chat", "llm", status="success", extra={
            "total_tokens": 9000, "model": "gpt-4o"})), pricing=PRICING)
        assert m.total_tokens == 9000
        assert m.cost is None

    def test_a_trace_without_measures_gains_no_fields(self):
        trace = WebhookReceiver(api_key="k").process_webhook(
            {"runs": [{"id": "r", "run_type": "chain", "name": "agent"}]})
        assert not {"usage", "model", "status"} & set(trace)

    def test_runs_that_name_each_other_as_parent(self):
        trace = WebhookReceiver(api_key="k").process_webhook({"runs": [
            {"id": "a", "parent_run_id": "b", "run_type": "llm", "total_tokens": 5},
            {"id": "b", "parent_run_id": "a", "run_type": "llm", "total_tokens": 7}]})
        assert trace is not None


def test_a_priced_model_without_token_counts_has_no_cost():
    assert extract_metrics({"model": "gpt-4o"}, pricing=PRICING).cost is None


def test_an_input_only_record_is_still_priced():
    m = extract_metrics({"model": "gpt-4o", "usage": {"input_tokens": 1000}}, pricing=PRICING)
    assert m.cost == pytest.approx(0.0025)
