"""A training question whose gold answer is a set of spans.

Training grading read labels only. Spans are stored apart from labels, so a
span scheme's answer never reached the grader and a question whose answer was
spans could not be passed: only {"nothing_here": true} worked. Spans are now
graded by overlap, label for label, with no extras, as drawn shapes are.
"""

import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import create_test_config, create_test_data_file, create_test_directory

PEOPLE = {"annotation_type": "span", "name": "people", "description": "Mark people",
          "labels": ["PER", "ORG"]}
Q1 = "Ada Lovelace met Charles Babbage."
Q2 = "The vote was postponed by Parliament."
QUESTIONS = [
    {"id": "t1", "text": Q1, "correct_answers": {"people": [
        {"label": "PER", "text": "Ada Lovelace"},
        {"label": "PER", "start": 16, "end": 31}]}},
    {"id": "t2", "text": Q2, "correct_answers": {"people": [
        {"label": "ORG", "text": "Parliament"}]}},
]


@pytest.fixture
def server():
    d = create_test_directory("training_span_grading")
    create_test_data_file(d, [{"id": f"item_{i}", "text": f"Item {i}"} for i in range(1, 3)])
    with open(os.path.join(d, "training_data.json"), "w") as f:
        json.dump({"training_instances": QUESTIONS}, f)
    cfg = create_test_config(d, [PEOPLE], data_files=["test_data.jsonl"],
                             annotation_task_name="training_span_grading",
                             phases={"order": ["training", "annotation"],
                                     "training": {"type": "training"}},
                             additional_config={"training": {
                                 "enabled": True, "data_file": "training_data.json",
                                 "passing_criteria": {"min_correct": 2},
                                 "failure_action": "move_to_done",
                                 "feedback": {"allow_retry": False}}})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9946), config_file=cfg)
    assert srv.start()
    yield srv
    srv.stop()


def _login(srv, user):
    s = requests.Session()
    s.post(f"{srv.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{srv.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{srv.base_url}/annotate")
    return s


def _span(text, words, label):
    start = text.index(words)
    return {"schema": "people", "name": label, "title": label, "start": start,
            "end": start + len(words), "value": words}


def _answer(s, srv, spans):
    r = s.post(f"{srv.base_url}/updateinstance", json={
        "instance_id": "__phase_page__", "annotations": {}, "span_annotations": spans})
    assert r.status_code == 200, r.text
    s.post(f"{srv.base_url}/annotate", json={"action": "next_instance",
                                             "instance_id": "__phase_page__"})


def _training(user):
    from potato.user_state_management import get_user_state_manager
    return get_user_state_manager().get_user_state(user).get_training_state()


def test_the_gold_spans_given_as_words_become_offsets(server):
    from potato.flask_server import get_training_correct_answers
    gold = get_training_correct_answers("t1")["people"]
    assert gold[0] == {"label": "PER", "start": 0, "end": 12, "field": ""}


def test_marking_the_right_spans_passes(server):
    s = _login(server, "marker")
    _answer(s, server, [_span(Q1, "Ada Lovelace", "PER"), _span(Q1, "Charles Babbage", "PER")])
    _answer(s, server, [_span(Q2, "Parliament", "ORG")])
    assert _training("marker").passed


def test_a_close_span_still_counts(server):
    s = _login(server, "close")
    # "Lovelace" alone covers 8 of 12 characters of the gold span.
    _answer(s, server, [_span(Q1, "Lovelace", "PER"), _span(Q1, "Charles Babbage", "PER")])
    _answer(s, server, [_span(Q2, "Parliament", "ORG")])
    assert _training("close").passed


@pytest.mark.parametrize("case,first", list(enumerate([
    [_span(Q1, "Ada Lovelace", "PER")],                                       # one missed
    [_span(Q1, "Ada Lovelace", "ORG"), _span(Q1, "Charles Babbage", "PER")],  # wrong label
    [_span(Q1, "Ada Lovelace", "PER"), _span(Q1, "Charles Babbage", "PER"),
     _span(Q1, "met", "PER")],                                                # an extra
    [_span(Q1, "Ada", "PER"), _span(Q1, "Charles Babbage", "PER")],          # too little overlap
])))
def test_a_wrong_set_of_spans_fails_the_question(server, case, first):
    user = f"wrong{case}"
    s = _login(server, user)
    _answer(s, server, first)
    training = _training(user)
    assert not training.passed
    assert training.get_mistakes_for_question("t1") >= 1 or training.failed


def test_the_next_question_starts_without_the_last_ones_spans(server):
    s = _login(server, "carry")
    _answer(s, server, [_span(Q1, "Ada Lovelace", "PER"), _span(Q1, "Charles Babbage", "PER")])
    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state("carry")
    assert state._phase_page_spans() == {}
