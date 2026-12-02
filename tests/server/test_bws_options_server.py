"""
Server: a bws scheme over each item's own options (options_field).

LitEval asks for the best and worst translation of one paragraph, and AbsVis
and the Visual Aesthetic Benchmark for the best and worst of a few images.
The tuple generator drew random tuples from the whole pool and replaced the
items, so none of these could be set up.
"""

import json
import os
import re
import uuid

import pytest
import requests
import yaml

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import cleanup_test_directory, create_test_data_file, create_test_directory

ADMIN_KEY = "bws-options-admin-key"
ITEMS = [
    {"id": "p1", "text": "Source paragraph one.",
     "translations": [{"id": "sysA", "text": "Translation A1"}, {"id": "sysB", "text": "Translation B1"},
                      {"id": "sysC", "text": "Translation C1"}]},
    {"id": "p2", "text": "Source paragraph two.",
     "translations": [{"id": "sysC", "text": "Translation C2"}, {"id": "sysA", "text": "Translation A2"},
                      {"id": "sysB", "text": "Translation B2"}]},
]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("bws_options_server")
    data_file = create_test_data_file(test_dir, ITEMS)
    abs_dir = os.path.abspath(test_dir)
    port = find_free_port(preferred_port=9391)
    config = {
        "annotation_task_name": "BWS options",
        "task_dir": abs_dir,
        "data_files": [os.path.basename(data_file)],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "output_annotation_dir": os.path.join(abs_dir, "output"),
        "require_password": False,
        "authentication": {"method": "in_memory"},
        "persist_sessions": False,
        "port": port,
        "secret_key": "bws-options",
        "admin_api_key": ADMIN_KEY,
        "user_config": {"allow_all_users": True, "users": []},
        "annotation_schemes": [
            {"annotation_type": "bws", "name": "quality", "description": "Translations",
             "options_field": "translations", "tuple_size": 4},
        ],
    }
    os.makedirs(config["output_annotation_dir"], exist_ok=True)
    path = os.path.join(abs_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.dump(config, f)
    srv = FlaskTestServer(port=port, config_file=path)
    srv.config_path = path
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server):
    session = requests.Session()
    user = f"bws_{uuid.uuid4().hex[:8]}"
    session.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    session.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    return session


def test_the_page_gets_the_items_options_and_keeps_the_items_text(server):
    page = _session(server).get(f"{server.base_url}/annotate").text
    match = re.search(r'<script[^>]*id="bws_items"[^>]*>(.*?)</script>', page, re.S)
    assert match, "no bws_items on the page"
    items = json.loads(match.group(1))
    assert [i["source_id"] for i in items] in (["sysA", "sysB", "sysC"], ["sysC", "sysA", "sysB"])
    assert "Source paragraph" in page


def test_scoring_counts_options_by_their_id_across_items(server):
    for _annotator in range(2):
        s = _session(server)
        s.get(f"{server.base_url}/annotate")
        # p1: A=sysA, C=sysC; p2: B=sysA, A=sysC. sysA is best both times.
        for instance_id, (best, worst) in zip(("p1", "p2"), (("A", "C"), ("B", "A"))):
            r = s.post(f"{server.base_url}/updateinstance", json={
                "instance_id": instance_id,
                "annotations": {"quality:best": best, "quality:worst": worst}})
            assert r.status_code == 200, r.text
    r = requests.post(f"{server.base_url}/admin/api/bws_scoring/generate",
                      headers={"X-API-Key": ADMIN_KEY})
    assert r.status_code == 200, r.text
    scores = {row["item_id"]: row for row in r.json()["scores"]}
    assert set(scores) == {"sysA", "sysB", "sysC"}
    assert scores["sysA"]["score"] > scores["sysB"]["score"] > scores["sysC"]["score"]


def test_the_scoring_cli_reads_what_the_server_saved(server, tmp_path):
    """`python -m potato.bws_scoring` read {output_dir}/{annotator}.jsonl,
    which Potato does not write, so it never found an annotation. It now
    reads each annotator's user_state.json and agrees with the admin tab.
    Runs after the test above, which saved two annotators' answers."""
    r = requests.post(f"{server.base_url}/admin/api/bws_scoring/generate",
                      headers={"X-API-Key": ADMIN_KEY})
    admin = {row["item_id"]: row["score"] for row in r.json()["scores"]}
    cli = _cli_scores(server.config_path, str(tmp_path / "scores.tsv"))
    assert set(cli) == set(admin) == {"sysA", "sysB", "sysC"}
    for item_id, score in admin.items():
        assert cli[item_id] == pytest.approx(score, abs=1e-6)

@pytest.mark.parametrize("best, worst", [("A", "A"), ("D", "A"), ("sysA", "B")])
def test_a_best_or_worst_that_is_not_an_option_is_refused(server, best, worst):
    """These were all stored with 200, and scoring counted A=A as both."""
    s = _session(server)
    s.get(f"{server.base_url}/annotate")
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "p1", "annotations": {"quality:best": best, "quality:worst": worst}})
    assert r.status_code == 400, r.text
    r = s.post(f"{server.base_url}/submit_annotation", json={
        "instance_id": "p1", "annotations": {"quality": {"best": best, "worst": worst}}})
    assert r.status_code == 400, r.text


def test_the_one_input_format_is_checked_against_what_is_stored(server):
    s = _session(server)
    s.get(f"{server.base_url}/annotate")
    assert s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "p1", "annotations": {"quality:best": "A"}}).status_code == 200
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "p1", "schema": "quality", "type": "label",
        "state": [{"name": "worst", "value": "A"}]})
    assert r.status_code == 400, r.text

def _cli_scores(config_path, out_path):
    """Run `python -m potato.bws_scoring` from another directory, as a person
    would, and read the TSV it writes."""
    import csv
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "-m", "potato.bws_scoring", "--config",
                        os.path.abspath(config_path), "--output", out_path],
                       capture_output=True, text=True, timeout=120, cwd="/")
    assert r.returncode == 0, r.stdout + r.stderr
    with open(out_path, newline="") as f:
        return {row["item_id"]: float(row["score"]) for row in csv.DictReader(f, delimiter="\t")}
