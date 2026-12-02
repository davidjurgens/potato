"""Server: /updateinstance checks an affect_grid answer as MCP does.

An affect_grid save of a point off the pad, a non-numeric axis or a value that
is not a point used to be stored with 200; "hello" then made the affect_points
export come out empty. The check MCP ran (point_problems) now runs on every web
save path, through selection_caps.JSON_ANSWER_TYPES.
"""

import os
import uuid

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import cleanup_test_directory, create_test_data_file, create_test_directory


def _config(test_dir, data_file, port):
    abs_dir = os.path.abspath(test_dir)
    out = os.path.join(abs_dir, "output")
    os.makedirs(out, exist_ok=True)
    config = {
        "annotation_task_name": "Affect grid answer check",
        "task_dir": abs_dir,
        "data_files": [os.path.basename(data_file)],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "output_annotation_dir": out,
        "require_password": False,
        "authentication": {"method": "in_memory"},
        "persist_sessions": False,
        "debug": False,
        "port": port,
        "host": "0.0.0.0",
        "secret_key": "test-secret-affect",
        "user_config": {"allow_all_users": True, "users": []},
        "annotation_schemes": [
            {"annotation_type": "affect_grid", "name": "affect",
             "description": "How does it feel?"},
        ],
    }
    path = os.path.join(abs_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.dump(config, f)
    return path


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("affect_grid_answer_check")
    data_file = create_test_data_file(test_dir, [
        {"id": str(i), "text": f"Item {i}."} for i in range(1, 3)])
    port = find_free_port(preferred_port=9371)
    srv = FlaskTestServer(port=port, config_file=_config(test_dir, data_file, port))
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server):
    s = requests.Session()
    user = f"affect_{uuid.uuid4().hex[:8]}"
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _save(server, s, annotations):
    return s.post(f"{server.base_url}/updateinstance",
                  json={"instance_id": "1", "annotations": annotations})


def _stored(server, s):
    r = s.get(f"{server.base_url}/get_annotations", params={"instance_id": "1"})
    assert r.status_code == 200
    return (r.json().get("label_values") or {}).get("affect", {})


def test_a_point_on_the_pad_is_stored(server):
    s = _session(server)
    r = _save(server, s, {"affect:::affect": '{"x":0.4,"y":-0.2}'})
    assert r.status_code == 200, r.text
    assert _stored(server, s) == {"affect": '{"x":0.4,"y":-0.2}'}


@pytest.mark.parametrize("bad", [
    '{"x":3,"y":0}',          # off the default -1..1 pad
    '{"x":"a","y":0}',        # not a number
    "hello",                  # not a point
    '{"trace":[]}',           # a blob under the point's label
    '{"x":true,"y":0}',       # a boolean read as 1
    '{"x":"0.5","y":"0.1"}',  # numbers as strings
])
def test_a_value_that_is_not_a_point_on_the_pad_is_refused(server, bad):
    s = _session(server)
    assert _save(server, s, {"affect:::affect": '{"x":0.1,"y":0.1}'}).status_code == 200
    r = _save(server, s, {"affect:::affect": bad})
    assert r.status_code == 400, r.text
    # Refused before anything is written: the earlier answer is intact.
    assert _stored(server, s) == {"affect": '{"x":0.1,"y":0.1}'}


@pytest.mark.parametrize("blob, ok", [
    ('{}', True),  # the page's "cleared" value
    ('{"trace":[[0.0,0.1,0.2],[0.1,0.12,0.2]],"final":{"x":0.12,"y":0.2}}', True),
    ('{"trace":[[0.0,5,0.2]]}', False),
    ('{"trace":[[0.0,"x",0.2]]}', False),
    ('not json', False),
])
def test_the_trace_blob_is_checked(server, blob, ok):
    s = _session(server)
    r = _save(server, s, {"affect:::affect": '{"x":0.1,"y":0.1}', "affect:::_data": blob})
    assert (r.status_code == 200) is ok, r.text


def test_the_one_label_format_is_checked_too(server):
    s = _session(server)
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "1", "schema": "affect", "type": "label",
        "state": [{"name": "affect", "value": "hello"}]})
    assert r.status_code == 400, r.text
    assert _stored(server, s) == {}
