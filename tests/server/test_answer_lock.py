"""
Server: lock_after_answer. A locked answer cannot change through any writer.

SpeechArenaBench locks an overall choice permanently before revealing a second
phase. Hiding the first question was possible with display_logic; nothing
stopped the annotator, or a script, from changing the answer afterwards.
"""

import os
import uuid

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import cleanup_test_directory, create_test_data_file, create_test_directory


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("answer_lock_server")
    data_file = create_test_data_file(test_dir, [
        {"id": str(i), "text": f"Clip pair {i}."} for i in range(1, 4)])
    abs_dir = os.path.abspath(test_dir)
    port = find_free_port(preferred_port=9374)
    config = {
        "annotation_task_name": "Answer lock",
        "task_dir": abs_dir,
        "data_files": [os.path.basename(data_file)],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "output_annotation_dir": os.path.join(abs_dir, "output"),
        "require_password": False,
        "authentication": {"method": "in_memory"},
        "persist_sessions": False,
        "port": port,
        "secret_key": "answer-lock-test",
        "user_config": {"allow_all_users": True, "users": []},
        "annotation_schemes": [
            {"annotation_type": "radio", "name": "overall", "description": "Which is better?",
             "labels": ["A", "B", "Tie"], "lock_after_answer": True},
            {"annotation_type": "multiselect", "name": "reasons", "description": "Why?",
             "labels": ["clarity", "naturalness"],
             "display_logic": {"show_when": [{"schema": "overall", "operator": "not_empty"}]}},
            {"annotation_type": "text", "name": "notes", "description": "Notes"},
        ],
    }
    os.makedirs(config["output_annotation_dir"], exist_ok=True)
    path = os.path.join(abs_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.dump(config, f)
    srv = FlaskTestServer(port=port, config_file=path)
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


@pytest.fixture
def s(server):
    session = requests.Session()
    user = f"lock_{uuid.uuid4().hex[:8]}"
    session.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    session.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    session.get(f"{server.base_url}/annotate")
    return session


def _save(server, s, annotations, **extra):
    return s.post(f"{server.base_url}/updateinstance",
                  json={"instance_id": "1", "annotations": annotations, **extra})


def _lock(server, s, schema="overall"):
    return s.post(f"{server.base_url}/api/answer_locks",
                  json={"instance_id": "1", "schema": schema})


def _stored(server, s):
    r = s.get(f"{server.base_url}/get_annotations", params={"instance_id": "1"})
    return r.json().get("label_values") or {}


def test_a_scheme_without_an_answer_cannot_be_locked(server, s):
    r = _lock(server, s)
    assert r.status_code == 409
    assert s.get(f"{server.base_url}/api/answer_locks",
                 params={"instance_id": "1"}).json()["locked"] == []


def test_a_scheme_without_the_option_cannot_be_locked(server, s):
    assert _save(server, s, {"notes:text_box": "hi"}).status_code == 200
    assert _lock(server, s, "notes").status_code == 400


def test_a_locked_answer_refuses_a_change_from_the_page_format(server, s):
    assert _save(server, s, {"overall:A": "A"}).status_code == 200
    r = _lock(server, s)
    assert r.status_code == 200, r.text
    assert r.json()["locked"] == ["overall"]

    r = _save(server, s, {"overall:B": "B", "notes:text_box": "changed my mind"})
    assert r.status_code == 409
    assert "locked" in r.json()["message"]
    stored = _stored(server, s)
    assert stored.get("overall") == {"A": "A"}
    assert "notes" not in stored, "a refused save wrote part of the page"


def test_the_same_answer_and_other_schemes_still_save(server, s):
    _save(server, s, {"overall:A": "A"})
    _lock(server, s)
    r = _save(server, s, {"overall:A": "A", "reasons:clarity": "clarity"})
    assert r.status_code == 200, r.text
    r = _save(server, s, {"reasons:naturalness": "naturalness"})   # page leaves locked schemes out
    assert r.status_code == 200, r.text
    stored = _stored(server, s)
    assert stored["overall"] == {"A": "A"}
    assert stored["reasons"] == {"naturalness": "naturalness"}


def test_clearing_a_locked_scheme_is_refused(server, s):
    _save(server, s, {"overall:A": "A"})
    _lock(server, s)
    r = _save(server, s, {}, cleared_schemas=["overall"])
    assert r.status_code == 409
    assert _stored(server, s)["overall"] == {"A": "A"}


def test_submit_annotation_cannot_change_it_either(server, s):
    _save(server, s, {"overall:A": "A"})
    _lock(server, s)
    r = s.post(f"{server.base_url}/submit_annotation",
               json={"instance_id": "1", "annotations": {"overall": "B"}})
    assert r.status_code == 409
    assert _stored(server, s)["overall"] == {"A": "A"}


def test_the_legacy_one_input_format_cannot_change_it(server, s):
    _save(server, s, {"overall:A": "A"})
    _lock(server, s)
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "1", "schema": "overall", "type": "label",
        "state": [{"name": "B", "value": "B"}]})
    assert r.status_code == 409
    assert _stored(server, s)["overall"] == {"A": "A"}


def test_a_lock_is_per_item(server, s):
    _save(server, s, {"overall:A": "A"})
    _lock(server, s)
    r = s.post(f"{server.base_url}/updateinstance",
               json={"instance_id": "2", "annotations": {"overall:B": "B"}})
    assert r.status_code == 200
    r = s.post(f"{server.base_url}/updateinstance",
               json={"instance_id": "2", "annotations": {"overall:A": "A"}})
    assert r.status_code == 200


def test_the_legacy_format_cannot_clear_it(server, s):
    """A clear in the one-input format erased a locked answer and left the
    item unanswerable (every later save got a 409)."""
    _save(server, s, {"overall:A": "A"})
    _lock(server, s)
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "1", "schema": "overall", "type": "label",
        "state": [{"name": "A", "value": ""}]})
    assert r.status_code == 409
    assert _stored(server, s)["overall"] == {"A": "A"}
