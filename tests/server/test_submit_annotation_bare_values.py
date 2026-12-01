"""
Server: a bare value posted to /submit_annotation (``{"schema": "value"}``) is
stored under the label the annotation page saves for that scheme type.

The route used to file every bare string under ``text_box``. A ranking order
posted that way landed in a row the ranking widget, the exporters and the
ranking checks never read, and an order /updateinstance refuses was stored.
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
        "annotation_task_name": "Submit annotation bare values",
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
        "secret_key": "test-secret-submit-bare",
        "user_config": {"allow_all_users": True, "users": []},
        "annotation_schemes": [
            {"annotation_type": "ranking", "name": "pick", "description": "Pick",
             "labels": ["A", "B", "C", "D", "E"], "top_k": 3, "allow_ties": True},
            {"annotation_type": "radio", "name": "sentiment", "description": "Sentiment",
             "labels": ["positive", "negative"]},
            {"annotation_type": "likert", "name": "clarity", "description": "Clarity",
             "size": 5, "min_label": "low", "max_label": "high"},
            {"annotation_type": "text", "name": "feedback", "description": "Feedback"},
            {"annotation_type": "hierarchical_multiselect", "name": "codes", "description": "Codes",
             "taxonomy": {"Place": ["Paris", "Rome"], "Thing": ["Cup"]}},
        ],
    }
    path = os.path.join(abs_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.dump(config, f)
    return path


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("submit_annotation_bare_values")
    data_file = create_test_data_file(test_dir, [
        {"id": str(i), "text": f"Item {i}."} for i in range(1, 4)])
    port = find_free_port(preferred_port=9371)
    srv = FlaskTestServer(port=port, config_file=_config(test_dir, data_file, port))
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


@pytest.fixture
def s(server):
    session = requests.Session()
    user = f"bare_{uuid.uuid4().hex[:8]}"
    session.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    session.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    session.get(f"{server.base_url}/annotate")
    return session


def _submit(server, s, annotations):
    return s.post(f"{server.base_url}/submit_annotation",
                  json={"instance_id": "1", "annotations": annotations})


def _stored(server, s):
    r = s.get(f"{server.base_url}/get_annotations", params={"instance_id": "1"})
    assert r.status_code == 200
    return r.json().get("label_values") or {}


class TestRanking:
    def test_a_bare_order_is_stored_as_the_rank_order(self, server, s):
        r = _submit(server, s, {"pick": "C,A=B"})
        assert r.status_code == 200, r.text
        assert _stored(server, s).get("pick") == {"rank_order": "C,A=B"}

    def test_a_list_is_joined_into_the_order(self, server, s):
        r = _submit(server, s, {"pick": ["C", "A", "B"]})
        assert r.status_code == 200, r.text
        assert _stored(server, s).get("pick") == {"rank_order": "C,A,B"}

    @pytest.mark.parametrize("order", ["C,Z", "C,C", "A,B,C,D"])
    def test_an_order_updateinstance_refuses_is_refused_and_the_old_one_kept(
            self, server, s, order):
        assert _submit(server, s, {"pick": "B,A"}).status_code == 200
        r = _submit(server, s, {"pick": order})
        assert r.status_code == 400, r.text
        assert _stored(server, s).get("pick") == {"rank_order": "B,A"}

    def test_the_nested_form_is_checked_too(self, server, s):
        r = _submit(server, s, {"pick": {"rank_order": "C,Z"}})
        assert r.status_code == 400, r.text
        assert "pick" not in _stored(server, s)


class TestOtherTypes:
    def test_radio_stores_the_option_name(self, server, s):
        assert _submit(server, s, {"sentiment": "negative"}).status_code == 200
        assert _stored(server, s).get("sentiment") == {"negative": "negative"}

    def test_likert_stores_the_point(self, server, s):
        assert _submit(server, s, {"clarity": 4}).status_code == 200
        assert _stored(server, s).get("clarity") == {"4": "4"}

    def test_text_still_stores_text_box(self, server, s):
        assert _submit(server, s, {"feedback": "Looks fine."}).status_code == 200
        assert _stored(server, s).get("feedback") == {"text_box": "Looks fine."}

    def test_a_label_the_radio_does_not_have_is_refused(self, server, s):
        r = _submit(server, s, {"sentiment": "neutral"})
        assert r.status_code == 400
        assert "sentiment" not in _stored(server, s)

    def test_a_bare_value_for_a_type_without_a_bare_form_is_refused(self, server, s):
        r = _submit(server, s, {"codes": "Paris"})
        assert r.status_code == 400
        assert "/updateinstance" in r.json()["message"]
        assert "codes" not in _stored(server, s)

    def test_a_bare_number_for_an_undefined_scheme_is_refused(self, server, s):
        r = _submit(server, s, {"feedback": "kept?", "no_such_scheme": 3})
        assert r.status_code == 400
        assert "no_such_scheme" in r.json()["message"]
        assert "feedback" not in _stored(server, s)

    def test_one_refused_entry_stores_nothing_from_the_save(self, server, s):
        r = _submit(server, s, {"feedback": "kept?", "pick": "C,Z"})
        assert r.status_code == 400
        stored = _stored(server, s)
        assert "feedback" not in stored and "pick" not in stored
