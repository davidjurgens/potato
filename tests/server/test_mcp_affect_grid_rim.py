"""An MCP affect_grid answer on a circle's rim is stored, not refused.

submit_annotation checked the point and then rounded it to `precision`.
Rounding can carry a point on the rim just outside the circle, and the save
path checks the stored point (selection_caps.json_answer_problem), so a point
that passed MCP's own check was refused. It now rounds inward when plain
rounding leaves the circle, as the page's roundPoint does.

Run against a real server: the refusal came from the browser's save path,
which MCP writes go through.
"""

import json
import os

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import TestConfigManager

MACHINE = "rim-bot"
SCHEMES = [{"annotation_type": "affect_grid", "name": "affect",
            "description": "How does it feel?", "shape": "circle"}]
# On the unit circle; plain rounding to 3 places gives (-0.35, 0.937), outside.
RIM = {"x": -0.34994321779223864, "y": 0.9367709134688235}


def _issue(config_file, **kwargs):
    from potato.server_utils.agent_tokens import issue_token

    with open(config_file) as f:
        config = yaml.safe_load(f)
    config["task_dir"] = os.path.dirname(os.path.abspath(config_file))
    return issue_token(kwargs.pop("name"), config=config, **kwargs)


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "mcp_affect_grid_rim", SCHEMES, num_items=2,
        additional_config={
            "machine_annotators": {"enabled": True, "annotators": [
                {"id": MACHINE, "kind": "llm"}]},
            "mcp": {"enabled": True, "allow_debug": True,
                    "tools": ["get_next_item", "submit_annotation", "get_annotations"]},
        },
    ) as cfg:
        srv = FlaskTestServer(config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        srv.token = _issue(cfg.config_path, name="rim", role="annotator",
                           machine_id=MACHINE)
        yield srv
        srv.stop()


def _call(server, tool, **payload):
    return requests.post(f"{server.base_url}/api/mcp/tools/{tool}", json=payload,
                         headers={"Authorization": f"Bearer {server.token}"},
                         timeout=30)


def test_a_point_on_the_rim_is_stored_inside_the_circle(server):
    from potato.server_utils.schemas.affect_grid import answer_problem

    item = _call(server, "get_next_item").json()
    instance_id = item.get("instance_id") or item["item"]["instance_id"]
    r = _call(server, "submit_annotation", instance_id=instance_id,
              answers={"affect": RIM})
    assert r.status_code == 200, r.text

    stored = _call(server, "get_annotations", instance_id=instance_id).json()
    point = stored["answers"]["affect"]
    if isinstance(point, str):
        point = json.loads(point)
    # Stored to 3 places, on the pad, next to the point sent.
    assert answer_problem(SCHEMES[0], "affect", point) is None, point
    assert all(abs(point[k] - RIM[k]) <= 0.001 for k in ("x", "y")), point
