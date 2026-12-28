"""
A real restart: start `potato start` as its own process, annotate, stop it,
start it again on the same output directory, and look.

No earlier test started a server twice on one output directory, so anything
held only in memory looked persistent.
"""

import json
import os
import signal
import subprocess
import sys
import time

import pytest
import requests

from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# Chosen in _start. A fixed port let another test's server answer the
# readiness probe, and the webhook post then got that server's 404.
PORT = None
BASE = None

CONFIG = """
annotation_task_name: Restart test
task_dir: .
output_annotation_dir: annotation_output
data_files: [data/items.jsonl]
item_properties: {id_key: id, text_key: text}
user_config: {allow_all_users: true, users: []}
require_password: false
assignment_strategy: fixed_order
admin_api_key: restartkey
trace_ingestion: {enabled: true, api_key: tracekey}
annotation_schemes:
- {annotation_type: radio, name: ok, description: pick, labels: [good, bad]}
"""


def _start(task_dir):
    global PORT, BASE
    PORT = find_free_port()
    BASE = f"http://127.0.0.1:{PORT}"
    log = open(os.path.join(task_dir, "server.log"), "a")
    proc = subprocess.Popen(
        [sys.executable, os.path.join(REPO, "potato", "flask_server.py"), "start",
         "config.yaml", "-p", str(PORT), "--host", "127.0.0.1"],
        cwd=task_dir, env=dict(os.environ, PYTHONPATH=REPO), stdout=log, stderr=subprocess.STDOUT)
    for _ in range(120):
        if proc.poll() is not None:
            pytest.fail("server exited at start; see " + os.path.join(task_dir, "server.log"))
        try:
            requests.get(BASE + "/", timeout=1)
            return proc
        except requests.RequestException:
            time.sleep(0.5)
    proc.kill()
    pytest.fail("server did not start; see " + os.path.join(task_dir, "server.log"))


def _stop(proc):
    proc.send_signal(signal.SIGINT)
    try:
        proc.wait(15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _login(name):
    s = requests.Session()
    s.post(BASE + "/register", data={"email": name, "pass": "pw"}, timeout=5)
    s.post(BASE + "/auth", data={"email": name, "pass": "pw"}, timeout=5)
    s.get(BASE + "/annotate", timeout=5)
    return s


def _state(task_dir, user):
    with open(os.path.join(task_dir, "annotation_output", user, "user_state.json")) as f:
        return json.load(f)


@pytest.fixture(scope="module")
def task_dir():
    d = create_test_directory("tg2_restart")
    os.makedirs(os.path.join(d, "data"), exist_ok=True)
    with open(os.path.join(d, "data", "items.jsonl"), "w") as f:
        f.write(json.dumps({"id": "s0", "text": "static item"}) + "\n")
    with open(os.path.join(d, "config.yaml"), "w") as f:
        f.write(CONFIG)
    return d


def test_ingested_traces_are_still_there_after_a_restart(task_dir):
    proc = _start(task_dir)
    try:
        for tid in ("t1", "t2"):
            r = requests.post(BASE + "/api/traces/webhook", headers={"X-API-Key": "tracekey"},
                              json={"id": tid, "task_description": f"trace {tid}",
                                    "steps": [{"action": "x", "observation": "y"}]})
            assert r.status_code < 300, r.text
        s = _login("u1")
        for _ in range(3):
            iid = s.get(BASE + "/api/current_instance").json()["instance_id"]
            s.post(BASE + "/updateinstance",
                   json={"instance_id": iid, "annotations": {"ok:good": "good"}})
            s.post(BASE + "/annotate", data={"action": "next_instance"})
        before = _state(task_dir, "u1")["instance_id_ordering"]
        assert len(before) == 3, before
    finally:
        _stop(proc)

    proc = _start(task_dir)
    try:
        s = _login("u1")
        s.post(BASE + "/updateinstance", json={"instance_id": "s0", "annotations": {"ok:bad": "bad"}})
        after = _state(task_dir, "u1")["instance_id_ordering"]
        assert after == before
        assert set(_state(task_dir, "u1")["instance_id_to_label_to_value"]) == set(before)
    finally:
        _stop(proc)


FOLDER_CONFIG = CONFIG.replace(
    "data_files: [data/items.jsonl]",
    "data_directory: incoming\nwatch_data_directory: true").replace(
    "trace_ingestion: {enabled: true, api_key: tracekey}\n", "")


@pytest.fixture
def folder_study():
    """A study fed by a watched directory: make(ids, extra config lines)."""
    d = create_test_directory("tg2_restart_folder")

    def make(iids, extra=""):
        with open(os.path.join(d, "config.yaml"), "w") as f:
            f.write(FOLDER_CONFIG + extra)
        _add_file(d, "batch1", iids)
        return d

    yield make
    cleanup_test_directory(d)


def _add_file(task_dir, name, iids):
    os.makedirs(os.path.join(task_dir, "incoming"), exist_ok=True)
    with open(os.path.join(task_dir, "incoming", name + ".jsonl"), "w") as f:
        f.writelines(json.dumps({"id": i, "text": "text of " + i}) + "\n" for i in iids)


def _answer(s, iid):
    assert s.get(BASE + "/api/current_instance").json()["instance_id"] == iid
    r = s.post(BASE + "/updateinstance", json={"instance_id": iid, "annotations": {"ok:good": "good"}})
    assert r.status_code == 200, r.text


def _finished(s):
    return "Thank" in s.get(BASE + "/annotate").text


# The directory was loaded after the annotators, so its items did not exist
# yet when their queues and answers were read back.

def test_a_restart_keeps_the_queue_of_a_watched_directory(folder_study):
    d = folder_study(["a", "b", "c", "d", "e"], "per_annotator_quota: {default: 3}\n")
    proc = _start(d)
    try:
        _answer(_login("u1"), "a")
    finally:
        _stop(proc)
    assert _state(d, "u1")["instance_id_ordering"] == ["a", "b", "c"]
    _add_file(d, "batch0", ["new"])  # first in the pool: a refilled queue starts with it
    proc = _start(d)
    try:
        s = _login("u1")
        s.post(BASE + "/annotate", data={"action": "next_instance"})
        _answer(s, "b")
        assert _state(d, "u1")["instance_id_ordering"] == ["a", "b", "c"]
        assert set(_state(d, "u1")["instance_id_to_label_to_value"]) == {"a", "b"}
    finally:
        _stop(proc)


def test_a_restart_does_not_give_out_an_item_that_has_its_annotators(folder_study):
    d = folder_study(["a", "b"], "num_annotators_per_item: 1\n")
    proc = _start(d)
    try:
        u1, u2 = _login("u1"), _login("u2")
        _answer(u2, "b")
        _answer(u1, "a")
        assert _finished(u1) and _finished(u2)
    finally:
        _stop(proc)
    proc = _start(d)
    try:
        assert _finished(_login("u1"))
    finally:
        _stop(proc)


def test_a_file_added_during_a_restart_reaches_who_had_finished(folder_study):
    d = folder_study(["a"])
    proc = _start(d)
    try:
        s = _login("u1")
        _answer(s, "a")
        assert _finished(s)
    finally:
        _stop(proc)
    _add_file(d, "batch2", ["later"])
    proc = _start(d)
    try:
        s = _login("u1")
        _answer(s, "later")
        assert _finished(s)
    finally:
        _stop(proc)
