"""The MONAI Label loop on a live server, against a stub MONAI Label: the
strategy picks the item, a save sends the image (no patient header) and the
label, training starts after train_after labels, the admin sees it all, and a
failing MONAI never reaches the annotator."""

import gzip
import importlib.util
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pytest
import requests

nib = pytest.importorskip("nibabel")
pytest.importorskip("pydicom")

from potato.media.volume_masks import masks_from_volume  # noqa: E402
from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.port_manager import find_free_port  # noqa: E402
from tests.helpers.test_utils import (  # noqa: E402
    cleanup_test_directory, create_test_config, create_test_data_file, create_test_directory)

GENERATOR = Path(__file__).resolve().parents[2] / "examples/image/ct-volume/generate_volume.py"
ADMIN_KEY = "monai-loop-admin-key"


class Stub(BaseHTTPRequestHandler):
    calls = []
    pick = "m2"
    fail_strategy = False
    fail_labels = False

    def _reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        url = urlsplit(self.path)
        parts = {}
        if "multipart/form-data" in (self.headers.get("Content-Type") or ""):
            boundary = self.headers["Content-Type"].split("boundary=")[1].encode()
            for part in body.split(b"--" + boundary)[1:-1]:
                head, _, payload = part.partition(b"\r\n\r\n")
                name = head.split(b'name="')[1].split(b'"')[0].decode()
                parts[name] = payload.rsplit(b"\r\n", 1)[0]
        call = {"method": self.command, "path": url.path, "query": parse_qs(url.query),
                "parts": parts, "body": body, "auth": self.headers.get("Authorization")}
        Stub.calls.append(call)
        return call

    def do_GET(self):
        call = self._record()
        if call["path"] == "/info/":
            self._reply(200, {"models": {"seg": {"labels": {"lesion": 1, "bone": 2}}}})
        elif call["path"] == "/train/":
            self._reply(200, {"id": "t1", "status": "RUNNING", "start_ts": 5})
        else:
            self._reply(404, {"detail": "not found"})

    def do_PUT(self):
        call = self._record()
        if call["path"] == "/datastore/label" and Stub.fail_labels:
            self._reply(503, {"detail": "datastore busy"})
        else:
            self._reply(200, {"image": call["query"].get("image", [""])[0]})

    def do_POST(self):
        call = self._record()
        if call["path"].startswith("/activelearning/"):
            if Stub.fail_strategy:
                self._reply(500, {"detail": "strategy crashed"})
            else:
                self._reply(200, {"id": Stub.pick})
        elif call["path"] == "/train/seg":
            self._reply(200, {"id": "t1"})
        else:
            self._reply(404, {})

    def log_message(self, *a):
        pass


def _calls(path, method=None):
    return [c for c in list(Stub.calls) if c["path"] == path
            and (method is None or c["method"] == method)]


def _wait_for(predicate, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


@pytest.fixture(scope="module")
def server():
    Stub.calls = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    test_dir = create_test_directory("monai_loop_server")
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = Path(test_dir)
    gen.main()
    data = create_test_data_file(test_dir, [
        {"id": "m1", "volume": "phantom.nii.gz", "text": "one"},
        {"id": "m2", "volume": "phantom_dicom", "text": "two"},
        {"id": "m3", "volume": "phantom.nii.gz", "text": "three"}])
    scheme = {"annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
              "labels": [{"name": "Lesion", "value": 3}, {"name": "Bone", "value": 7}],
              "source_field": "volume"}
    config = create_test_config(
        test_dir, [scheme], data_files=[data], require_password=False,
        assignment_strategy="active_learning", admin_api_key=ADMIN_KEY,
        additional_config={"media_directory": "media", "monai_label": {
            "servers": {"local": {"url": f"http://127.0.0.1:{httpd.server_port}"}},
            "loop": {"server": "local", "model": "seg", "train_after": 2,
                     "train_params": {"max_epochs": 1}, "strategy": "random"}}})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9973), config_file=config)
    if not srv.start():
        pytest.fail("server did not start")
    srv.media = Path(test_dir) / "media"
    yield srv
    srv.stop()
    from potato.media import monai_loop
    monai_loop.clear()
    httpd.shutdown()
    cleanup_test_directory(test_dir)


def _session(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "p"}, timeout=10)
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "p"}, timeout=10)
    s.get(f"{server.base_url}/annotate", timeout=20)
    return s


def _current(server, s):
    return s.get(f"{server.base_url}/api/current_instance", timeout=10).json()["instance_id"]


def _shape(server, s, item):
    path = {"m2": "phantom_dicom"}.get(item, "phantom.nii.gz")
    info = s.get(f"{server.base_url}/media/volume/{path}", params={"info": 1}, timeout=30).json()
    return info["shape"]


def _save(server, s, item, mask):
    value = {"volume": item, "shape": list(mask.shape), "labels": ["Lesion"],
             "masks": {"Lesion": masks_from_volume(mask)}, "shapes": []}
    started = time.time()
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": item, "annotations": {"ct:::_data": json.dumps(value)}}, timeout=30)
    return r, time.time() - started


