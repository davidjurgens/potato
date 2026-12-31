"""/admin/eval/analytics over traces sent the two documented ways.

An OpenTelemetry SDK posts protobuf to ``/api/traces/otel/v1/traces``, and the
tracing SDK posts run trees to ``/api/traces/webhook``.
"""

import pytest
import requests

from potato_trace.run_tree import Run, build_payload
from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
from tests.server.test_otel_ingest_wire_formats import _protobuf  # noqa: E402
from tests.unit.test_trace_analytics_sources import _span  # noqa: E402

KEY = "trace-key"


@pytest.fixture(scope="class", autouse=True)
def flask_server(request):
    schemes = [{"annotation_type": "radio", "name": "ok",
                "description": "ok?", "labels": ["yes", "no"]}]
    extra = {
        "datasets": {"enabled": True, "storage": "file"},
        "trace_ingestion": {"enabled": True, "api_key": KEY, "notify_annotators": False},
        "analytics": {"pricing": {"gpt-4o": {"in": 0.0025, "out": 0.01}}},
    }
    with TestConfigManager("trace_analytics", schemes, additional_config=extra,
                           admin_api_key="test-admin-api-key") as cfg:
        server = FlaskTestServer(port=9974, config_file=cfg.config_path)
        if not server.start():
            pytest.fail("Failed to start server")
        request.cls.server = server
        yield server
        server.stop()


class TestAnalyticsOverIngestedTraces:
    def _send_otel(self, n, code):
        span = _span("0000000000000001", end=4.2, code=code, gen_ai__request__model="gpt-4o",
                     gen_ai__usage__input_tokens=8000, gen_ai__usage__output_tokens=1000)
        span["traceId"] = f"{n:032x}"
        body = _protobuf({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]})
        r = requests.post(f"{self.server.base_url}/api/traces/otel/v1/traces", data=body,
                          headers={"Content-Type": "application/x-protobuf", "X-API-Key": KEY})
        assert r.status_code == 200, r.text

    def _send_sdk(self, status):
        run = Run("agent", "llm", status=status, latency=4.2, extra={
            "model": "gpt-4o", "prompt_tokens": 8000, "completion_tokens": 1000})
        r = requests.post(f"{self.server.base_url}/api/traces/webhook",
                          json=build_payload([run], run.id, "p"), headers={"X-API-Key": KEY})
        assert r.status_code in (200, 201), r.text

    def test_cost_latency_errors_and_alert(self):
        for n in range(1, 5):
            self._send_otel(n, code=1)
            self._send_sdk("success")
        self._send_otel(5, code=2)
        self._send_sdk("error")

        r = requests.get(f"{self.server.base_url}/admin/eval/analytics?recent=2",
                         headers={"X-API-Key": self.server.admin_api_key})
        assert r.status_code == 200, r.text
        data = r.json()
        shown = data["analytics"]
        assert shown["count"] == 10
        assert shown["total_tokens"] == 90_000
        assert shown["total_cost"] == pytest.approx(0.30)
        assert shown["avg_latency_ms"] == 4200
        assert (shown["errors"], shown["error_rate"]) == (2, 0.2)
        assert list(shown["per_model"]) == ["gpt-4o"]
        assert [(a["metric"], a["baseline"], a["recent"]) for a in data["alerts"]] == [
            ("error_rate", 0.0, 1.0)]
