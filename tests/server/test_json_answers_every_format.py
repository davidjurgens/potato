"""
Server: JSON answers (tap_along here) are checked in every save format.

The one-input /updateinstance format ({"schema", "type": "label", "state"})
skipped the checks the annotations format ran, so a tap at -5 s of a type the
scheme does not have was stored with 200.
"""

import json
import os
import uuid

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import cleanup_test_directory, create_test_data_file, create_test_directory

BAD = json.dumps({"taps": [{"t": -5, "type": "zzz"}], "duration": 1})
GOOD = json.dumps({"taps": [{"t": 0.5, "type": "beat"}], "duration": 4, "plays": 1})


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("json_answers_every_format")
    data_file = create_test_data_file(test_dir, [{"id": "c1", "text": "Clip", "audio": "a.wav"}])
    abs_dir = os.path.abspath(test_dir)
    port = find_free_port(preferred_port=9415)
    config = {
        "annotation_task_name": "JSON answers", "task_dir": abs_dir,
        "data_files": [os.path.basename(data_file)],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "output_annotation_dir": os.path.join(abs_dir, "output"),
        "require_password": False, "authentication": {"method": "in_memory"},
        "persist_sessions": False, "port": port, "secret_key": "json-answers",
        "user_config": {"allow_all_users": True, "users": []},
        "annotation_schemes": [{"annotation_type": "tap_along", "name": "beats",
                                "description": "d", "source_field": "audio",
                                "tap_types": [{"name": "beat", "key": "space"}]}],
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
    user = f"json_{uuid.uuid4().hex[:8]}"
    session.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    session.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    session.get(f"{server.base_url}/annotate")
    return session


def _stored(server, s):
    r = s.get(f"{server.base_url}/get_annotations", params={"instance_id": "c1"})
    return (r.json().get("label_values") or {}).get("beats")


@pytest.mark.parametrize("payload", [
    {"instance_id": "c1", "schema": "beats", "type": "label",
     "state": [{"name": "taps", "value": BAD}]},
    {"instance_id": "c1", "annotations": {"beats:taps": BAD}},
])
def test_a_bad_answer_is_refused_in_both_formats(server, s, payload):
    r = s.post(f"{server.base_url}/updateinstance", json=payload)
    assert r.status_code == 400, r.text
    assert _stored(server, s) is None


def test_submit_annotation_checks_it_too(server, s):
    r = s.post(f"{server.base_url}/submit_annotation",
               json={"instance_id": "c1", "annotations": {"beats": {"taps": BAD}}})
    assert r.status_code == 400, r.text


def test_a_good_answer_is_stored_in_the_legacy_format(server, s):
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "c1", "schema": "beats", "type": "label",
        "state": [{"name": "taps", "value": GOOD}]})
    assert r.status_code == 200, r.text
    assert _stored(server, s) == {"taps": GOOD}


def test_submit_annotation_refuses_the_updateinstance_shape(server, s):
    r = s.post(f"{server.base_url}/submit_annotation", json={
        "instance_id": "c1", "schema": "beats", "type": "label",
        "state": [{"name": "taps", "value": GOOD}]})
    assert r.status_code == 400 and "/updateinstance" in r.json()["message"]
