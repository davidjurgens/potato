"""/admin/model-validation and its run list, on a live server.

Two people label items a model pre-annotated; the report scores the model
against each of them and them against each other. The page needs the admin
key, refuses a bad n_boot, names an unknown run, and renders as HTML.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file, create_test_directory)

SCHEMES = [{"annotation_type": "radio", "name": "sentiment", "description": "d",
            "labels": ["positive", "negative", "neutral"]}]
# The model is right on a1, a2; wrong on a3, a4.
ITEMS = [{"id": iid, "text": f"Item {iid}", "genre": genre,
          "predictions": {"sentiment": {"label": pred, "confidence": conf}}}
         for iid, pred, conf, genre in (("a1", "positive", 0.9, "news"), ("a2", "negative", 0.8, "news"),
                                        ("a3", "neutral", 0.6, "fiction"), ("a4", "positive", 0.7, "fiction"))]
PEOPLE = {"u1": {"a1": "positive", "a2": "negative", "a3": "negative", "a4": "negative"},
          "u2": {"a1": "positive", "a2": "negative", "a3": "negative", "a4": "neutral"}}


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("model_validation_route")
    try:
        create_test_data_file(test_dir, ITEMS)
        config_file = create_test_config(
            test_dir, SCHEMES, data_files=["test_data.jsonl"],
            annotation_task_name="Model validation route",
            additional_config={"pre_annotation": {"enabled": True, "field": "predictions",
                                                  "allow_modification": True}})
        srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
        if not srv.start():
            pytest.fail("server did not start")
        for user, answers in PEOPLE.items():
            s = requests.Session()
            s.post(f"{srv.base_url}/register", data={"email": user, "pass": "pw"})
            s.post(f"{srv.base_url}/auth", data={"email": user, "pass": "pw"})
            s.get(f"{srv.base_url}/annotate")
            for iid, label in answers.items():
                r = s.post(f"{srv.base_url}/updateinstance", json={
                    "instance_id": iid, "annotations": {f"sentiment:::{label}": "true"}})
                assert r.status_code == 200, r.text
        yield srv
        srv.stop()
    finally:
        cleanup_test_directory(test_dir)


def _get(server, path, **params):
    return requests.get(f"{server.base_url}{path}", params=params,
                        headers={"X-API-Key": server.admin_api_key})


def test_the_key_is_required(server):
    assert requests.get(f"{server.base_url}/admin/model-validation").status_code == 403
    assert requests.get(f"{server.base_url}/admin/api/model-validation/runs").status_code == 403


def test_the_report_scores_the_model_and_the_people(server):
    r = _get(server, "/admin/model-validation", n_boot=0, slice="genre")
    assert r.status_code == 200, r.text
    s = r.json()["schemes"]["sentiment"]
    assert s["n_items_with_people"] == 4
    assert s["model_accuracy"] == pytest.approx(0.5)
    # People agree on a1, a2, a3 and not a4.
    assert s["ceiling_accuracy"] == pytest.approx(0.75)
    assert set(s["by_slice"]["slices"]) == {"news", "fiction"}
    assert s["by_slice"]["slices"]["news"]["model_accuracy"] == 1.0


def test_the_runs_are_listed(server):
    runs = _get(server, "/admin/api/model-validation/runs").json()["runs"]
    assert [r["key"] for r in runs] == ["field:predictions"]


def test_bad_requests(server):
    assert _get(server, "/admin/model-validation", n_boot="many").status_code == 400
    r = _get(server, "/admin/model-validation", run="training:nope")
    assert r.status_code == 404 and "nope" in r.json()["error"]


def test_the_page_renders(server):
    r = _get(server, "/admin/model-validation", format="html", n_boot=0)
    assert r.status_code == 200 and "Model vs each person" in r.text
    assert "50.0%" in r.text and "75.0%" in r.text


def test_an_unknown_scheme_or_malformed_run_is_400(server):
    r = _get(server, "/admin/model-validation", scheme="nope")
    assert r.status_code == 400 and "nope" in r.json()["error"]
    assert _get(server, "/admin/model-validation", run="foo").status_code == 400
    assert _get(server, "/admin/model-validation", compare="training:").status_code == 400


def test_the_page_has_the_jsons_status(server):
    assert _get(server, "/admin/model-validation", format="html", run="training:nope").status_code == 404
    assert _get(server, "/admin/model-validation", format="html", scheme="nope").status_code == 400


def test_n_boot_is_clamped_and_says_so(server):
    r = _get(server, "/admin/model-validation", n_boot=999999).json()
    assert r["n_boot"] == 2000 and "2000 was used" in r["n_boot_note"]
    assert "n_boot_note" not in _get(server, "/admin/model-validation", n_boot=10).json()
