"""
The study does not finish while an earlier item owes a required answer.

An item counts as annotated once autosave stores any answer on it, and go_to
checks only the item being left. So: answer item 1, answer part of item 2, go
back to item 1, jump to item 3 and finish it, press Next. The study finished
with item 2's required span unanswered. Now Next takes the annotator to item 2
instead. Found by potato-skill in review.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

ITEMS = [{"id": "a", "text": "Alice met Bob."}, {"id": "b", "text": "Carol met Dave."},
         {"id": "c", "text": "Erin met Frank."}]
SCHEMES = [
    {"annotation_type": "span", "name": "ents", "description": "Mark people",
     "labels": ["PER"], "required": True},
    {"annotation_type": "radio", "name": "stance", "description": "A meeting?",
     "labels": ["meet", "other"], "required": True},
]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("skipped_item_required")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(test_dir, SCHEMES, data_files=[data_file])
    srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def test_finishing_takes_the_annotator_to_the_skipped_item(server):
    from potato.user_state_management import get_user_state_manager

    user = "skipper"
    base = server.base_url
    s = requests.Session()
    s.post(f"{base}/register", data={"email": user, "pass": "pw"})
    s.post(f"{base}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{base}/annotate")
    state = get_user_state_manager().get_user_state(user)

    def current():
        data = s.get(f"{base}/api/current_instance").json()
        return (data.get("data") or {}).get("id") or data.get("instance_id")

    def save(iid, span=True):
        body = {"instance_id": iid, "annotations": {"stance:::meet": "meet"},
                "span_annotations": []}
        if span:
            body["span_annotations"] = [{"schema": "ents", "name": "PER", "title": "PER",
                                         "start": 0, "end": 5, "value": "Alice"}]
        assert s.post(f"{base}/updateinstance", json=body).status_code == 200

    def nav(action, **extra):
        return s.post(f"{base}/annotate", json={"action": action, **extra})

    first = current()
    save(first)
    assert nav("next_instance").status_code == 200
    second = current()
    save(second, span=False)               # the radio only: item 2 owes its span
    assert nav("prev_instance").status_code == 200
    assert current() == first
    assert nav("go_to", go_to=2).status_code == 200   # past item 2
    third = current()
    assert third not in (first, second)
    save(third)

    assert nav("next_instance").status_code == 200
    assert state.get_phase().value == "annotation", "the study finished"
    assert current() == second

    # Item 2 answered: Next goes on to item 3, which is done, and the next
    # Next finishes.
    save(second)
    assert nav("next_instance").status_code == 200
    assert current() == third
    nav("next_instance")
    assert state.get_phase().value != "annotation"
