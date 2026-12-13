"""
task.completed timing and the annotation webhook payload, on a served app.

- task.completed compared the items assigned so far with the items annotated.
  Items are handed out a few at a time on navigation, so under most
  strategies it fired on every save from the third item on. It now fires
  once, when the annotator has nothing left to do.
- annotation.created/updated sent a flat merge of raw keys (a multiselect
  could not say which labels were chosen), a schema_name nothing set, and no
  spans; a span-only item was always "created".
"""

import time

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager
from tests.server.test_webhooks_integration import _Receiver

SCHEMES = [
    {"annotation_type": "multiselect", "name": "topics", "description": "Topics",
     "labels": ["price", "quality", "service"]},
    {"annotation_type": "span", "name": "people", "description": "People", "labels": ["PER"]},
]


@pytest.fixture(scope="module")
def receiver():
    rec = _Receiver()
    rec.start()
    yield rec
    rec.stop()


@pytest.fixture(scope="module")
def server(receiver):
    extra = {
        "assignment_strategy": "random",
        "max_annotations_per_user": 4,
        "webhooks": {"enabled": True, "endpoints": [{
            "name": "rec", "url": f"http://127.0.0.1:{receiver.port}/hook",
            "events": ["*"], "active": True, "timeout_seconds": 5}]},
    }
    with TestConfigManager("webhook_completion", SCHEMES, num_instances=8,
                           additional_config=extra) as cfg:
        srv = FlaskTestServer(port=find_free_port(), config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("server did not start")
        import potato.webhooks as wh
        if wh._EMITTER is not None:
            wh._EMITTER.stop()
            wh._EMITTER = None
        from potato.server_utils.config_module import config as global_config
        wh.init_webhook_emitter(global_config)
        yield srv
        if wh._EMITTER is not None:
            wh._EMITTER.stop()
            wh._EMITTER = None
        srv.stop()


def _login(server, name):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": name, "pass": "x", "action": "signup"})
    s.post(f"{server.base_url}/auth", data={"email": name, "pass": "x", "action": "login"})
    s.get(f"{server.base_url}/annotate")
    return s


def _current(s, server):
    return s.get(f"{server.base_url}/api/current_instance").json().get("instance_id")


def _events(receiver, name, user):
    return [e for e in receiver.events_of(name) if (e["data"] or {}).get("user_id") == user]


def test_task_completed_waits_for_the_last_item(server, receiver):
    s = _login(server, "pacer")
    for n in range(4):
        iid = _current(s, server)
        s.post(f"{server.base_url}/updateinstance", json={
            "instance_id": iid, "annotations": {"topics:::price": "price"}})
        time.sleep(0.4)
        if n < 3:
            assert not _events(receiver, "task.completed", "pacer"), (
                f"task.completed fired after item {n + 1} of 4")
            s.post(f"{server.base_url}/annotate", json={"action": "next_instance"})
    deadline = time.time() + 6
    while not _events(receiver, "task.completed", "pacer") and time.time() < deadline:
        time.sleep(0.1)
    assert len(_events(receiver, "task.completed", "pacer")) == 1
    # A re-save of the last item does not send it again.
    s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": _current(s, server), "annotations": {"topics:::quality": "quality"}})
    time.sleep(0.8)
    assert len(_events(receiver, "task.completed", "pacer")) == 1


def test_the_payload_is_the_documented_shape_with_spans(server, receiver):
    s = _login(server, "shaper")
    iid = _current(s, server)
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": iid,
        "annotations": {"topics:::price": "price", "topics:::service": "service"},
        "span_annotations": [{"schema": "people", "name": "PER", "title": "PER",
                              "start": 0, "end": 4, "value": "Item"}]})
    assert r.status_code == 200, r.text
    deadline = time.time() + 6
    while not _events(receiver, "annotation.created", "shaper") and time.time() < deadline:
        time.sleep(0.1)
    data = _events(receiver, "annotation.created", "shaper")[-1]["data"]
    assert data["annotations"]["topics"] == {"price": "price", "service": "service"}
    assert [(sp["schema"], sp["name"], sp["start"], sp["end"]) for sp in data["spans"]] == \
        [("people", "PER", 0, 4)]
    assert "schema_name" not in data


def test_a_span_only_resave_is_an_update(server, receiver):
    s = _login(server, "spanner")
    iid = _current(s, server)
    span = {"schema": "people", "name": "PER", "title": "PER", "start": 0, "end": 4,
            "value": "Item"}
    s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": iid, "annotations": {}, "span_annotations": [span]})
    time.sleep(0.4)
    s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": iid, "annotations": {}, "span_annotations": [dict(span, end=3)]})
    deadline = time.time() + 6
    while not _events(receiver, "annotation.updated", "spanner") and time.time() < deadline:
        time.sleep(0.1)
    assert _events(receiver, "annotation.updated", "spanner")
