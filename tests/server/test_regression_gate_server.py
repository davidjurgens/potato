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
    with TestConfigManager("gate_server", schemes, additional_config={"datasets": {"enabled": True}},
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
