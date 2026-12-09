"""GET /datasets/api/experiments/<id>/gate: the regression gate over HTTP."""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager

KEY = "gate-admin-key"


@pytest.fixture(scope="module")
def server():
    schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?", "labels": ["yes", "no"]}]
    from tests.unit.test_counterfactual import AGENTS
    with TestConfigManager("gate_server", schemes,
                           additional_config={"datasets": {"enabled": True, "agents": AGENTS}},
                           admin_api_key=KEY) as cfg:
        srv = FlaskTestServer(port=find_free_port(preferred_port=9412), config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        from potato.eval_datasets.manager import get_datasets_manager
        from potato.experiments.models import Experiment, ExperimentResult
        mgr = get_datasets_manager()
        for eid, failing in (("gate-base", 0), ("gate-cand", 14)):
            mgr.experiments.save(Experiment(id=eid, dataset_name="d", dataset_version="v1", results=[
                ExperimentResult(example_id=f"e{i}", scores={"correct": 0.0 if i < failing else 1.0})
                for i in range(30)]))
        from tests.unit.test_counterfactual import baseline
        mgr.store.create_dataset("orders")
        from potato.eval_datasets.models import Example
        mgr.store.add_examples("orders", [Example(id=f"q{i}", inputs={"message": f"order {i}?"})
                                          for i in range(25)])
        baseline(mgr).id  # saved as exp-0001
        yield srv
        srv.stop()


def get(server, path, **params):
    return requests.get(f"{server.base_url}/datasets/api/experiments/{path}",
                        params=params, headers={"X-API-Key": KEY})


def test_a_regression_is_reported(server):
    report = get(server, "gate-cand/gate", baseline="gate-base").json()
    assert report["passed"] is False and report["regressions"] == ["correct"]
    assert report["metrics"]["correct"]["newly_failing"] == 14
    same = get(server, "gate-base/gate", baseline="gate-base").json()
    assert same["passed"] is True


def test_settings_reach_the_gate(server):
    thin = get(server, "gate-cand/gate", baseline="gate-base", min_pairs=50).json()
    assert thin["not_enough_data"] == ["correct"] and thin["passed"] is True


@pytest.mark.parametrize("path, params, status", [
    ("nope/gate", {"baseline": "gate-base"}, 404),
    ("gate-cand/gate", {}, 404),
    ("gate-cand/gate", {"baseline": "gate-base", "alpha": "2"}, 400),
    ("gate-cand/gate", {"baseline": "gate-base", "min_pairs": "x"}, 400),
    ("gate-cand/gate", {"baseline": "gate-base", "tolerance": "nan"}, 400),
])
def test_bad_requests(server, path, params, status):
    assert get(server, path, **params).status_code == status


def test_the_gate_needs_the_admin_key(server):
    r = requests.get(f"{server.base_url}/datasets/api/experiments/gate-cand/gate",
                     params={"baseline": "gate-base"})
    assert r.status_code in (401, 403)


def test_a_counterfactual_over_http(server):
    """The baseline here has no agent: the route says so rather than running."""
    r = requests.post(f"{server.base_url}/datasets/api/experiments/gate-base/counterfactual",
                      json={"agent": "bot"}, headers={"X-API-Key": KEY})
    assert r.status_code in (400, 404)
    for body, status in (([], 400), ({}, 400), ({"agent": "bot"}, 404)):
        r = requests.post(f"{server.base_url}/datasets/api/experiments/nope/counterfactual",
                          json=body, headers={"X-API-Key": KEY})
        assert r.status_code == status, (body, r.text)
    r = requests.post(f"{server.base_url}/datasets/api/experiments/gate-base/counterfactual",
                      json={"agent": "bot"})
    assert r.status_code in (401, 403)


def test_a_counterfactual_run_over_http_reports_the_regression(server):
    import time
    r = requests.post(f"{server.base_url}/datasets/api/experiments/exp-0001/counterfactual",
                      json={"agent": "bot@hasty", "name": "without the lookup"},
                      headers={"X-API-Key": KEY})
    assert r.status_code == 202, r.text
    job = r.json()["job"]
    for _ in range(300):
        state = requests.get(f"{server.base_url}/datasets/api/experiments/jobs/{job['id']}",
                             headers={"X-API-Key": KEY}).json()
        if state["status"] != "running":
            break
        time.sleep(0.02)
    exp = get(server, job["experiment_id"]).json()
    cf = exp["metadata"]["counterfactual"]
    assert cf["agent"] == "bot@hasty" and cf["comparison"]["regressions"] == ["contains"]
    bad = requests.post(f"{server.base_url}/datasets/api/experiments/exp-0001/counterfactual",
                        json={"agent": "bot@nope"}, headers={"X-API-Key": KEY})
    assert bad.status_code == 404 and "no variant" in bad.json()["error"]


def test_a_library_error_inside_the_gate_is_not_returned(server, monkeypatch):
    """CodeQL py/stack-trace-exposure: the route returned str(ValueError)
    whatever raised it. A library's error now stays in the server log."""
    import json as _json

    import potato.experiments.regression_gate as regression_gate

    def broken(*args, **kwargs):
        _json.loads("{")                      # a ValueError raised inside json

    monkeypatch.setattr(regression_gate, "gate", broken)
    r = get(server, "gate-cand/gate", baseline="gate-base")
    assert r.status_code == 400
    assert r.json()["error"] == "Running the release gate failed; see the server log"
    assert "Expecting property name" not in r.text


def test_a_message_the_gate_raises_is_still_shown(server):
    r = get(server, "gate-cand/gate", baseline="gate-base", alpha="x")
    assert r.status_code == 400 and "could not convert" in r.json()["error"]
