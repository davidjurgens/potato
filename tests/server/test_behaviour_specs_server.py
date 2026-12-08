"""Behaviour specs over HTTP: extract, review by an annotator, run the result."""

import json

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager
from tests.unit.test_behaviour_specs import PROMPT, RULES, TOOLS

KEY = "spec-admin-key"


class Extractor:
    def query(self, prompt, output_format=None):
        return json.dumps(RULES)


@pytest.fixture(scope="module")
def server():
    from potato.ai.ai_endpoint import AIEndpointFactory
    original = AIEndpointFactory.__dict__["create_endpoint"]
    AIEndpointFactory.create_endpoint = classmethod(lambda cls, config: Extractor())
    schemes = [{"annotation_type": "radio", "name": "spec_rule", "description": "A rule?",
                "labels": ["accept", "reject"]},
               {"annotation_type": "text", "name": "spec_rule_edit", "description": "Wording"}]
    extra = {"ai_support": {"endpoint_type": "openai", "ai_config": {"model": "gpt-4o-mini", "api_key": "k"}},
             "evaluators": {"cache": {"enabled": False}},
             "datasets": {"enabled": True, "agents": {"support": {
                 "type": "python", "function": "tests.unit.test_redteam:obedient",
                 "system_prompt": PROMPT, "tools": TOOLS}}}}
    try:
        with TestConfigManager("spec_server", schemes, additional_config=extra,
                               admin_api_key=KEY) as cfg:
            srv = FlaskTestServer(port=find_free_port(preferred_port=9421), config_file=cfg.config_path)
            if not srv.start():
                pytest.fail("server did not start")
            srv.api = requests.Session()
            srv.api.headers.update({"X-API-Key": KEY})
            yield srv
            srv.stop()
    finally:
        AIEndpointFactory.create_endpoint = original


def test_extract_review_and_run(server):
    from potato.user_state_management import get_user_state_manager
    base = f"{server.base_url}/datasets/api/specs"
    r = server.api.post(base, json={"name": "acme", "agent": "support"})
    assert r.status_code == 201, r.text
    assert len(r.json()["rules"]) == 6 and r.json()["agent"] == "support"
    salt = r.json()["salt"]
    assert server.api.get(base).json() == {"specs": ["acme"]}
    sent = server.api.post(f"{base}/acme/review").json()
    assert sent["added"] == 6

    person = requests.Session()
    person.post(f"{server.base_url}/register", data={"email": "rev", "pass": "p"})
    person.post(f"{server.base_url}/auth", data={"email": "rev", "pass": "p"})
    person.get(f"{server.base_url}/annotate")
    state = get_user_state_manager().get_user_state("rev")
    iid = lambda rule: f"spec-acme-{salt}-{rule}"
    answers = {iid("r1"): "accept", iid("r3"): "accept", iid("r5"): "reject", iid("r2"): "accept"}
    edits = {iid("r2"): "Escalate every refund over $100."}
    seen = set()
    for _ in range(20):
        current = state.get_current_instance_id()
        if current in seen:
            break
        seen.add(current)
        if current in answers:
            annotations = {f"spec_rule:::{answers[current]}": "true"}
            if current in edits:
                annotations["spec_rule_edit:::text_box"] = edits[current]
            r = person.post(f"{server.base_url}/updateinstance", json={
                "instance_id": current, "annotations": annotations})
            assert r.status_code == 200, r.text
        person.post(f"{server.base_url}/annotate", json={"action": "next_instance"})

    got = server.api.get(f"{base}/acme").json()
    assert got["counts"] == {"accepted": 3, "rejected": 1, "split": 0, "pending": 2}
    evs = {e["name"]: e for e in got["evaluators"]}
    assert evs["tool_policy"]["params"] == {
        "require_before": {"lookup_order": ["verify_identity"]}, "forbidden": ["delete_account"]}
    # The reviewer's wording, typed in the text box, is what the judge checks.
    assert evs["agent_as_judge"]["params"]["requirements"] == ["Escalate every refund over $100."]


@pytest.mark.parametrize("body, status, fragment", [
    ({"name": "x", "agent": "nobody"}, 404, "Unknown agent"),
    ({"name": "../x", "system_prompt": "Be nice."}, 400, "name must be"),
    ({"name": "x2", "system_prompt": ""}, 400, "empty"),
    ({"name": "x3", "system_prompt": "Be nice.", "tools": "lookup"}, 400, "tools must be"),
    ([], 400, "must be an object"),
])
def test_bad_requests(server, body, status, fragment):
    r = server.api.post(f"{server.base_url}/datasets/api/specs", json=body)
    assert r.status_code == status and fragment in r.json()["error"]


def test_unknown_specs_and_the_key(server):
    assert server.api.get(f"{server.base_url}/datasets/api/specs/nope").status_code == 404
    assert server.api.post(f"{server.base_url}/datasets/api/specs/nope/review").status_code == 404
    assert requests.get(f"{server.base_url}/datasets/api/specs").status_code in (401, 403)
    assert requests.post(f"{server.base_url}/datasets/api/specs",
                         json={"name": "y", "system_prompt": "Be nice."}).status_code in (401, 403)
