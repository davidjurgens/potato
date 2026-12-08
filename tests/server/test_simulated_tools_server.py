"""Server: a remote agent calls Potato's simulated tools during a run.

The agent (a local HTTP server) receives X-Potato-Tools-Url and
X-Potato-Tools-Token with each request and calls the tool endpoint with the
token. The token works only for that example run, and only while it runs.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager


class _Agent(BaseHTTPRequestHandler):
    """Asks Potato's weather tool, then answers with what it said."""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        url, token = self.headers.get("X-Potato-Tools-Url"), self.headers.get("X-Potato-Tools-Token")
        self.server.tokens.append(token)
        r = requests.post(f"{url}/weather", json={"arguments": {"city": body["message"]}},
                          headers={"Authorization": f"Bearer {token}"}, timeout=10)
        reply = f"sky: {r.json().get('result', {}).get('sky')}" if r.ok else f"tool error {r.status_code}"
        raw = json.dumps({"response": reply}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def setup():
    agent = ThreadingHTTPServer(("127.0.0.1", 0), _Agent)
    agent.tokens = []
    threading.Thread(target=agent.serve_forever, daemon=True).start()
    port = find_free_port(preferred_port=9397)
    schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?", "labels": ["yes", "no"]}]
    extra = {"datasets": {
        "enabled": True,
        "tools_url": "http://localhost:1/placeholder",  # set below, once the port is known
        "agents": {"weather-bot": {"type": "http", "url": f"http://127.0.0.1:{agent.server_port}/",
                                   "input_key": "city", "concurrency": 2}},
        "tool_simulations": {
            "forecast": {"tools": {"weather": {"mode": "static", "response": {"sky": "clear"}}}},
            "outage": {"tools": {"weather": {"mode": "static", "response": {"sky": "clear"}}},
                       "fault_plans": {"down": [{"tool": "weather", "effect": "error",
                                                 "status": 503, "message": "weather service down"}]}},
        },
    }}
    with TestConfigManager("simulated_tools_server", schemes, additional_config=extra,
                           admin_api_key="tools-admin-key") as cfg:
        srv = FlaskTestServer(port=port, config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        # The test server chooses its own port; point the tools URL at it.
        # (FlaskTestServer runs in process, so this is the server's config.)
        from potato.eval_datasets.manager import get_datasets_manager
        get_datasets_manager().config["datasets"]["tools_url"] = \
            f"{srv.base_url}/datasets/api/tools"
        s = requests.Session()
        s.headers.update({"X-API-Key": "tools-admin-key"})
        base = srv.base_url
        assert s.post(f"{base}/datasets/api/datasets", json={"name": "cities"}).status_code == 201
        s.post(f"{base}/datasets/api/datasets/cities/examples", json={"examples": [
            {"id": c, "inputs": {"city": c}, "reference_outputs": {"output": "sky: clear"}}
            for c in ("Oslo", "Lima", "Rome")]})
        yield srv, s, agent
        srv.stop()
    agent.shutdown()


def _run(srv, s, **body):
    r = s.post(f"{srv.base_url}/datasets/api/experiments/run", json={
        "dataset": "cities", "evaluators": [{"name": "exact_match"}],
        "run_agent": "weather-bot", **body})
    return r


def _finish(srv, s, job):
    for _ in range(200):
        j = s.get(f"{srv.base_url}/datasets/api/experiments/jobs/{job['id']}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("did not finish")


def test_a_remote_agent_calls_the_simulated_tools(setup):
    srv, s, agent = setup
    r = _run(srv, s, simulated_tools="forecast")
    assert r.status_code == 202, r.text
    job = _finish(srv, s, r.json())
    assert job["status"] == "completed"
    exp = s.get(f"{srv.base_url}/datasets/api/experiments/{job['experiment_id']}").json()
    assert exp["aggregate_scores"]["exact_match"] == 1.0
    for result in exp["results"]:
        calls = result["outputs"]["tool_calls"]
        # Each example's calls are its own, though they ran two at a time.
        assert [c["arguments"]["city"] for c in calls] == [result["example_id"]]
    assert exp["run"]["simulated_tools"]["name"] == "forecast"
    assert "Tools-Token" not in json.dumps(exp) and agent.tokens[0] not in json.dumps(exp)
    # The run is over, so its tokens no longer open anything.
    late = requests.post(f"{srv.base_url}/datasets/api/tools/weather", json={"arguments": {}},
                         headers={"Authorization": f"Bearer {agent.tokens[0]}"})
    assert late.status_code == 401


def test_the_tool_endpoint_needs_a_live_token(setup):
    srv, _s, _agent = setup
    for headers in ({}, {"Authorization": "Bearer made-up"}, {"X-API-Key": "tools-admin-key"}):
        r = requests.post(f"{srv.base_url}/datasets/api/tools/weather", json={"arguments": {}},
                          headers=headers)
        assert r.status_code == 401, headers


def test_a_remote_agent_meets_an_injected_fault(setup):
    srv, s, _agent = setup
    r = _run(srv, s, simulated_tools="outage")
    assert r.status_code == 202, r.text
    job = _finish(srv, s, r.json())
    assert job["fault_plans"] == ["down"]
    exp = s.get(f"{srv.base_url}/datasets/api/experiments/{job['experiment_id']}").json()
    assert exp["run"]["fault_plan"] == "down"
    for result in exp["results"]:
        assert result["outputs"]["output"] == "tool error 503"
        call = result["outputs"]["tool_calls"][0]
        assert call["fault"]["effect"] == "error" and call["error"]["status"] == 503


@pytest.mark.parametrize("body, fragment", [
    ({"simulated_tools": "nope"}, "Unknown tool simulation"),
    ({"simulated_tools": {"tools": {}}}, "must name an entry"),
    ({"simulated_tools": "outage", "fault_plans": ["nope"]}, "Unknown fault plan"),
    ({"simulated_tools": "outage", "fault_plans": "down"}, "list of names"),
])
def test_a_bad_simulation_is_refused(setup, body, fragment):
    srv, s, _agent = setup
    r = _run(srv, s, **body)
    assert r.status_code == 400 and fragment in r.json()["error"]


def test_the_run_form_offers_simulations_and_their_fault_plans(setup):
    """The picker lists simulation and plan names, never what the tools answer."""
    from bs4 import BeautifulSoup
    srv, s, _ = setup
    page = s.get(f"{srv.base_url}/datasets/admin")
    assert page.status_code == 200
    soup = BeautifulSoup(page.text, "html.parser")
    options = {o["value"]: o.get("data-plans") for o in soup.select("#run-tools option")}
    assert set(options) == {"", "forecast", "outage"}
    assert json.loads(options["outage"]) == ["down"] and json.loads(options["forecast"]) == []
    form = str(soup.select_one("#run-form"))
    assert "weather service down" not in form and "sky" not in form and "503" not in form
