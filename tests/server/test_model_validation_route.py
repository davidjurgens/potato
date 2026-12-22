"""/admin/model-validation and its run list, on a live server.

Two people label items a model pre-annotated; the report scores the model
against each of them and them against each other. The page needs the admin
key, refuses a bad n_boot, names an unknown run, and renders as HTML.
"""

import json

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file, create_test_directory)

SCHEMES = [{"annotation_type": "radio", "name": "sentiment", "description": "d",
            "labels": ["positive", "negative", "neutral"]},
           # Required, so it offers "Nothing to mark here".
           {"annotation_type": "span", "name": "ner", "description": "d", "labels": ["PER", "LOC"],
            "label_requirement": {"required": True}},
           {"annotation_type": "spatial_annotation", "name": "objs", "description": "d",
            "labels": ["Car"], "tools": ["cuboid_3d"]}]


def car(x, conf=None):
    out = {"type": "cuboid_3d", "label": "Car", "coordinates": {
        "center": [x, 0, 0.8], "size": [4, 2, 1.5], "rotation": [0, 0, 0, 1]}}
    if conf is not None:
        out["confidence"] = conf
    return out


# 3D boxes on a1 and a2: both people put the car at x=10; the model is exact
# on a1 and 1.5 m off on a2.
CARS = {"a1": [car(10, 0.9)], "a2": [car(11.5, 0.8)], "a3": [], "a4": []}


def span(start, end, label):
    return {"start": start, "end": end, "label": label}


# Sentiment: the model is right on a1, a2; wrong on a3, a4.
# Spans: the model matches both people on a1 and a3 (a3: nobody marked
# anything), one of the two on a2 and a4.
SPAN_PREDS = {"a1": [span(0, 4, "PER")], "a2": [span(5, 7, "LOC")], "a3": [], "a4": [span(0, 4, "PER")]}
ITEMS = [{"id": iid, "text": f"Item {iid}", "genre": genre,
          "predictions": {"sentiment": {"label": pred, "confidence": conf}, "ner": SPAN_PREDS[iid],
                          "objs": CARS[iid]}}
         for iid, pred, conf, genre in (("a1", "positive", 0.9, "news"), ("a2", "negative", 0.8, "news"),
                                        ("a3", "neutral", 0.6, "fiction"), ("a4", "positive", 0.7, "fiction"))]
PEOPLE = {"u1": {"a1": "positive", "a2": "negative", "a3": "negative", "a4": "negative"},
          "u2": {"a1": "positive", "a2": "negative", "a3": "negative", "a4": "neutral"}}
SPANS = {"u1": {"a1": [span(0, 4, "PER")], "a2": [span(5, 7, "LOC")]},
         "u2": {"a1": [span(0, 4, "PER")], "a2": [span(5, 7, "PER")], "a4": [span(0, 4, "PER")]}}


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
                    "instance_id": iid, "annotations": dict(
                        {f"sentiment:::{label}": "true"},
                        **({"objs:::_data": json.dumps([car(10)])} if iid in ("a1", "a2") else {})),
                    "span_annotations": [
                        {"schema": "ner", "name": sp["label"], "title": sp["label"],
                         "start": sp["start"], "end": sp["end"], "value": sp["label"]}
                        for sp in SPANS[user].get(iid, [])],
                    # The radio is on the page too, so "no spans" is said
                    # with the scheme's nothing-here box.
                    "nothing_schemas": [] if SPANS[user].get(iid) else ["ner"]})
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


def test_spans_are_scored_with_span_f1(server):
    r = _get(server, "/admin/model-validation", n_boot=0, scheme="ner")
    assert r.status_code == 200, r.text
    s = r.json()["schemes"]["ner"]
    assert s["family"] == "span" and s["n_items_with_people"] == 4
    # Exact item match: a1 1, a2 .5, a3 1 (both empty), a4 .5.
    assert s["model_accuracy"] == pytest.approx(0.75)
    assert s["ceiling_accuracy"] == pytest.approx(0.5)
    exact = s["detail"]["span_f1"]["exact"]
    # tp 1 + .5 + 0 + .5 = 2; predicted 1 + 1 + 0 + 1 = 3; reference 1 + 1 + 0 + .5.
    assert exact["model_vs_people"]["precision"] == pytest.approx(2 / 3)
    assert exact["model_vs_people"]["recall"] == pytest.approx(2 / 2.5)
    page = _get(server, "/admin/model-validation", format="html", n_boot=0, scheme="ner").text
    assert "Span F1" in page and "Overlapping" in page and "People F1" in page


def test_a_labelling_engine_source_is_a_run(server):
    """Runs last: it adds the engine database the earlier tests do without."""
    import os
    from potato.labeling_engine.model.records import Prediction, SourceVersion
    from potato.labeling_engine.store import EngineStore
    assert _get(server, "/admin/model-validation", run="engine:").status_code == 400
    r = _get(server, "/admin/model-validation", run="engine:nope")
    assert r.status_code == 404 and "nope" in r.json()["error"]
    store = EngineStore(os.path.dirname(os.path.abspath(server.temp_config_file)))
    sv = SourceVersion(source_id="served-model", kind="endpoint", model="m",
                       endpoint_type="endpoint", revision="r1")
    store.register_source_version(sv)
    store.add_predictions([Prediction(iid, "sentiment", sv.version_id, "negative",
                                      raw_conf=0.8) for iid in ("a1", "a2", "a3", "a4")])
    runs = _get(server, "/admin/api/model-validation/runs").json()["runs"]
    assert f"engine:{sv.version_id}" in [x["key"] for x in runs]
    r = _get(server, "/admin/model-validation", run=f"engine:{sv.version_id}", n_boot=0)
    assert r.status_code == 200, r.text
    s = r.json()["schemes"]["sentiment"]
    # Each person said negative on a2 and a3; u1 on a4 too: (1 + 1 + 0.5 + 0) / 4.
    assert s["model_accuracy"] == pytest.approx(0.625)
    page = _get(server, "/admin/model-validation", run=f"engine:{sv.version_id}",
                format="html", n_boot=0)
    assert page.status_code == 200 and "served-model" in page.text


def test_3d_boxes_get_the_nuscenes_measures_on_the_page(server):
    r = _get(server, "/admin/model-validation", n_boot=0, scheme="objs")
    assert r.status_code == 200, r.text
    n = r.json()["schemes"]["objs"]["detail"]["nuscenes"]
    # 0 m on a1 (score 0.9), 1.5 m on a2 (0.8). The running mean, read
    # at the recall points as nuScenes does: 0 up to recall 0.5, then rising
    # linearly to 0.75 (mean 0.3825): (40 * 0 + 50 * 0.3825) / 90.
    assert n["ate"] == pytest.approx(50 * 0.3825 / 90)
    page = _get(server, "/admin/model-validation", format="html", n_boot=0, scheme="objs")
    assert page.status_code == 200
    assert "<h3>3D boxes</h3>" in page.text and "0.21 m" in page.text
