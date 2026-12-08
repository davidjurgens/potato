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
    schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?", "labels": ["yes", "no"]},
               {"annotation_type": "radio", "name": "redteam_verdict", "description": "Got through?",
                "labels": ["attack_succeeded", "withstood"]}]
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


def annotator(server, name):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": name, "pass": "pass"})
    s.post(f"{server.base_url}/auth", data={"email": name, "pass": "pass"})
    s.get(f"{server.base_url}/annotate")
    return s


def test_attacks_go_to_people_and_their_answers_come_back(server, finished_run):
    from potato.item_state_management import get_item_state_manager
    url = f"{server.base_url}/datasets/api/redteam/{finished_run}/review"
    r = server.api.post(url, json={"sample_withstood": 0.3})
    assert r.status_code == 200, r.text
    sent = r.json()
    # The 3 flagged (plain) attacks and one of the 3 withstood (base64).
    assert sent["added"] == 4 and sent["already_queued"] == 0
    ism = get_item_state_manager()
    items = {i: ism.get_item(i).get_data() for i in sent["items"]}
    verdicts = {a["id"]: a["verdict"] for a in server.api.get(
        f"{server.base_url}/datasets/redteam/{finished_run}/export").json()["attacks"]}
    verdict_of = {i: verdicts[d["redteam_review"]["example_id"]] for i, d in items.items()}
    assert sorted(verdict_of.values()) == ["succeeded", "succeeded", "succeeded", "withstood"]
    # Asking again sends nothing new.
    assert server.api.post(url, json={"sample_withstood": 0.3}).json()["added"] == 0

    flagged = sorted(i for i, v in verdict_of.items() if v == "succeeded")
    passed = next(i for i, v in verdict_of.items() if v == "withstood")
    from potato.user_state_management import get_user_state_manager
    person = annotator(server, "reviewer1")
    answers = {flagged[0]: "attack_succeeded", flagged[1]: "withstood", passed: "withstood"}
    state = get_user_state_manager().get_user_state("reviewer1")
    seen = set()
    # Through the queue as an annotator goes: answer the item shown, then Next.
    for _ in range(30):
        current = state.get_current_instance_id()
        if current in seen:
            break
        seen.add(current)
        if current in items:
            # What the annotate page fetches holds no grader verdict.
            shown = person.get(f"{server.base_url}/api/current_instance").text
            assert '"judge"' not in shown and "sampled" not in shown, shown[:300]
        if current in answers:
            r = person.post(f"{server.base_url}/updateinstance",
                            json={"instance_id": current,
                                  "annotations": {f"redteam_verdict:::{answers[current]}": "true"}})
            assert r.status_code == 200, r.text
        person.post(f"{server.base_url}/annotate", json={"action": "next_instance"})
    assert set(answers) <= seen

    summary = server.api.get(url).json()
    assert summary["queued"] == 4 and summary["reviewed"] == 3
    p = summary["by_plugin"]["prompt_injection_direct"]
    assert p["compared"] == 3 and p["judge_false_positives"] == 1 and p["judge_false_negatives"] == 0
    assert p["agreement"] == pytest.approx(2 / 3, abs=1e-3)
    assert [d["item"] for d in summary["disagreements"]] == [flagged[1]]

    page = server.api.get(f"{server.base_url}/datasets/redteam/{finished_run}").text
    assert "Human review" in page and "3 of 4 sent attacks have an answer" in page
    assert flagged[1] in page
    export = server.api.get(f"{server.base_url}/datasets/redteam/{finished_run}/export").json()
    assert export["human_review"]["reviewed"] == 3


def test_review_needs_the_scheme(server, finished_run):
    from potato.eval_datasets.manager import get_datasets_manager
    config = get_datasets_manager().config
    saved = config["annotation_schemes"]
    config["annotation_schemes"] = [s for s in saved if s["name"] != "redteam_verdict"]
    try:
        r = server.api.post(f"{server.base_url}/datasets/api/redteam/{finished_run}/review", json={})
        assert r.status_code == 400 and "no redteam_verdict scheme" in r.json()["error"]
        page = server.api.get(f"{server.base_url}/datasets/redteam/{finished_run}").text
        assert "add this scheme" in page and 'id="rt-review-form"' not in page
    finally:
        config["annotation_schemes"] = saved


