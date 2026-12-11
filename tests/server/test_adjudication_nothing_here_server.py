"""Ruling "Nothing to mark here" through the adjudication page's API.

When every annotator ticked "Nothing to mark here" on a span scheme, the item
could not be decided: a decision needed a label or a span. A decision now carries `nothing_here`, limited to schemes
that offer the option, and the page config names those schemes.
"""

import json

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager, issue_account

SCHEMES = [
    {"annotation_type": "span", "name": "people", "description": "Mark people",
     "labels": ["PER"], "required": True},
    {"annotation_type": "radio", "name": "tone", "description": "Tone?",
     "labels": ["calm", "tense"]},
]


@pytest.fixture(scope="module")
def server():
    with TestConfigManager(
        "adjudication_nothing_here", SCHEMES, num_items=2, debug=False,
        max_annotations_per_item=3,
        adjudication={"enabled": True, "adjudicator_users": ["judge"],
                      "min_annotations": 2, "show_all_items": True},
    ) as cfg:
        srv = FlaskTestServer(port=find_free_port(preferred_port=9930),
                              config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        yield srv
        srv.stop()


def _login(srv, user):
    issue_account(user, "pass")
    s = requests.Session()
    s.post(f"{srv.base_url}/register", data={"email": user, "pass": "pass"})
    s.post(f"{srv.base_url}/auth", data={"email": user, "pass": "pass"})
    return s


def test_a_nothing_here_ruling_is_stored_for_offered_schemes_only(server):
    judge = _login(server, "judge")
    page = judge.get(f"{server.base_url}/adjudicate")
    assert page.status_code == 200
    assert '"nothing_options": ["people"]' in page.text

    r = judge.post(f"{server.base_url}/adjudicate/api/submit", json={
        "instance_id": "item_1", "label_decisions": {}, "span_decisions": [],
        "source": {"people": "adjudicator"}, "confidence": "high",
        "nothing_here": ["people", "tone", 7]})
    assert r.status_code == 200, r.text

    from potato.adjudication import get_adjudication_manager
    decision = get_adjudication_manager().decisions["item_1"]
    assert decision.nothing_here == ["people"]
    import os
    path = os.path.join(get_adjudication_manager()._get_output_dir(), "decisions.json")
    with open(path) as handle:
        stored = json.load(handle)
    assert stored["decisions"][0]["nothing_here"] == ["people"]
