"""Unit tests for cost/latency analytics + regression alerts (D9)."""

import pytest

from potato.server_utils import eval_analytics as an


class TestExtractMetrics:
    def test_nested_usage_and_latency(self):
        m = an.extract_metrics({"model": "gpt-4o", "latency_ms": 1200,
                                "usage": {"prompt_tokens": 100, "completion_tokens": 50}})
        assert m.model == "gpt-4o"
        assert m.prompt_tokens == 100 and m.completion_tokens == 50
        assert m.total_tokens == 150  # derived when total absent
        assert m.latency_ms == 1200

    def test_metadata_table_fallback(self):
        m = an.extract_metrics({"metadata_table": [
            {"Property": "Total Tokens", "Value": "320"},
            {"Property": "Model", "Value": "claude"}]})
        assert m.total_tokens == 320 and m.model == "claude"

    def test_cost_from_pricing(self):
        m = an.extract_metrics(
            {"model": "gpt-4o", "usage": {"prompt_tokens": 1000, "completion_tokens": 1000}},
            pricing={"gpt-4o": {"in": 2.5, "out": 10.0}})
        assert m.cost == pytest.approx(2.5 + 10.0)  # 1k in @2.5 + 1k out @10

    def test_explicit_cost_wins(self):
        m = an.extract_metrics({"model": "x", "cost": 0.42,
                                "usage": {"prompt_tokens": 100}},
                               pricing={"x": {"in": 99, "out": 99}})
        assert m.cost == 0.42

    def test_error_status(self):
        assert an.extract_metrics({"status": "error"}).is_error is True
        assert an.extract_metrics({"status": "success"}).is_error is False
        assert an.extract_metrics({"outcome": "failed"}).is_error is True


class TestComputeAnalytics:
    def _items(self):
        return [
            {"model": "a", "latency_ms": 100, "usage": {"total_tokens": 10}, "status": "ok"},
            {"model": "a", "latency_ms": 300, "usage": {"total_tokens": 20}, "status": "error"},
            {"model": "b", "latency_ms": 200, "usage": {"total_tokens": 30}, "status": "ok"},
        ]

    def test_totals_and_error_rate(self):
        a = an.compute_analytics(self._items())
        assert a["count"] == 3
        assert a["total_tokens"] == 60
        assert a["error_rate"] == pytest.approx(1 / 3, abs=1e-4)
        assert a["errors"] == 1

    def test_latency_percentiles(self):
        a = an.compute_analytics(self._items())
        assert a["avg_latency_ms"] == 200.0
        assert a["p50_latency_ms"] == 200.0
        assert a["p95_latency_ms"] is not None

    def test_per_model_breakdown(self):
        a = an.compute_analytics(self._items())
        assert a["per_model"]["a"]["count"] == 2
        assert a["per_model"]["a"]["errors"] == 1
        assert a["per_model"]["b"]["total_tokens"] == 30

    def test_empty(self):
        a = an.compute_analytics([])
        assert a["count"] == 0 and a["error_rate"] == 0.0


class TestRegressions:
    def test_cost_spike_flagged(self):
        base = {"count": 100, "total_cost": 10.0, "avg_latency_ms": 500, "error_rate": 0.0}
        recent = {"count": 100, "total_cost": 20.0, "avg_latency_ms": 500, "error_rate": 0.0}
        alerts = an.detect_regressions(recent, base)
        assert any(a["metric"] == "cost_per_trace" for a in alerts)
        assert alerts[0]["severity"] == "high"  # +100%

    def test_latency_regression_flagged(self):
        base = {"count": 50, "total_cost": 1.0, "avg_latency_ms": 400, "error_rate": 0.0}
        recent = {"count": 50, "total_cost": 1.0, "avg_latency_ms": 600, "error_rate": 0.0}
        alerts = an.detect_regressions(recent, base)
        assert any(a["metric"] == "avg_latency_ms" for a in alerts)

    def test_error_rate_regression_flagged(self):
        base = {"count": 100, "total_cost": 1.0, "avg_latency_ms": 100, "error_rate": 0.01}
        recent = {"count": 100, "total_cost": 1.0, "avg_latency_ms": 100, "error_rate": 0.20}
        alerts = an.detect_regressions(recent, base)
        assert any(a["metric"] == "error_rate" and a["severity"] == "high" for a in alerts)

    def test_no_regression_when_stable(self):
        base = {"count": 100, "total_cost": 10.0, "avg_latency_ms": 500, "error_rate": 0.02}
        recent = {"count": 100, "total_cost": 10.5, "avg_latency_ms": 520, "error_rate": 0.02}
        assert an.detect_regressions(recent, base) == []


