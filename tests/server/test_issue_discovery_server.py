"""Issue discovery over HTTP: discover, review by an annotator, read agreement."""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager
from tests.unit.test_issue_discovery import FakeModel, experiment

KEY = "issues-admin-key"


@pytest.fixture(scope="module")
def server():
    from potato.ai.ai_endpoint import AIEndpointFactory
    original = AIEndpointFactory.__dict__["create_endpoint"]
    AIEndpointFactory.create_endpoint = classmethod(lambda cls, config: FakeModel())
    schemes = [{"annotation_type": "radio", "name": "issue_present", "description": "Shows it?",
                "labels": ["yes", "no"]}]
    extra = {"ai_support": {"endpoint_type": "openai", "ai_config": {"model": "gpt-4o-mini", "api_key": "k"}},
             "evaluators": {"cache": {"enabled": False}}, "datasets": {"enabled": True}}
    try:
        with TestConfigManager("issues_server", schemes, additional_config=extra,
                               admin_api_key=KEY) as cfg:
            srv = FlaskTestServer(port=find_free_port(preferred_port=9431), config_file=cfg.config_path)
            if not srv.start():
                pytest.fail("server did not start")
            from potato.eval_datasets.manager import get_datasets_manager
            get_datasets_manager().experiments.save(experiment())
            srv.api = requests.Session()
            srv.api.headers.update({"X-API-Key": KEY})
            yield srv
            srv.stop()
    finally:
        AIEndpointFactory.create_endpoint = original


def test_discover_review_and_agreement(server):
    from potato.user_state_management import get_user_state_manager
    base = f"{server.base_url}/datasets/api/experiments/exp-0004/issues"
    assert server.api.get(base).status_code == 404  # nothing discovered yet
    r = server.api.post(base, json={})
    assert r.status_code == 201, r.text
    report = r.json()
    assert [i["name"] for i in report["issues"]] == ["Skips verification", "Wrong refund amount"]
    sent = server.api.post(f"{base}/review", json={"sample_absent": 0}).json()
    assert sent["added"] == 16  # the mapped pairs only

    person = requests.Session()
    person.post(f"{server.base_url}/register", data={"email": "rev", "pass": "p"})
    person.post(f"{server.base_url}/auth", data={"email": "rev", "pass": "p"})
    person.get(f"{server.base_url}/annotate")
    state = get_user_state_manager().get_user_state("rev")
    seen = set()
    for _ in range(40):
        current = state.get_current_instance_id()
        if current in seen:
            break
        seen.add(current)
        if current and current.startswith(f"issue-exp-0004-{report['salt']}-"):
            # This reviewer disagrees with every amount mapping.
            label = "no" if "-i2-" in current else "yes"
            r = person.post(f"{server.base_url}/updateinstance", json={
                "instance_id": current, "annotations": {f"issue_present:::{label}": "true"}})
            assert r.status_code == 200, r.text
        person.post(f"{server.base_url}/annotate", json={"action": "next_instance"})

    review = server.api.get(base).json()["review"]["issues"]
    assert review["i1"]["confirmed"] == 10 and review["i1"]["agreement"] == 1.0
    assert review["i2"]["wrongly_mapped"] == 6 and review["i2"]["agreement"] == 0.0


@pytest.mark.parametrize("path, body, status", [
    ("nope/issues", {}, 404),
    ("exp-0004/issues", {"threshold": 3}, 400),
    ("exp-0004/issues", {"keys": "unauthorized_action"}, 400),
    ("exp-0004/issues", [], 400),
    ("nope/issues/review", {}, 404),
])
def test_bad_requests(server, path, body, status):
    r = server.api.post(f"{server.base_url}/datasets/api/experiments/{path}", json=body)
    assert r.status_code == status, r.text


def test_issues_need_the_admin_key(server):
    base = f"{server.base_url}/datasets/api/experiments/exp-0004/issues"
    assert requests.get(base).status_code in (401, 403)
    assert requests.post(base, json={}).status_code in (401, 403)
