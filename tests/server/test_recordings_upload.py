"""
Server: what /recordings/api/upload accepts for a record_audio scheme.

The review found it stored takes for items that do not exist, HTML sent as
audio/wav, a NaN duration, and every old take forever, and it left
allow_rerecord and min_seconds to the page.
"""

import io
import os
import uuid

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import cleanup_test_directory, create_test_data_file, create_test_directory

WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 64


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("recordings_upload")
    data_file = create_test_data_file(test_dir, [{"id": "p1", "text": "Say it."},
                                                 {"id": "p2", "text": "Again."}])
    abs_dir = os.path.abspath(test_dir)
    port = find_free_port(preferred_port=9403)
    config = {
        "annotation_task_name": "Recordings", "task_dir": abs_dir,
        "data_files": [os.path.basename(data_file)],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "output_annotation_dir": os.path.join(abs_dir, "output"),
        "require_password": False, "authentication": {"method": "in_memory"},
        "persist_sessions": False, "port": port, "secret_key": "recordings-upload",
        "user_config": {"allow_all_users": True, "users": []},
        "annotation_schemes": [
            {"annotation_type": "record_audio", "name": "take", "description": "d",
             "max_seconds": 10, "min_seconds": 1},
            {"annotation_type": "record_audio", "name": "once", "description": "d",
             "allow_rerecord": False},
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
    srv.out_dir = config["output_annotation_dir"]
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


@pytest.fixture
def s(server):
    session = requests.Session()
    user = f"rec_{uuid.uuid4().hex[:8]}"
    session.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    session.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    session.get(f"{server.base_url}/annotate")
    session.headers["Origin"] = server.base_url
    return session


def _upload(server, s, data=WEBM, mime="audio/webm", instance="p1", schema="take", duration="2.5"):
    return s.post(f"{server.base_url}/recordings/api/upload",
                  data={"instance_id": instance, "schema": schema, "duration": duration},
                  files={"audio": ("take", io.BytesIO(data), mime)})


def test_a_take_is_stored(server, s):
    r = _upload(server, s)
    assert r.status_code == 200, r.text
    assert r.json()["duration"] == 2.5


@pytest.mark.parametrize("kwargs, status", [
    ({"instance": "nope"}, 404),
    ({"data": b"<html><script>x</script></html>", "mime": "audio/wav"}, 415),
    ({"duration": "nan"}, 400),
    ({"duration": "-5"}, 400),
    ({"duration": "0.5"}, 400),      # under min_seconds
    ({"duration": "30"}, 400),       # over max_seconds
])
def test_bad_uploads_are_refused(server, s, kwargs, status):
    assert _upload(server, s, **kwargs).status_code == status


def test_allow_rerecord_false_is_enforced(server, s):
    assert _upload(server, s, schema="once").status_code == 200
    assert _upload(server, s, schema="once").status_code == 409


def test_only_the_latest_three_takes_are_kept(server, s):
    files = [_upload(server, s, instance="p2").json()["file"] for _ in range(5)]
    folder = os.path.join(server.out_dir, "recordings", files[0].split("/")[0])
    kept = sorted(n for n in os.listdir(folder) if n.startswith("p2__"))
    assert kept == sorted(f.split("/")[1] for f in files[-3:])


def test_an_answer_naming_someone_elses_recording_is_refused(server, s):
    other = _upload(server, s).json()
    s2 = requests.Session()
    s2.post(f"{server.base_url}/register", data={"email": "mallory_rec", "pass": "pw"})
    s2.post(f"{server.base_url}/auth", data={"email": "mallory_rec", "pass": "pw"})
    s2.get(f"{server.base_url}/annotate")
    import json as _json
    r = s2.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "p1", "annotations": {"take:recording": _json.dumps(other)}})
    assert r.status_code == 400, r.text
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "p1", "annotations": {"take:recording": _json.dumps(other)}})
    assert r.status_code == 200, r.text
