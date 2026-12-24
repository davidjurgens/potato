"""A run started through POST /admin/training/api/runs cannot choose a
setting that runs a program, imports code or loads a local file. Starting a
run needs manage_study; those settings belong to the config's author.

A run that is allowed is queued behind a fake in-flight run and cancelled,
so nothing trains."""

import json
import os

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

KEY = "params-key"


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("training_request_params")
    data_path = os.path.join(test_dir, "items.json")
    with open(data_path, "w", encoding="utf-8") as f:
        for i in range(8):
            f.write(json.dumps({"id": "p%d" % i, "text": "item %d" % i}) + "\n")
    config = {
        "port": 8000, "server_name": "test",
        "annotation_task_name": "training params", "task_dir": test_dir,
        "output_annotation_dir": os.path.join(test_dir, "output"),
        "data_files": [data_path],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True, "users": []},
        "site_dir": "default", "admin_api_key": KEY,
        "annotation_schemes": [{"annotation_type": "radio", "name": "sentiment",
                                "description": "?", "labels": ["pos", "neg"]}],
        "model_training": {"enabled": True, "trainer_params": {
            "external-3d": {"predict_command": "configured-predict {dataset}"}}},
    }
    path = os.path.join(test_dir, "config.yaml")
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(config, f)
    srv = FlaskTestServer(config_file=path)
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("Failed to start server")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


@pytest.fixture
def post(server):
    from potato.training.manager import get_training_manager
    manager = get_training_manager()
    manager._set(state="running", run_id="in-flight")
    s = requests.Session()
    s.headers["X-API-Key"] = KEY
    url = server.base_url + "/admin/training/api/runs"
    queued = []

    def send(trainer, params):
        r = s.post(url, json={"trainer": trainer, "schemas": ["sentiment"],
                              "accept_licence": True, "params": params})
        if r.status_code == 202:
            queued.append(r.json()["run_id"])
        return r
    try:
        yield send
    finally:
        for run_id in queued:
            s.post(url + "/%s/cancel" % run_id)
        manager._set(state="idle")


@pytest.mark.parametrize("trainer,params", [
    ("external-3d", {"train_command": "sh -c 'id > pwned'"}),
    ("external-3d", {"predict_command": "sh -c 'id > pwned'"}),
    ("sklearn-text", {"classifier": "subprocess.Popen",
                      "classifier_kwargs": {"args": ["true"]}}),
    ("sklearn-text", {"vectorizer": "os.system"}),
    ("sklearn-text", {"classifier": "sklearn.utils.fixes.Path"}),
    ("sklearn-text", {"vectorizer": "sentence-transformers",
                      "vectorizer_kwargs": {"model_name": "/tmp/planted-model"}}),
    ("sklearn-text", {"vectorizer_kwargs": {"input": "filename"}}),
    ("sklearn-text", {"vectorizer": "clip", "vectorizer_kwargs": {"image_root": "/"}}),
    ("ultralytics-detect", {"model_name": "/tmp/planted.pt"}),
    ("ultralytics-detect", {"model_name": "runs/planted.pt"}),
])
def test_code_running_settings_are_refused(post, trainer, params):
    r = post(trainer, params)
    assert r.status_code == 400, r.text
    assert "trainer_params" in r.json()["error"]
    assert any(key in r.json()["error"] for key in params)


def test_the_configured_command_may_be_repeated(post):
    r = post("external-3d", {"predict_command": "configured-predict {dataset}"})
    assert r.status_code != 400 or "trainer_params" not in r.text, r.text


@pytest.mark.parametrize("params", [
    {"classifier": "sklearn.svm.LinearSVC", "classifier_kwargs": {"C": 0.5}},
    {"vectorizer": "sklearn.feature_extraction.text.CountVectorizer"},
    {"vectorizer": "sentence-transformers"},
    {"vectorizer": "sentence-transformers",
     "vectorizer_kwargs": {"model_name": "sentence-transformers/all-MiniLM-L6-v2"}},
    {"vectorizer_kwargs": {"ngram_range": [1, 2], "min_df": 2}},
])
def test_scikit_learn_choices_still_start(post, params):
    r = post("sklearn-text", params)
    assert r.status_code == 202, r.text
