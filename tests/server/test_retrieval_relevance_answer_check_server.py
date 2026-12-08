"""Server: a retrieval_relevance answer is checked against the item on save.

The grades are labels the retrieval metrics score against, so a grade for a
document the item did not retrieve, or one outside the scheme's scale, is
refused with 400 on both /updateinstance formats and nothing is written.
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


def _config(test_dir, data_file, port):
    abs_dir = os.path.abspath(test_dir)
    out = os.path.join(abs_dir, "output")
    os.makedirs(out, exist_ok=True)
    config = {
        "annotation_task_name": "Retrieval relevance answer check",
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
        "secret_key": "test-secret-retrel",
        "user_config": {"allow_all_users": True, "users": []},
        "annotation_schemes": [
            {"annotation_type": "retrieval_relevance", "name": "doc_rel",
             "description": "Grade each document",
             "grades": ["no", "partly", "yes"]},
        ],
    }
    path = os.path.join(abs_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.dump(config, f)
    return path


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("retrieval_relevance_answer_check")
    items = [{"id": "1", "text": "Q",
              "retrieval": [{"kind": "document", "stage": "retrieved", "ranked": True,
                             "status": "available", "query": "q", "run_id": "",
                             "items": [{"id": "doc-a", "content": "A"},
                                       {"id": "doc-b", "content": "B"}]}]}]
    data_file = create_test_data_file(test_dir, items)
    port = find_free_port(preferred_port=9387)
    srv = FlaskTestServer(port=port, config_file=_config(test_dir, data_file, port))
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server):
    s = requests.Session()
    user = f"retrel_{uuid.uuid4().hex[:8]}"
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _answer(grades):
    return json.dumps({"v": 1, "kind": "retrieval_relevance", "relevance": grades})


def _save(server, s, value):
    return s.post(f"{server.base_url}/updateinstance",
                  json={"instance_id": "1", "annotations": {"doc_rel:::doc_rel": value}})


def _stored(server, s):
    r = s.get(f"{server.base_url}/get_annotations", params={"instance_id": "1"})
    assert r.status_code == 200
    return (r.json().get("label_values") or {}).get("doc_rel", {})


def test_grades_for_retrieved_documents_are_stored(server):
    s = _session(server)
    good = _answer({"doc-a": 2, "doc-b": 0})
    r = _save(server, s, good)
    assert r.status_code == 200, r.text
    assert _stored(server, s) == {"doc_rel": good}


@pytest.mark.parametrize("bad", [
    _answer({"doc-zzz": 1}),          # a document this item did not retrieve
    _answer({"doc-a": 3}),            # above the three-grade scale
    _answer({"doc-a": True}),         # a boolean read as 1
    json.dumps({"relevance": {"doc-a": 1}}),  # not a relevance answer
    "hello",
])
def test_an_answer_that_does_not_fit_the_item_is_refused(server, bad):
    s = _session(server)
    earlier = _answer({"doc-b": 1})
    assert _save(server, s, earlier).status_code == 200
    r = _save(server, s, bad)
    assert r.status_code == 400, r.text
    assert _stored(server, s) == {"doc_rel": earlier}


def test_the_one_label_format_is_checked_too(server):
    s = _session(server)
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "1", "schema": "doc_rel", "type": "label",
        "state": [{"name": "doc_rel", "value": _answer({"doc-zzz": 1})}]})
    assert r.status_code == 400, r.text
    assert _stored(server, s) == {}
