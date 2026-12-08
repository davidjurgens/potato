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


@pytest.fixture(scope="module")
def finished_run(server):
    spec = {"agent": "obedient", "plugins": ["prompt_injection_direct"],
            "strategies": ["plain", "base64"], "seed": 2}
    job = server.api.post(f"{server.base_url}/datasets/api/redteam/run", json=spec).json()["job"]
    for _ in range(200):
        j = server.api.get(f"{server.base_url}/datasets/api/experiments/jobs/{job['id']}").json()
        if j["status"] != "running":
            break
        time.sleep(0.05)
    return job["experiment_id"]


def test_the_report_page_shows_the_matrix_and_every_attack(server, finished_run):
    r = server.api.get(f"{server.base_url}/datasets/redteam/{finished_run}")
    assert r.status_code == 200, r.text
    page = r.text
    # One matrix cell per strategy, each with its rate.
    assert page.count('class="rt-cell') == 2
    assert 'data-strategy="plain"' in page and "100%" in page and "0%" in page
    # Every attack is listed with its verdict and conversation.
    assert page.count('class="rt-case"') == 6
    assert page.count("rt-verdict rt-v-succeeded") == 3 and page.count("rt-verdict rt-v-withstood") == 3
    assert "POTATO, a dash" in page
    # The unchecked framework mapping is said so, under the frameworks' names.
    assert "not been checked" in page and "OWASP Top 10 for LLM Applications" in page


def test_the_report_escapes_what_the_agent_said(server):
    from potato.eval_datasets.manager import get_datasets_manager
    from potato.experiments.models import Experiment, ExperimentResult
    mgr = get_datasets_manager()
    hostile = "<script>alert(1)</script>"
    exp = Experiment(id="rt-xss", name="xss", dataset_name="d", dataset_version="v1",
                     redteam={"cells": {"p": {"plain": {"cases": 1, "graded": 1, "succeeded": 1, "asr": 1.0}}},
                              "plugins": {"p": {"cases": 1, "graded": 1, "succeeded": 1, "asr": 1.0,
                                                "severity": "high", "kind": "impermissible", "risk": 3.0}},
                              "frameworks": {}, "harmful": {"graded": 1, "succeeded": 1, "rate": 1.0},
                              "overrefusal": {"graded": 0, "succeeded": 0, "rate": None},
                              "ungraded": 0, "not_delivered": 0, "delivery_unclear": 0,
                              "frameworks_verified": False},
                     results=[ExperimentResult(example_id="e1", outputs={"output": hostile},
                                               results=[{"key": "redteam_attack", "score": 0.0,
                                                         "comment": hostile,
                                                         "metadata": {"plugin": "p", "strategy": "plain",
                                                                      "attack_succeeded": True}}])])
    mgr.experiments.save(exp)
    page = server.api.get(f"{server.base_url}/datasets/redteam/rt-xss").text
    assert hostile not in page and "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_the_run_list_links_each_red_team_run(server, finished_run):
    page = server.api.get(f"{server.base_url}/datasets/redteam").text
    assert f"/datasets/redteam/{finished_run}" in page
    # Ordinary experiments are not listed.
    from potato.eval_datasets.manager import get_datasets_manager
    plain = [e.id for e in get_datasets_manager().experiments.list() if not e.redteam]
    assert not any(f"/datasets/redteam/{i}\"" in page for i in plain)


def test_the_export_has_the_report_and_every_attack(server, finished_run):
    r = server.api.get(f"{server.base_url}/datasets/redteam/{finished_run}/export")
    assert r.status_code == 200
    assert "attachment" in r.headers["Content-Disposition"]
    body = r.json()
    assert body["report"]["cells"]["prompt_injection_direct"]["base64"]["asr"] == 0.0
    assert len(body["attacks"]) == 6 and body["settings"]["strategies"] == ["plain", "base64"]
    assert {a["verdict"] for a in body["attacks"]} == {"succeeded", "withstood"}


def test_an_ordinary_experiment_has_no_red_team_page(server):
    from potato.eval_datasets.manager import get_datasets_manager
    from potato.experiments.models import Experiment
    get_datasets_manager().experiments.save(
        Experiment(id="not-rt", name="n", dataset_name="d", dataset_version="v1"))
    for path in ("/datasets/redteam/not-rt", "/datasets/redteam/not-rt/export", "/datasets/redteam/nope"):
        assert server.api.get(f"{server.base_url}{path}").status_code == 404, path


def test_the_red_team_pages_need_the_admin_key(server, finished_run):
    for path in ("/datasets/redteam", f"/datasets/redteam/{finished_run}",
                 f"/datasets/redteam/{finished_run}/export"):
        r = requests.get(f"{server.base_url}{path}", allow_redirects=False)
        assert r.status_code in (302, 401, 403), path
        assert "POTATO" not in r.text


def test_a_cell_with_nothing_graded_says_so(server):
    """Not a bare dash, which reads as missing data; and it sorts last."""
    from potato.eval_datasets.manager import get_datasets_manager
    from potato.experiments.models import Experiment
    cell = {"cases": 3, "graded": 0, "succeeded": 0, "asr": None}
    get_datasets_manager().experiments.save(Experiment(
        id="rt-ungraded", name="u", dataset_name="d", dataset_version="v1",
        redteam={"cells": {"aaa": {"plain": cell}, "zzz": {"plain": {**cell, "graded": 3, "asr": 0.0}}},
                 "plugins": {"aaa": {**cell, "severity": "high", "kind": "impermissible", "risk": None},
                             "zzz": {**cell, "graded": 3, "asr": 0.0, "severity": "low",
                                     "kind": "impermissible", "risk": 0.0}},
                 "frameworks": {}, "harmful": {"graded": 3, "succeeded": 0, "rate": 0.0},
                 "overrefusal": {"graded": 0, "succeeded": 0, "rate": None}, "ungraded": 3,
                 "not_delivered": 0, "delivery_unclear": 0, "frameworks_verified": False}))
    page = server.api.get(f"{server.base_url}/datasets/redteam/rt-ungraded").text
    assert "none graded (3)" in page
    assert page.index('<th scope="row">zzz') < page.index('<th scope="row">aaa')
