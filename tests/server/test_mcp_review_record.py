"""What a machine's write records, and what it refuses.

- A person's review from the MCP review form is stored beside the machine's
  answer and exported. Before, a confirmed or corrected row was identical to
  an unreviewed one, and the only trace was an audit line without the
  machine's original answer.
- The review is validated: `{"status": "bogus"}` was accepted and audited.
- A required scheme left unanswered is refused. The machine got
  `written: true` and a partial row the annotation page would not allow.
"""

import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

MACHINE = "review-bot"
SCHEMES = [
    {"annotation_type": "radio", "name": "sentiment", "description": "Sentiment?",
     "labels": ["positive", "negative"], "label_requirement": {"required": True}},
    {"annotation_type": "radio", "name": "topic", "description": "Topic?",
     "labels": ["food", "service"]},
]


def _issue(config_file, **kwargs):
    import yaml
    from potato.server_utils.agent_tokens import issue_token

    with open(config_file) as f:
        config = yaml.safe_load(f)
    config["task_dir"] = os.path.dirname(os.path.abspath(config_file))
    return issue_token(kwargs.pop("name"), config=config, **kwargs)


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "mcp_review_record", SCHEMES, num_items=6,
        additional_config={
            "admin_api_key": "review-record-admin",
            "machine_annotators": {"enabled": True, "annotators": [
                {"id": MACHINE, "kind": "llm"}]},
            "mcp": {"enabled": True, "allow_debug": True,
                    "tools": ["get_next_item", "submit_annotation", "get_current_page",
                              "submit_page"]},
        },
    ) as cfg:
        srv = FlaskTestServer(port=9752, config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.machine = _issue(cfg.config_path, name="reviewer", role="annotator",
                             machine_id=MACHINE)
        yield srv
        srv.stop()


def _call(server, tool, **payload):
    return requests.post(f"{server.base_url}/api/mcp/tools/{tool}", json=payload,
                         headers={"Authorization": f"Bearer {server.machine}"},
                         timeout=30)


def _next_item(server):
    for _ in range(6):
        item = _call(server, "get_next_item").json()
        if "instance_id" in item:
            return item["instance_id"]
        page = _call(server, "get_current_page").json()
        _call(server, "submit_page", answers={}, page=page.get("page"))
    pytest.fail("the machine never reached an item")


def _state():
    from potato.user_state_management import get_user_state_manager

    return get_user_state_manager().get_user_state(MACHINE)


class TestTheReviewIsStored:
    def test_a_correction_is_stored_with_what_was_proposed(self, server):
        iid = _next_item(server)
        r = _call(server, "submit_annotation", instance_id=iid,
                  answers={"sentiment": "negative"},
                  review={"status": "corrected",
                          "proposed": {"sentiment": "positive"},
                          "proposed_rationale": "mostly positive words"})
        assert r.status_code == 200, r.text
        record = _state().instance_id_to_review[iid]
        assert record["status"] == "corrected"
        assert record["proposed"] == {"sentiment": "positive"}
        assert record["proposed_rationale"] == "mostly positive words"
        assert "reviewed_at" in record

    def test_the_record_survives_a_save(self, server):
        saved = _state().to_json()
        assert any(v.get("status") == "corrected"
                   for v in saved["instance_id_to_review"].values())

    def test_a_later_unreviewed_write_clears_it(self, server):
        iid = next(iter(_state().instance_id_to_review))
        r = _call(server, "submit_annotation", instance_id=iid,
                  answers={"sentiment": "positive"})
        assert r.status_code == 200, r.text
        assert iid not in _state().instance_id_to_review


class TestWhatIsRefused:
    @pytest.mark.parametrize("review", [
        {"status": "bogus"},
        "confirmed",
        {"status": "confirmed", "proposed": {"sentiment": "positive"}},
        {"status": "confirmed", "proposed_rationale": "why"},
    ])
    def test_a_malformed_review_is_refused(self, server, review):
        iid = _next_item(server)
        r = _call(server, "submit_annotation", instance_id=iid,
                  answers={"sentiment": "positive"}, review=review)
        assert r.status_code == 400, r.text

    def test_a_required_scheme_left_unanswered_is_refused(self, server):
        iid = _next_item(server)
        r = _call(server, "submit_annotation", instance_id=iid,
                  answers={"topic": "food"})
        assert r.status_code == 400, r.text
        assert "sentiment" in json.dumps(r.json())
        assert iid not in {str(k) for k, v in
                           _state().instance_id_to_label_to_value.items() if v}

    def test_answering_it_in_a_later_call_counts(self, server):
        iid = _next_item(server)
        assert _call(server, "submit_annotation", instance_id=iid,
                     answers={"sentiment": "positive"}).status_code == 200
        r = _call(server, "submit_annotation", instance_id=iid,
                  answers={"topic": "food"})
        assert r.status_code == 200, r.text
        # The stored answer counts in the success result's warning too.
        assert r.json()["results"][0]["missing_required"] == []


class TestTheDashboardSaysWhichRowsAreMachines:
    def test_the_annotators_api_names_the_machine_kind(self, server):
        _next_item(server)
        r = requests.get(f"{server.base_url}/admin/api/annotators", timeout=10,
                         headers={"X-API-Key": "review-record-admin"})
        assert r.status_code == 200, r.text
        rows = {a["user_id"]: a for a in r.json()["annotators"]}
        assert rows[MACHINE]["origin_kind"] == "llm"
