"""Server: run a dataset against a named agent through the datasets API.

POST /datasets/api/experiments/run with ``run_agent`` starts a background run
(202) whose progress is at /datasets/api/experiments/jobs/<id>; the request
names the agent, and nothing in the body can say where an agent lives.
"""

import time

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager

AGENTS = {
    "squarer": {"type": "python", "function": "tests.unit.test_experiment_agents:square",
                "version": "v2"},
    "breaks-on-3": {"type": "python",
                    "function": "tests.unit.test_experiment_agents:fails_on_three",
                    "retries": 0},
}


@pytest.fixture(scope="module")
def server():
    schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?",
                "labels": ["yes", "no"]}]
    extra = {"datasets": {"enabled": True, "storage": "file", "agents": AGENTS}}
    with TestConfigManager("experiment_agent_runs", schemes, additional_config=extra,
                           admin_api_key="test-admin-api-key") as cfg:
        srv = FlaskTestServer(port=find_free_port(preferred_port=9391), config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        s = requests.Session()
        s.headers.update({"X-API-Key": srv.admin_api_key})
        base = srv.base_url
        assert s.post(f"{base}/datasets/api/datasets", json={"name": "sq"}).status_code == 201
        r = s.post(f"{base}/datasets/api/datasets/sq/examples", json={"examples": [
            {"id": str(n), "inputs": {"n": n}, "reference_outputs": {"output": str(n * n)}}
            for n in (1, 2, 3)]})
        assert r.status_code == 201, r.text
        srv.session = s
        yield srv
        srv.stop()


def _run(server, **body):
    return server.session.post(f"{server.base_url}/datasets/api/experiments/run",
                               json={"dataset": "sq", "evaluators": [{"name": "exact_match"}],
                                     **body})


def _finish(server, job):
    for _ in range(200):
        r = server.session.get(f"{server.base_url}/datasets/api/experiments/jobs/{job['id']}")
        assert r.status_code == 200, r.text
        if r.json()["status"] != "running":
            return r.json()
        time.sleep(0.05)
    raise AssertionError("the run did not finish")


def _experiment(server, experiment_id):
    r = server.session.get(f"{server.base_url}/datasets/api/experiments/{experiment_id}")
    assert r.status_code == 200, r.text
    return r.json()


def test_a_named_agent_runs_in_the_background(server):
    r = _run(server, run_agent="squarer", repeat=2)
    assert r.status_code == 202, r.text
    job = _finish(server, r.json())
    assert job["status"] == "completed"
    exp = _experiment(server, job["experiment_id"])
    assert exp["aggregate_scores"]["exact_match"] == 1.0
    assert exp["agent"] == {"name": "squarer", "version": "v2"}
    assert exp["run"]["repeat"] == 2 and exp["run"]["retest"]["exact_match"]["agreement"] == 1.0
    assert all(len(res["runs"]) == 2 for res in exp["results"])


def test_a_failing_example_leaves_a_partial_run(server):
    job = _finish(server, _run(server, run_agent="breaks-on-3").json())
    assert job["status"] == "partial"
    exp = _experiment(server, job["experiment_id"])
    failed = [res for res in exp["results"] if res.get("status") == "error"]
    assert [res["example_id"] for res in failed] == ["3"]


@pytest.mark.parametrize("body, fragment", [
    ({"run_agent": "nope"}, "Unknown agent"),
    ({"run_agent": ""}, "run_agent must name"),
    ({"run_agent": {"type": "http", "url": "http://169.254.169.254/"}}, "run_agent must name"),
    ({"run_agent": "squarer", "repeat": 0}, "repeat"),
    ({"run_agent": "squarer", "concurrency": True}, "concurrency"),
    ({"run_agent": "squarer", "dataset": "missing"}, "Unknown dataset"),
    ({"run_agent": "squarer", "simulated_user": {"persona": "grumpy"}}, "persona must be one of"),
    ({"run_agent": "squarer", "simulated_user": {"max_turns": 99}}, "max_turns"),
    # This server has no ai_support, so no model can play the user.
    ({"run_agent": "squarer", "simulated_user": {"persona": "terse"}}, "needs a model"),
])
def test_a_bad_request_is_refused_before_anything_runs(server, body, fragment):
    r = _run(server, **body)
    assert r.status_code == 400, r.text
    assert fragment in r.json()["error"]


def test_an_unknown_job_is_404(server):
    r = server.session.get(f"{server.base_url}/datasets/api/experiments/jobs/job-nope")
    assert r.status_code == 404


def test_the_run_needs_the_admin_key(server):
    r = requests.post(f"{server.base_url}/datasets/api/experiments/run",
                      json={"dataset": "sq", "evaluators": [{"name": "exact_match"}],
                            "run_agent": "squarer"})
    assert r.status_code in (401, 403)


@pytest.mark.parametrize("evaluator, fragment", [
    ({"name": "resource_budget", "params": {}}, "needs at least one limit"),
    ({"name": "exact_match", "params": {"no_such_option": 1}}, "evaluator settings"),
    ({"name": "policy_adherence", "params": {"policy_file": "missing.md"}}, "could not be read"),
])
def test_bad_evaluator_settings_are_a_400_not_a_500(server, evaluator, fragment):
    r = server.session.post(f"{server.base_url}/datasets/api/experiments/run",
                            json={"dataset": "sq", "evaluators": [evaluator]})
    assert r.status_code == 400, r.text
    assert fragment in r.json()["error"]


def test_an_error_while_scoring_is_still_a_500(server, monkeypatch):
    """Only the evaluators' settings are the request's fault; a bug in the run
    must not be reported as one."""
    from potato.eval_datasets.manager import get_datasets_manager

    def broken(*args, **kwargs):
        raise TypeError("a bug in the run")
    monkeypatch.setattr(get_datasets_manager(), "run", broken)
    r = server.session.post(f"{server.base_url}/datasets/api/experiments/run",
                            json={"dataset": "sq", "evaluators": [{"name": "exact_match"}]})
    assert r.status_code == 500
