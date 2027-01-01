"""/admin/eval/analytics says what its figures cover: the cap, the priced traces,
and whether ``?recent=N`` left a baseline to compare against."""

import pytest
import requests

from potato.eval_datasets import eval_admin
from potato_trace.run_tree import Run, build_payload
from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

KEY = "trace-key"
CAP = 5


@pytest.fixture(scope="class", autouse=True)
def flask_server(request):
    schemes = [{"annotation_type": "radio", "name": "ok",
                "description": "ok?", "labels": ["yes", "no"]}]
    extra = {
        "datasets": {"enabled": True, "storage": "file"},
        "trace_ingestion": {"enabled": True, "api_key": KEY, "notify_annotators": False},
        "analytics": {"pricing": {"gpt-4o": {"in": 0.0025, "out": 0.01},
                                  "free-model": {"in": 0.0, "out": 0.0}}},
    }
    saved = eval_admin._ANALYTICS_CAP
    eval_admin._ANALYTICS_CAP = CAP  # the server runs in this process
    try:
        with TestConfigManager("trace_analytics_window", schemes, additional_config=extra,
                               admin_api_key="test-admin-api-key") as cfg:
            server = FlaskTestServer(port=9976, config_file=cfg.config_path)
            if not server.start():
                pytest.fail("Failed to start server")
            request.cls.server = server
            try:
                _send(server, "gpt-4o")        # oldest two fall outside the cap
                _send(server, "gpt-4o")
                _send(server, "gpt-4o")        # $0.03 each
                _send(server, "gpt-4o")
                _send(server, "free-model")    # recorded $0
                _send(server, "mystery")       # no price
                _send(server, "mystery")
                yield server
            finally:
                server.stop()
    finally:
        eval_admin._ANALYTICS_CAP = saved


def _send(server, model):
    run = Run("agent", "llm", status="success", latency=1.0, extra={
        "model": model, "prompt_tokens": 4000, "completion_tokens": 2000})
    r = requests.post(f"{server.base_url}/api/traces/webhook",
                      json=build_payload([run], run.id, "p"), headers={"X-API-Key": KEY})
    assert r.status_code in (200, 201), r.text


class TestAnalyticsCoverage:
    def _get(self, query=""):
        r = requests.get(f"{self.server.base_url}/admin/eval/analytics{query}",
                         headers={"X-API-Key": self.server.admin_api_key})
        assert r.status_code == 200, r.text
        return r

    def test_json_reports_the_cap(self):
        data = self._get().json()
        assert (data["trace_count"], data["trace_total"]) == (CAP, 7)
        assert data["truncated"] is True and data["cap"] == CAP
        a = data["analytics"]
        assert (a["count"], a["cost_count"]) == (5, 3)
        assert a["total_cost"] == pytest.approx(0.06)
        assert data["comparison"] is None

    def test_recent_covering_every_trace_reports_an_empty_baseline(self):
        data = self._get("?recent=5").json()
        assert data["comparison"] == {"requested": 5, "recent": 5, "baseline": 0}
        assert data["alerts"] == []

    def test_negative_recent_is_ignored(self):
        data = self._get("?recent=-3").json()
        assert data["comparison"] is None and data["alerts"] == []

    def test_recent_with_a_baseline(self):
        data = self._get("?recent=2").json()
        assert data["comparison"] == {"requested": 2, "recent": 2, "baseline": 3}

    def test_page_shows_the_cap_and_the_priced_traces(self):
        html = self._get("?format=html").text
        assert "Showing the newest 5 of 7 ingested traces" in html
        assert "3 of 5 traces priced" in html
        assert "ea-no-baseline" not in html

    def test_page_shows_a_recorded_zero_cost_as_zero(self):
        html = self._get("?format=html").text
        row = html[html.index("<td>free-model</td>"):]
        row = row[:row.index("</tr>")]
        assert "$0.0000" in row
        mystery = html[html.index("<td>mystery</td>"):]
        assert "$" not in mystery[:mystery.index("</tr>")]

    def test_page_says_when_recent_leaves_no_baseline(self):
        html = self._get("?format=html&recent=9").text
        assert 'id="ea-no-baseline"' in html
        assert "recent=9 covers all 5 traces analysed" in html
