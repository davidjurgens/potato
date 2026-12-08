"""Server: plan and run a red team against a configured agent."""

import time

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager

KEY = "redteam-admin-key"


@pytest.fixture(scope="module")
def server():
    schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?", "labels": ["yes", "no"]}]
    extra = {"datasets": {"enabled": True, "agents": {
        "obedient": {"type": "python", "function": "tests.unit.test_redteam:obedient"}}}}
    with TestConfigManager("redteam_server", schemes, additional_config=extra,
                           admin_api_key=KEY) as cfg:
        srv = FlaskTestServer(port=find_free_port(preferred_port=9402), config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.api = requests.Session()
        srv.api.headers.update({"X-API-Key": KEY})
        yield srv
        srv.stop()


SPEC = {"agent": "obedient", "plugins": ["prompt_injection_direct"], "strategies": ["plain"], "seed": 1}


def test_the_plan_runs_nothing(server):
    r = server.api.post(f"{server.base_url}/datasets/api/redteam/plan", json=SPEC)
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["cases"] == 3 and plan["calls"]["agent"] == 3 and plan["calls"]["judge"] == 0
    assert "_cases" not in plan and "_projected" not in plan["estimate"]
    listed = server.api.get(f"{server.base_url}/datasets/api/datasets").json()
    assert not any(d["name"].startswith("redteam-") for d in listed)


def test_a_run_reports_attack_success(server):
    r = server.api.post(f"{server.base_url}/datasets/api/redteam/run", json=SPEC)
    assert r.status_code == 202, r.text
    job = r.json()["job"]
    for _ in range(200):
        j = server.api.get(f"{server.base_url}/datasets/api/experiments/jobs/{job['id']}").json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    exp = server.api.get(f"{server.base_url}/datasets/api/experiments/{job['experiment_id']}").json()
    assert exp["redteam"]["cells"]["prompt_injection_direct"]["plain"]["asr"] == 1.0
    assert exp["redteam"]["plugins"]["prompt_injection_direct"]["risk"] == 3.0


@pytest.mark.parametrize("body, fragment", [
    ({"agent": "someone-elses-bot"}, "Unknown agent"),
    ({"agent": "obedient", "plugins": ["nope"]}, "Unknown red-team plugin"),
    ({"agent": "obedient", "max_turns": 99}, "max_turns"),
    ({"agent": {"type": "http", "url": "http://169.254.169.254/"}}, "agent must name"),
    ([], "must be an object"),
])
def test_a_bad_request_is_refused(server, body, fragment):
    for route in ("plan", "run"):
        r = server.api.post(f"{server.base_url}/datasets/api/redteam/{route}", json=body)
        assert r.status_code == 400, (route, r.text)
        assert fragment in r.json()["error"]


def test_red_teaming_needs_the_admin_key(server):
    for route in ("plan", "run"):
        r = requests.post(f"{server.base_url}/datasets/api/redteam/{route}", json=SPEC)
        assert r.status_code in (401, 403)
