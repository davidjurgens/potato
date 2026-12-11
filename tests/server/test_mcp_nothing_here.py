""""Nothing to mark here" over MCP.

A machine annotator could not record it: submit_annotation took answers and
spans only, so an item with nothing to mark on a required span scheme could
not be answered, and get_annotations did not report a tick a person made.

Run against a real server, since MCP writes go through /updateinstance.
"""

import os

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

MACHINE = "nothing-bot"
SCHEMES = [
    {"annotation_type": "span", "name": "entities", "description": "Mark people",
     "labels": ["PER"], "required": True},
    {"annotation_type": "image_annotation", "name": "cars", "description": "Box cars",
     "tools": ["bbox"], "labels": ["car"], "required": True},
    {"annotation_type": "radio", "name": "tone", "description": "Tone?",
     "labels": ["calm", "angry"]},
]


def _issue(config_file, **kwargs):
    from potato.server_utils.agent_tokens import issue_token

    with open(config_file) as f:
        config = yaml.safe_load(f)
    config["task_dir"] = os.path.dirname(os.path.abspath(config_file))
    return issue_token(kwargs.pop("name"), config=config, **kwargs)


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "mcp_nothing_here", SCHEMES, num_items=3,
        additional_config={
            "machine_annotators": {"enabled": True, "annotators": [
                {"id": MACHINE, "kind": "llm"}]},
            "mcp": {"enabled": True, "allow_debug": True,
                    "tools": ["get_task_spec", "get_next_item",
                              "submit_annotation", "get_annotations"]},
        },
    ) as cfg:
        srv = FlaskTestServer(config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.token = _issue(cfg.config_path, name="nothing", role="annotator",
                           machine_id=MACHINE)
        yield srv
        srv.stop()


def _call(server, tool, **payload):
    return requests.post(f"{server.base_url}/api/mcp/tools/{tool}", json=payload,
                         headers={"Authorization": f"Bearer {server.token}"},
                         timeout=30)


def _current(server):
    item = _call(server, "get_next_item").json()
    return item.get("instance_id") or item["item"]["instance_id"]


def test_task_spec_names_the_schemes_that_take_it(server):
    spec = {s["name"]: s for s in _call(server, "get_task_spec").json()["schemes"]}
    assert spec["entities"].get("nothing_here") is True
    # Not writable over MCP, but "nothing" still is.
    assert spec["cars"]["writable"] is False and spec["cars"]["nothing_here"] is True
    # Not required, so no checkbox and nothing to tick.
    assert "nothing_here" not in spec["tone"]


def test_nothing_here_alone_answers_an_item(server):
    iid = _current(server)
    r = _call(server, "submit_annotation", instance_id=iid,
              nothing_here=["entities", "cars"])
    assert r.status_code == 200, r.text
    row = r.json()["results"][0]
    assert row["written"] is True and row["nothing_here"] == ["cars", "entities"]
    assert row["missing_required"] == []

    stored = _call(server, "get_annotations", instance_id=iid).json()
    assert stored["nothing_here"] == ["cars", "entities"]

    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state(MACHINE)
    assert state.get_nothing_schemas(iid) == {"cars", "entities"}
    assert state.has_annotated(iid)

    # A later write without nothing_here keeps it; [] clears it.
    r = _call(server, "submit_annotation", instance_id=iid, answers={"tone": "calm"})
    assert r.status_code == 200, r.text
    assert state.get_nothing_schemas(iid) == {"cars", "entities"}
    r = _call(server, "submit_annotation", instance_id=iid,
              answers={"tone": "calm"}, nothing_here=["cars"])
    assert r.status_code == 400, r.text   # entities is now unanswered
    assert "entities" in r.text
    assert state.get_nothing_schemas(iid) == {"cars", "entities"}


def test_a_scheme_without_the_option_is_refused(server):
    iid = _current(server)
    r = _call(server, "submit_annotation", instance_id=iid, nothing_here=["tone"])
    assert r.status_code == 400
    assert "tone" in r.text and "entities" in r.text
    r = _call(server, "submit_annotation", instance_id=iid, nothing_here="entities")
    assert r.status_code == 400
    assert "list of scheme names" in r.text
