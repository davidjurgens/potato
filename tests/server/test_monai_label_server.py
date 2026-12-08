"""MONAI Label as a volume prefill, against a stub server that segments the
uploaded volume by thresholds: lesion (100-200 HU) 1, bone (600+) 2."""

import gzip
import importlib.util
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pytest
import requests

nib = pytest.importorskip("nibabel")
pytest.importorskip("pydicom")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.port_manager import find_free_port  # noqa: E402
from tests.helpers.test_utils import (  # noqa: E402
    cleanup_test_directory, create_test_config, create_test_data_file, create_test_directory)

GENERATOR = Path(__file__).resolve().parents[2] / "examples/image/ct-volume/generate_volume.py"


class Stub(BaseHTTPRequestHandler):
    infers = 0

    def _reply(self, status, body, content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/info/"):
            self._reply(200, json.dumps({"models": {
                "seg": {"labels": {"lesion": 1, "bone": 2}},
                "tiny": {"labels": {"lesion": 1}}}}).encode())
        else:
            self._reply(404, b"{}")

    def do_POST(self):
        Stub.infers += 1
        body = self.rfile.read(int(self.headers["Content-Length"]))
        boundary = self.headers["Content-Type"].split("boundary=")[1].encode()
        part = body.split(b"--" + boundary)[1]
        payload = part.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n", 1)[0]
        image = nib.Nifti1Image.from_bytes(gzip.decompress(payload))
        data = np.asanyarray(image.dataobj)
        if "/infer/tiny" in self.path:
            out = nib.Nifti1Image(np.zeros((8, 8, 8), np.uint8), np.eye(4))
        else:
            labels = np.zeros(data.shape, np.uint8)
            labels[(data >= 100) & (data < 200)] = 1
            labels[data >= 600] = 2
            out = nib.Nifti1Image(labels, image.affine)
        self._reply(200, out.to_bytes(), "application/octet-stream")

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    test_dir = create_test_directory("monai_label")
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = Path(test_dir)
    gen.main()
    data = create_test_data_file(test_dir, [{"id": "m1", "volume": "phantom.nii.gz", "text": "M"}])
    schemes = [{"annotation_type": "volume_annotation", "name": name, "description": "Segment",
                "labels": [{"name": "Lesion", "value": 3}, {"name": "Bone", "value": 7}],
                "source_field": "volume", "prefill_model": {"server": "local", "model": model}}
               for name, model in (("ct", "seg"), ("small", "tiny"))]
    config = create_test_config(test_dir, schemes, data_files=[data], require_password=False,
                                additional_config={"media_directory": "media", "monai_label": {
                                    "servers": {"local": {
                                        "url": f"http://127.0.0.1:{httpd.server_port}"}}}})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9971), config_file=config)
    if not srv.start():
        pytest.fail("server did not start")
    srv.media = Path(test_dir) / "media"
    yield srv
    srv.stop()
    httpd.shutdown()
    cleanup_test_directory(test_dir)


def _session(server):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": "ml", "pass": "p"}, timeout=10)
    s.post(f"{server.base_url}/auth", data={"email": "ml", "pass": "p"}, timeout=10)
    s.get(f"{server.base_url}/annotate", timeout=10)
    return s


def test_the_models_segmentation_becomes_the_starting_masks(server):
    from potato.media import volumes as vol
    from potato.media.volume_masks import label_volume
    s = _session(server)
    Stub.infers = 0
    r = s.get(f"{server.base_url}/media/volume-tools/prefill",
              params={"volume": "phantom.nii.gz", "schema": "ct", "model": "1"}, timeout=60)
    assert r.status_code == 200, r.text
    body = r.json()
    source = vol.read_volume(str(server.media / "phantom.nii.gz")).data
    shape = source.shape
    # Matched by name: the model's lesion (1) is the scheme's Lesion.
    assert np.array_equal(label_volume({"masks": body["masks"]}, shape, "Lesion"),
                          (source >= 100) & (source < 200))
    assert np.array_equal(label_volume({"masks": body["masks"]}, shape, "Bone"), source >= 600)
    # Run once per item and model.
    s.get(f"{server.base_url}/media/volume-tools/prefill",
          params={"volume": "phantom.nii.gz", "schema": "ct", "model": "1"}, timeout=60)
    assert Stub.infers == 1


def test_a_label_map_on_another_grid_is_refused(server):
    s = _session(server)
    r = s.get(f"{server.base_url}/media/volume-tools/prefill",
              params={"volume": "phantom.nii.gz", "schema": "small", "model": "1"}, timeout=60)
    assert r.status_code == 422 and "Resample the label map" in r.json()["error"]


def test_the_page_offers_the_model_prefill(server):
    s = _session(server)
    page = s.get(f"{server.base_url}/annotate", timeout=10).text
    assert '"prefillModel": true' in page
