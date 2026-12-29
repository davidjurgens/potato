"""
"None of these apply" on a multiselect, on a running server.

The page shows the box only on the multiselect that sets `nothing_option`.
Ticking it answers a required multiselect, and it replaces labels ticked
earlier: the page unticks them and the next save stores no label.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

ITEMS = [{"id": "a", "text": "The match ended 2-1."}, {"id": "b", "text": "It rained."}]
SCHEMES = [
    {"annotation_type": "multiselect", "name": "topics", "description": "Topics?",
     "labels": ["sport", "politics"], "required": True, "nothing_option": True},
    {"annotation_type": "multiselect", "name": "tone", "description": "Tone?",
     "labels": ["calm", "angry"]},
]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("nothing_option_multiselect_server")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(test_dir, SCHEMES, data_files=[data_file])
    srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _current(server, s):
    data = s.get(f"{server.base_url}/api/current_instance").json()
    return (data.get("data") or {}).get("id") or data.get("instance_id")


def _save(server, s, iid, labels, nothing):
    # As the page sends it: a multiselect with every box unticked is named in
    # cleared_schemas (clearedMultiselectSchemas in annotation.js).
    body = {"instance_id": iid, "annotations": {f"topics:::{lab}": "true" for lab in labels},
            "span_annotations": [], "nothing_schemas": nothing,
            "cleared_schemas": [] if labels else ["topics"]}
    r = s.post(f"{server.base_url}/updateinstance", json=body)
    assert r.status_code == 200, r.text


def _topics(user, iid):
    from potato.user_state_management import get_user_state_manager
    us = get_user_state_manager().get_user_state(user)
    labels = {lab.name for lab, val in (us.get_label_annotations(iid) or {}).items()
              if lab.schema == "topics" and val}
    return labels, us.get_nothing_schemas(iid)


def test_the_box_is_on_the_question_that_asks_for_it(server):
    html = _session(server, "offer_user").get(f"{server.base_url}/annotate").text
    assert html.count('class="nothing-here-checkbox"') == 1
    assert 'data-schema="topics"' in html
    assert "None of these apply" in html


def test_it_answers_a_required_multiselect(server):
    s = _session(server, "answer_user")
    first = _current(server, s)
    _save(server, s, first, [], [])
    s.post(f"{server.base_url}/annotate", json={"action": "next_instance"})
    assert _current(server, s) == first          # nothing ticked: refused
    _save(server, s, first, [], ["topics"])
    s.post(f"{server.base_url}/annotate", json={"action": "next_instance"})
    assert _current(server, s) != first
    assert _topics("answer_user", first) == (set(), {"topics"})


def test_it_replaces_labels_ticked_before(server):
    s = _session(server, "switch_user")
    iid = _current(server, s)
    _save(server, s, iid, ["sport"], [])
    assert _topics("switch_user", iid) == ({"sport"}, set())
    # What the page sends after the box is ticked: the label unticked.
    _save(server, s, iid, [], ["topics"])
    assert _topics("switch_user", iid) == (set(), {"topics"})
    # And back: a label ticked, the box unticked.
    _save(server, s, iid, ["politics"], [])
    assert _topics("switch_user", iid) == ({"politics"}, set())


def _raw(server, s, body):
    r = s.post(f"{server.base_url}/updateinstance", json={"span_annotations": [], **body})
    assert r.status_code == 200, r.text


class TestALabelAndTheBoxAreNeverBothStored:
    """Any writer can send both (MCP sends labels alone or the box alone);
    the page is not the only client."""

    def test_both_in_one_save_keeps_the_label(self, server):
        s = _session(server, "both_user")
        iid = _current(server, s)
        _raw(server, s, {"instance_id": iid, "annotations": {"topics:::sport": "true"},
                         "nothing_schemas": ["topics"]})
        assert _topics("both_user", iid) == ({"sport"}, set())

    def test_the_box_alone_clears_stored_labels(self, server):
        s = _session(server, "box_after_user")
        iid = _current(server, s)
        _save(server, s, iid, ["sport"], [])
        # What MCP sends for nothing_here only: no cleared_schemas.
        _raw(server, s, {"instance_id": iid, "annotations": {}, "nothing_schemas": ["topics"]})
        assert _topics("box_after_user", iid) == (set(), {"topics"})

    def test_a_label_alone_drops_a_stored_tick(self, server):
        s = _session(server, "label_after_user")
        iid = _current(server, s)
        _save(server, s, iid, [], ["topics"])
        # MCP answers only: no nothing_schemas key at all.
        _raw(server, s, {"instance_id": iid, "annotations": {"topics:::politics": "true"}})
        assert _topics("label_after_user", iid) == ({"politics"}, set())
