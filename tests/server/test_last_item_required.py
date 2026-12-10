"""
The last item cannot end the study while it owes a required answer.

An item counts as annotated once autosave stores any answer on it. On the last
item, /annotate saw "no remaining assignments" and finished the study before
the Next handler checked the required questions. So answering one question on
the last item and pressing Next (or reloading) ended the study with a required
span unanswered. The browser cannot catch a span, so nothing stopped it.

Also covered: a span answers only its own scheme on a running server, and a
required pure_display never blocks.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

ITEMS = [{"id": "a", "text": "Alice met Bob."}, {"id": "b", "text": "Carol met Dave."}]
SCHEMES = [
    {"annotation_type": "pure_display", "name": "note", "description": "Read it.",
     "required": True},
    {"annotation_type": "span", "name": "ents", "description": "Mark people",
     "labels": ["PER"], "required": True},
    {"annotation_type": "radio", "name": "stance", "description": "A meeting?",
     "labels": ["meet", "other"], "required": True},
]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("last_item_required")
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
    current = s.get(f"{server.base_url}/api/current_instance").json()
    return (current.get("data") or {}).get("id") or current.get("instance_id")


def _answer(server, s, iid, span=True):
    body = {"instance_id": iid, "annotations": {"stance:::meet": "meet"},
            "span_annotations": []}
    if span:
        body["span_annotations"] = [{"schema": "ents", "name": "PER", "title": "PER",
                                     "start": 0, "end": 5, "value": "Alice"}]
    r = s.post(f"{server.base_url}/updateinstance", json=body)
    assert r.status_code == 200, r.text


def _next(server, s):
    return s.post(f"{server.base_url}/annotate", json={"action": "next_instance"})


def _phase(server, user):
    from potato.user_state_management import get_user_state_manager
    return get_user_state_manager().get_user_state(user).get_phase()


def test_last_item_without_its_span_does_not_finish(server):
    user = "last_item_user"
    s = _session(server, user)
    first = _current(server, s)
    _answer(server, s, first)
    assert _next(server, s).status_code == 200
    last = _current(server, s)
    assert last != first

    # The radio is answered (and autosaved); the required span is not.
    _answer(server, s, last, span=False)
    refused = _next(server, s)
    assert refused.status_code == 400, refused.text[:300]
    assert refused.json()["unsatisfied_schemas"] == ["ents"]

    # A reload does not finish it either.
    s.get(f"{server.base_url}/annotate")
    assert _phase(server, user).value == "annotation"
    assert _current(server, s) == last

    # With the span, Next finishes the study; the required pure_display
    # never blocked anything.
    _answer(server, s, last)
    assert _next(server, s).status_code == 200
    assert _phase(server, user).value != "annotation"


def test_a_span_does_not_answer_the_radio(server):
    s = _session(server, "span_only_user")
    iid = _current(server, s)
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": iid, "annotations": {},
        "span_annotations": [{"schema": "ents", "name": "PER", "title": "PER",
                              "start": 0, "end": 5, "value": "Alice"}]})
    assert r.status_code == 200, r.text
    refused = _next(server, s)
    assert refused.status_code == 400
    assert refused.json()["unsatisfied_schemas"] == ["stance"]
