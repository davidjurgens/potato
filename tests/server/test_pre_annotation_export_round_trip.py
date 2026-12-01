"""
Stage 1's answers seed stage 2's form.

Stage 1 is a real ``annotation_output`` with three annotators. ``python -m
potato.export --format pre_annotation`` turns it into stage 2's
``pre_annotation.predictions_file``; stage 2's annotation page must then come
up with every answer already filled in, and ``/api/spans`` must hand the span
manager the spans.
"""

import json
import os
import subprocess
import sys

import pytest
import requests
import yaml
from bs4 import BeautifulSoup

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory
from tests.unit.test_pre_annotation_exporter import (ITEMS, SCHEMES, TEXT_1,
                                                     write_annotation_output)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STAGE_2_SCHEMES = [s for s in SCHEMES if s["name"] not in ("pick", "two_boxes")]


def _write_items(path, items):
    with open(path, "w") as f:
        for item in items:
            f.write(json.dumps(item) + "\n")


@pytest.fixture(scope="module")
def stages():
    root = create_test_directory("pre_annotation_round_trip")
    stage1 = os.path.join(root, "stage1")
    stage2 = os.path.join(root, "stage2")
    os.makedirs(os.path.join(stage1, "data"))
    os.makedirs(os.path.join(stage2, "data"))

    _write_items(os.path.join(stage1, "data", "items.jsonl"), ITEMS.values())
    write_annotation_output(os.path.join(stage1, "annotation_output"))
    with open(os.path.join(stage1, "config.yaml"), "w") as f:
        yaml.safe_dump({
            "annotation_task_name": "stage 1", "task_dir": ".",
            "data_files": ["data/items.jsonl"],
            "item_properties": {"id_key": "id", "text_key": "text"},
            "output_annotation_dir": "annotation_output",
            "annotation_schemes": SCHEMES}, f)

    exported = subprocess.run(
        [sys.executable, "-m", "potato.export",
         "--config", os.path.join(stage1, "config.yaml"),
         "--format", "pre_annotation", "--output", os.path.join(stage2, "data")],
        cwd=REPO, capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": REPO})
    assert exported.returncode == 0, exported.stdout + exported.stderr
    assert "stage_2_config" in exported.stdout

    # Stage 2 reviews the one item every scheme answered on.
    _write_items(os.path.join(stage2, "data", "items.jsonl"), [ITEMS["i1"]])
    config = {
        "port": 8000, "server_name": "test", "annotation_task_name": "stage 2",
        "task_dir": stage2, "output_annotation_dir": os.path.join(stage2, "output"),
        "data_files": [os.path.join(stage2, "data", "items.jsonl")],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True, "users": []},
        "site_dir": "default",
        "pre_annotation": {"enabled": True,
                           "predictions_file": "data/predictions.json"},
        "annotation_schemes": STAGE_2_SCHEMES,
    }
    config_path = os.path.join(stage2, "config.yaml")
    with open(config_path, "w") as f:
        yaml.safe_dump(config, f)
    server = FlaskTestServer(config_file=config_path)
    if not server.start():
        cleanup_test_directory(root)
        pytest.fail("Failed to start the stage-2 server")
    yield server, stage2
    server.stop()
    cleanup_test_directory(root)


@pytest.fixture(scope="module")
def page(stages):
    server, _ = stages
    session = requests.Session()
    session.post(f"{server.base_url}/register",
                 data={"email": "reviewer", "pass": "pw", "action": "signup"})
    session.post(f"{server.base_url}/auth",
                 data={"email": "reviewer", "pass": "pw", "action": "login"})
    response = session.get(f"{server.base_url}/annotate")
    assert response.status_code == 200
    return session, BeautifulSoup(response.text, "html.parser")


def _checked(soup, schema):
    return sorted(i.get("label_name") for i in soup.find_all("input", {"schema": schema})
                  if i.has_attr("checked") and i.get("type") in ("radio", "checkbox"))


def test_the_export_file_is_what_stage_2_reads(stages):
    _, stage2 = stages
    with open(os.path.join(stage2, "data", "predictions.json")) as f:
        predictions = json.load(f)
    assert predictions["i1"]["sentiment"] == "positive"
    assert os.path.exists(os.path.join(stage2, "data", "README.txt"))


def test_choices_are_checked(page):
    _, soup = page
    assert _checked(soup, "sentiment") == ["positive"]
    assert _checked(soup, "topics") == ["news"]
    assert _checked(soup, "stance") == ["Agree"]


def test_an_unlabelled_likert_is_checked(page):
    """The seed is the scale point. It used to be stored under the label
    "slider", which no likert input carries, so the scale came up blank."""
    _, soup = page
    assert _checked(soup, "quality") == ["4"]


def test_numbers_and_text_are_filled_in(page):
    _, soup = page
    slider = soup.find("input", {"name": "score:::slider"})
    assert slider is not None and slider.get("value") == "7"
    assert slider.get("data-server-set") == "true"
    number = soup.find("input", {"name": "count:::number"})
    assert number is not None and number.get("value") == "5"
    note = soup.find(["textarea", "input"], {"name": "note:::text_box"})
    assert note is not None
    assert (note.string if note.name == "textarea" else note.get("value")) == "Looks fine."


def test_spans_reach_the_span_manager(stages, page):
    server, _ = stages
    session, _ = page
    data = session.get(f"{server.base_url}/api/spans/i1").json()
    spans = sorted((s["start"], s["end"], s["label"]) for s in data["spans"])
    assert spans == [(0, 4, "ORG"), (11, 23, "PER")]
    assert [TEXT_1[a:b] for a, b, _ in spans] == ["Acme", "Ada Lovelace"]