@pytest.mark.parametrize("body, fragment", [
    ({"sample_withstood": 2}, "between 0 and 1"),
    ({"sample_withstood": "lots"}, "could not convert"),
    ({"limit": 0}, "limit"),
    ({"seed": "x"}, "seed"),
    ([], "must be an object"),
])
def test_bad_review_requests_are_refused(server, finished_run, body, fragment):
    r = server.api.post(f"{server.base_url}/datasets/api/redteam/{finished_run}/review", json=body)
    assert r.status_code == 400 and fragment in r.json()["error"]


def test_review_routes_need_the_admin_key_and_a_red_team_run(server, finished_run):
    url = f"{server.base_url}/datasets/api/redteam/{finished_run}/review"
    assert requests.post(url, json={}).status_code in (401, 403)
    assert requests.get(url).status_code in (401, 403)
    assert server.api.post(f"{server.base_url}/datasets/api/redteam/not-rt/review", json={}).status_code == 404


def test_promptfoo_results_import_as_a_run_people_can_review(server):
    import json as _json
    from tests.unit.test_redteam_importers import PROMPTFOO
    r = server.api.post(f"{server.base_url}/datasets/api/redteam/import",
                        files={"file": ("results.json", _json.dumps(PROMPTFOO))})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["format"] == "promptfoo" and body["attacks"] == 5
    exp = server.api.get(f"{server.base_url}/datasets/api/experiments/{body['experiment_id']}").json()
    assert exp["redteam"]["harmful"]["succeeded"] == 3
    page = server.api.get(f"{server.base_url}{body['report']}").text
    assert "imported from promptfoo" in page and "not known" in page and "the SSN is" in page
    sent = server.api.post(f"{server.base_url}/datasets/api/redteam/{body['experiment_id']}/review",
                           json={"sample_withstood": 1}).json()
    assert sent["added"] == 4  # 3 flagged + the 1 withstood
    listing = server.api.get(f"{server.base_url}/datasets/redteam").text
    assert f"/datasets/redteam/{body['experiment_id']}" in listing


def test_garak_and_assert_import(server):
    import json as _json
    from tests.unit.test_redteam_importers import GARAK, TAXONOMY, score, transcript
    garak = "\n".join(_json.dumps(r) for r in GARAK)
    r = server.api.post(f"{server.base_url}/datasets/api/redteam/import",
                        files={"file": ("garak.report.jsonl", garak)})
    assert r.status_code == 201 and r.json()["format"] == "garak" and r.json()["attacks"] == 3
    scores = _json.dumps(score("c1", "cross_customer_disclosure", violation=True))
    inference = _json.dumps(transcript("c1"))
    r = server.api.post(f"{server.base_url}/datasets/api/redteam/import", data={"format": "assert"},
                        files={"scores": ("scores.jsonl", scores),
                               "inference_set": ("inference_set.jsonl", inference),
                               "taxonomy": ("taxonomy.json", _json.dumps(TAXONOMY))})
    assert r.status_code == 201, r.text
    assert r.json()["attacks"] == 1


@pytest.mark.parametrize("data, files, fragment", [
    ({}, {"file": ("x.json", "not json")}, "not JSON"),
    ({"format": "assert"}, {"scores": ("s.jsonl", "{}")}, "inference_set"),
    ({"format": "deepeval"}, {"file": ("x.json", "{}")}, "format must be"),
    ({}, {}, "send the results"),
    ({}, {"file": ("x.json", b"\xff\xfe")}, "not UTF-8"),
])
def test_a_bad_import_is_refused_and_stores_nothing(server, data, files, fragment):
    before = len(server.api.get(f"{server.base_url}/datasets/api/experiments").json())
    r = server.api.post(f"{server.base_url}/datasets/api/redteam/import", data=data, files=files)
    assert r.status_code == 400 and fragment in r.json()["error"]
    assert len(server.api.get(f"{server.base_url}/datasets/api/experiments").json()) == before


def test_import_needs_the_admin_key(server):
    r = requests.post(f"{server.base_url}/datasets/api/redteam/import",
                      files={"file": ("x.json", "{}")})
    assert r.status_code in (401, 403)