class TestCostPerTraceWithUnknownCosts:
    """A trace without a known cost used to count as $0 in the cost alert."""

    @staticmethod
    def _alert(baseline, recent):
        alerts = an.detect_regressions(an.compute_analytics(recent), an.compute_analytics(baseline))
        return next((a for a in alerts if a["metric"] == "cost_per_trace"), None)

    @staticmethod
    def _traces(known, cost, unknown=0):
        return [{"cost": cost}] * known + [{"usage": {"total_tokens": 900}}] * unknown

    def test_doubled_cost_is_flagged_when_half_of_the_recent_costs_are_unknown(self):
        alert = self._alert(self._traces(100, 0.10), self._traces(50, 0.20, unknown=50))
        assert alert["severity"] == "high"
        assert alert["baseline"] == pytest.approx(0.10)
        assert alert["recent"] == pytest.approx(0.20)
        assert alert["message"] == "Cost per trace up 100%"

    def test_same_cost_is_not_flagged_when_half_of_the_older_costs_are_unknown(self):
        assert self._alert(self._traces(50, 0.10, unknown=50), self._traces(100, 0.10)) is None

    def test_a_recorded_cost_of_zero_still_counts(self):
        baseline = self._traces(100, 0.10)
        # 50 x $0.20 and 50 recorded at $0: the average did not change.
        assert self._alert(baseline, self._traces(50, 0.20) + self._traces(50, 0)) is None

    def test_no_alert_when_no_cost_is_known(self):
        known, unknown = self._traces(10, 0.10), self._traces(0, 0, unknown=10)
        assert self._alert(known, unknown) is None
        assert self._alert(unknown, known) is None

    def test_number_of_known_costs_is_reported(self):
        a = an.compute_analytics(self._traces(3, 0.10, unknown=2))
        assert (a["count"], a["cost_count"]) == (5, 3)


class TestCoverageCounts:
    """How many traces a figure rests on is reported next to it."""

    def test_per_model_counts_known_costs_and_keeps_a_recorded_zero(self):
        a = an.compute_analytics([{"model": "m", "cost": 0}, {"model": "m", "cost": 0},
                                  {"model": "m", "usage": {"total_tokens": 9}},
                                  {"model": "free"}])
        assert (a["per_model"]["m"]["cost_count"], a["per_model"]["m"]["count"]) == (2, 3)
        assert a["per_model"]["m"]["cost"] == 0.0
        assert a["per_model"]["free"]["cost_count"] == 0

    def test_cost_alert_reports_how_many_traces_were_priced(self):
        baseline = an.compute_analytics([{"cost": 0.10}] * 100)
        recent = an.compute_analytics([{"cost": 0.20}] + [{"usage": {"total_tokens": 5}}] * 99)
        (alert,) = an.detect_regressions(recent, baseline)
        assert alert["metric"] == "cost_per_trace"
        assert (alert["recent_cost_count"], alert["recent_count"]) == (1, 100)
        assert (alert["baseline_cost_count"], alert["baseline_count"]) == (100, 100)

    def test_every_alert_reports_trace_counts(self):
        baseline = an.compute_analytics([{"status": "success", "latency_ms": 100}] * 8)
        recent = an.compute_analytics([{"status": "error", "latency_ms": 300}] * 2)
        alerts = an.detect_regressions(recent, baseline)
        assert {a["metric"] for a in alerts} == {"error_rate", "avg_latency_ms"}
        assert all((a["baseline_count"], a["recent_count"]) == (8, 2) for a in alerts)
        assert all("recent_cost_count" not in a for a in alerts)