def _box(shape, x0):
    mask = np.zeros(shape, bool)
    mask[x0:x0 + 5, 10:20, 5:9] = True
    return mask


def test_the_strategy_picks_the_annotators_first_item(server):
    s = _session(server, "alice")
    assert _current(server, s) == "m2"
    assert _calls("/activelearning/random", "POST")


def test_a_save_sends_the_image_without_its_header_then_the_label(server):
    s = _session(server, "alice")
    shape = _shape(server, s, "m2")
    r, _ = _save(server, s, "m2", _box(shape, 10))
    assert r.status_code == 200, r.text
    assert _wait_for(lambda: _calls("/datastore/label", "PUT")), Stub.calls
    (image,) = _calls("/datastore/image", "PUT")
    assert image["query"]["image"] == ["m2"]
    sent = gzip.decompress(image["parts"]["file"])
    # The item is a DICOM series whose headers name a patient: none of it goes.
    series = b"".join(p.read_bytes() for p in (server.media / "phantom_dicom").iterdir())
    assert b"PHANTOM-0001" in series and b"Phantom^Synthetic" in series
    assert b"PHANTOM-0001" not in sent and b"Phantom^Synthetic" not in sent
    (label,) = _calls("/datastore/label", "PUT")
    assert label["query"] == {"image": ["m2"], "tag": ["final"]}
    labels = np.asanyarray(nib.Nifti1Image.from_bytes(
        gzip.decompress(label["parts"]["label"])).dataobj)
    uploaded = nib.Nifti1Image.from_bytes(sent)
    assert labels.shape == uploaded.shape
    # Lesion in the model's value (1), not the scheme's (3).
    assert np.array_equal(labels == 1, _box(shape, 10)) and set(np.unique(labels)) == {0, 1}
    assert json.loads(label["parts"]["params"]) == {"source": "potato", "method": "single",
                                                    "annotators": 1}


def test_training_starts_after_two_labels(server):
    s = _session(server, "alice")
    shape = _shape(server, s, "m2")
    r, _ = _save(server, s, "m2", _box(shape, 20))           # a changed label counts
    assert r.status_code == 200
    assert _wait_for(lambda: _calls("/train/seg", "POST"))
    (train,) = _calls("/train/seg", "POST")
    assert json.loads(train["body"]) == {"max_epochs": 1}
    assert len(_calls("/datastore/image", "PUT")) == 1         # the image went once


def test_the_admin_sees_the_loop_and_can_train(server):
    status = requests.get(f"{server.base_url}/admin/api/monai_label",
                          headers={"X-API-Key": ADMIN_KEY}, timeout=20).json()
    assert status["enabled"] and status["labels"]["sent"] == 1 and status["images"]["sent"] == 1
    assert status["training"]["last_trigger"]["trigger"] == "auto"
    assert status["training"]["labels_since_training"] == 0
    assert status["training"]["server_status"] == {"id": "t1", "status": "RUNNING", "start_ts": 5}
    assert status["active_learning"]["suggested"] >= 1
    r = requests.post(f"{server.base_url}/admin/api/monai_label/train",
                      headers={"X-API-Key": ADMIN_KEY}, timeout=20)
    assert r.status_code == 200 and r.json()["started"] is True
    assert len(_calls("/train/seg", "POST")) == 2


def test_annotators_cannot_use_the_admin_endpoints(server):
    s = _session(server, "bob")
    assert s.get(f"{server.base_url}/admin/api/monai_label", timeout=10).status_code == 403
    for action in ("train", "push_images", "push_labels"):
        assert s.post(f"{server.base_url}/admin/api/monai_label/{action}",
                      timeout=10).status_code == 403
    assert len(_calls("/train/seg", "POST")) == 2


def test_a_failing_monai_never_reaches_the_annotator(server):
    Stub.fail_strategy = True
    Stub.fail_labels = True
    try:
        s = _session(server, "carol")
        first = _current(server, s)
        assert first in ("m1", "m2", "m3")                   # the normal order served
        shape = _shape(server, s, first)
        r, took = _save(server, s, first, _box(shape, 30))
        assert r.status_code == 200 and took < 5
        headers = {"X-API-Key": ADMIN_KEY}
        assert _wait_for(lambda: any(
            "HTTP 503" in e["error"] for e in requests.get(
                f"{server.base_url}/admin/api/monai_label", params={"remote": 0},
                headers=headers, timeout=10).json()["recent_errors"]))
        status = requests.get(f"{server.base_url}/admin/api/monai_label",
                              params={"remote": 0}, headers=headers, timeout=10).json()
        assert status["active_learning"]["errors"] >= 1
        assert status["labels"]["pending"] >= 1             # retried later
    finally:
        Stub.fail_strategy = False
        Stub.fail_labels = False
