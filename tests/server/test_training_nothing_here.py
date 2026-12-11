"""A training question whose gold answer is "Nothing to mark here".

Grading read labels only, and the answer is kept apart from them
(schemas/nothing_option.py), so a question with nothing to mark could not be
written: no trainee answer could match it. A gold answer of
``{"nothing_here": true}`` is right when the box is ticked and nothing is
marked.
"""

import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import create_test_config, create_test_data_file, create_test_directory

PEOPLE = {"annotation_type": "span", "name": "people", "description": "Mark people",
          "labels": ["PER"], "required": True}
NOTHING = {"nothing_here": True}
QUESTIONS = [
    {"id": "t1", "text": "The vote was postponed.", "correct_answers": {"people": NOTHING},
     "explanation": "No person is named."},
    {"id": "t2", "text": "Rain fell all day.", "correct_answers": {"people": NOTHING},
     "explanation": "No person is named."},
]


@pytest.fixture
def server():
    d = create_test_directory("training_nothing_here")
    create_test_data_file(d, [{"id": f"item_{i}", "text": f"Item {i}"} for i in range(1, 3)])
    with open(os.path.join(d, "training_data.json"), "w") as f:
        json.dump({"training_instances": QUESTIONS}, f)
    cfg = create_test_config(d, [PEOPLE], data_files=["test_data.jsonl"],
                             annotation_task_name="training_nothing_here",
                             phases={"order": ["training", "annotation"],
                                     "training": {"type": "training"}},
                             additional_config={"training": {
                                 "enabled": True, "data_file": "training_data.json",
                                 "passing_criteria": {"min_correct": 2},
                                 "failure_action": "move_to_done",
                                 "feedback": {"allow_retry": False}}})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9940), config_file=cfg)
    assert srv.start()
    yield srv
    srv.stop()


def _login(srv, user):
    s = requests.Session()
    s.post(f"{srv.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{srv.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{srv.base_url}/annotate")
    return s


def _answer(s, srv, nothing):
    r = s.post(f"{srv.base_url}/updateinstance", json={
        "instance_id": "__phase_page__", "annotations": {},
        "nothing_schemas": ["people"] if nothing else []})
    assert r.status_code == 200, r.text
    s.post(f"{srv.base_url}/annotate", json={"action": "next_instance",
                                             "instance_id": "__phase_page__"})


def _training(user):
    from potato.user_state_management import get_user_state_manager
    return get_user_state_manager().get_user_state(user).get_training_state()


def test_ticking_nothing_here_passes(server):
    s = _login(server, "ticker")
    page = s.get(f"{server.base_url}/annotate").text
    assert 'class="nothing-here-checkbox"' in page
    _answer(s, server, nothing=True)
    _answer(s, server, nothing=True)
    assert _training("ticker").passed


def test_leaving_it_unticked_is_wrong(server):
    s = _login(server, "blank")
    _answer(s, server, nothing=False)
    training = _training("blank")
    assert not training.passed
    assert training.get_mistakes_for_question("t1") >= 1 or training.failed

