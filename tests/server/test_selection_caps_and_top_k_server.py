"""
Server: `max_selections` refusals on /updateinstance, and ranking `top_k` /
`allow_ties` answers stored and read back.

A save past a multiselect or hierarchical_multiselect cap is answered 400
before anything is written: the stored answer is the one from before the
refused save. A ranking with top_k stores the ranked labels only, and a tie
is stored with "=".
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
        "annotation_task_name": "Caps and top-k",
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
        "secret_key": "test-secret-caps",
        "user_config": {"allow_all_users": True, "users": []},
        "annotation_schemes": [
            {"annotation_type": "multiselect", "name": "topics", "description": "Topics",
             "labels": ["sports", "politics", "science", "arts"], "max_selections": 2,
             "has_free_response": {"instruction": "Other"}},
            {"annotation_type": "hierarchical_multiselect", "name": "codes", "description": "Codes",
             "taxonomy": {"Place": ["Paris, France", "Rome"], "Thing": ["Cup"]},
             "max_selections": 2},
            {"annotation_type": "ranking", "name": "pick", "description": "Pick",
             "labels": ["A", "B", "C", "D", "E"], "top_k": 3, "allow_ties": True},
        ],
    }
    path = os.path.join(abs_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.dump(config, f)
    return path


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("selection_caps_top_k_server")
    data_file = create_test_data_file(test_dir, [
        {"id": str(i), "text": f"Item {i}."} for i in range(1, 4)])
    port = find_free_port(preferred_port=9361)
    srv = FlaskTestServer(port=port, config_file=_config(test_dir, data_file, port))
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server):
    s = requests.Session()
    user = f"caps_{uuid.uuid4().hex[:8]}"
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _save(server, s, annotations, **extra):
    return s.post(f"{server.base_url}/updateinstance",
                  json={"instance_id": "1", "annotations": annotations, **extra})


def _stored(server, s, schema):
    r = s.get(f"{server.base_url}/get_annotations", params={"instance_id": "1"})
    assert r.status_code == 200
    return (r.json().get("label_values") or {}).get(schema, {})


def test_a_multiselect_save_within_the_cap_is_stored(server):
    s = _session(server)
    r = _save(server, s, {"topics:::sports": "sports", "topics:::arts": "arts",
                          "topics:::free_response": "chess"})
    assert r.status_code == 200, r.text
    assert set(_stored(server, s, "topics")) == {"sports", "arts", "free_response"}


def test_a_multiselect_save_past_the_cap_is_refused_and_nothing_changes(server):
    s = _session(server)
    assert _save(server, s, {"topics:::sports": "sports"}).status_code == 200
    r = _save(server, s, {"topics:::sports": "sports", "topics:::politics": "politics",
                          "topics:::science": "science"})
    assert r.status_code == 400
    assert "at most 2" in r.json()["message"]
    # The refusal came before the pre-clear: the earlier answer is intact.
    assert _stored(server, s, "topics") == {"sports": "sports"}


def test_the_legacy_one_label_format_is_capped_on_what_is_stored(server):
    s = _session(server)
    assert _save(server, s, {"topics:::sports": "sports", "topics:::arts": "arts"}).status_code == 200
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "1", "schema": "topics", "type": "label",
        "state": [{"name": "science", "value": "science"}]})
    assert r.status_code == 400
    assert set(_stored(server, s, "topics")) == {"sports", "arts"}


def test_hierarchical_multiselect_is_capped_on_the_server_too(server):
    s = _session(server)
    ok = _save(server, s, {"codes:::selected_labels": "Paris, France,Rome"})
    assert ok.status_code == 200, ok.text
    r = _save(server, s, {"codes:::selected_labels": "Paris, France,Rome,Cup"})
    assert r.status_code == 400
    assert _stored(server, s, "codes") == {"selected_labels": "Paris, France,Rome"}


def test_a_ranking_top_k_answer_with_a_tie_is_stored_as_sent(server):
    s = _session(server)
    r = _save(server, s, {"pick:::rank_order": "C,A=E"})
    assert r.status_code == 200, r.text
    assert _stored(server, s, "pick") == {"rank_order": "C,A=E"}


def test_the_annotation_page_renders_the_two_zones(server):
    s = _session(server)
    page = s.get(f"{server.base_url}/annotate").text
    assert 'data-top-k="3"' in page and "ranking-pool" in page
    assert 'data-max-selections="2"' in page


@pytest.mark.parametrize("order, why", [
    ("Z,Y,X", "no option"),
    ("A,A,A", "more than once"),
    ("A,B,C,D,E", "ranks your top 3"),
    ("C,,A,", "empty place"),
])
def test_a_ranking_order_the_page_could_not_build_is_refused(server, order, why):
    """The page builds only valid orders; other writers' were stored as sent."""
    s = _session(server)
    assert _save(server, s, {"pick:::rank_order": "C,A"}).status_code == 200
    r = _save(server, s, {"pick:::rank_order": order})
    assert r.status_code == 400
    assert why in r.json()["message"]
    assert _stored(server, s, "pick") == {"rank_order": "C,A"}


def test_a_partial_ranking_is_stored_while_the_annotator_builds_it(server):
    s = _session(server)
    assert _save(server, s, {"pick:::rank_order": "C"}).status_code == 200
    assert _stored(server, s, "pick") == {"rank_order": "C"}


def test_the_legacy_one_label_format_checks_the_ranking_too(server):
    s = _session(server)
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "1", "schema": "pick", "type": "label",
        "state": [{"name": "rank_order", "value": "A,A"}]})
    assert r.status_code == 400
