"""DICOMweb volumes on a real server, against a stub DICOMweb server: WADO-RS
fetch into the cache, the bearer token, the tag filter, the cache, the
per-item check (another item's series and a series no item names are both
refused), QIDO-RS listing and STOW-RS push."""

import importlib.util
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests

pytest.importorskip("pydicom")
pytest.importorskip("nibabel")

from potato.media import dicomweb  # noqa: E402
from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.port_manager import find_free_port  # noqa: E402
from tests.helpers.test_utils import (  # noqa: E402
    cleanup_test_directory, create_test_config, create_test_data_file, create_test_directory)

GENERATOR = Path(__file__).resolve().parents[2] / "examples/image/ct-volume/generate_volume.py"
STUDY, SERIES_A, SERIES_B, UNNAMED = "1.2.3", "1.2.3.1", "1.2.3.2", "1.2.3.9"
BOUNDARY = "stub-boundary"


class Stub(BaseHTTPRequestHandler):
    files = []                  # the phantom series' files
    log = []                    # (method, path, authorization)
    stored = []

    def _reply(self, status, body=b"", content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Stub.log.append(("GET", self.path, self.headers.get("Authorization")))
        path = self.path.split("?")[0]
        if path.endswith(f"/series/{UNNAMED}") or path.endswith(f"/series/{SERIES_A}") \
                or path.endswith(f"/series/{SERIES_B}"):
            body = b""
            for f in Stub.files:
                body += (f"--{BOUNDARY}\r\nContent-Type: application/dicom\r\n\r\n").encode()
                body += Path(f).read_bytes() + b"\r\n"
            body += f"--{BOUNDARY}--\r\n".encode()
            self._reply(200, body, f'multipart/related; type="application/dicom"; '
                                   f'boundary={BOUNDARY}')
        elif path.endswith(f"/studies/{STUDY}/series"):
            records = [{"0020000D": {"vr": "UI", "Value": [STUDY]},
                        "0020000E": {"vr": "UI", "Value": [uid]},
                        "00080060": {"vr": "CS", "Value": ["CT"]},
                        "00201209": {"vr": "IS", "Value": [48]},
                        "0008103E": {"vr": "LO", "Value": ["Jane Doe chest"]}}
                       for uid in (SERIES_A, SERIES_B)]
            self._reply(200, json.dumps(records).encode(), "application/dicom+json")
        elif path.endswith("/redirect/studies/9/series/9"):
            self.send_response(302)
            self.send_header("Location", "http://example.org/elsewhere")
            self.end_headers()
        else:
            self._reply(404, b"{}")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        Stub.log.append(("POST", self.path, self.headers.get("Authorization")))
        Stub.stored.append((self.headers.get("Content-Type"), body))
        self._reply(200, b"{}", "application/dicom+json")

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def stub(tmp_path_factory):
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = tmp_path_factory.mktemp("pacs")
    gen.main()
    Stub.files = sorted(str(p) for p in (gen.HERE / "media" / "phantom_dicom").glob("*.dcm"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/dicom-web", httpd
    httpd.shutdown()


@pytest.fixture(scope="module")
def server(stub):
    os.environ["STUB_PACS_TOKEN"] = "s3cret-token"
    test_dir = create_test_directory("dicomweb")
    (Path(test_dir) / "media").mkdir()
    data = create_test_data_file(test_dir, [
        {"id": "a", "volume": f"dicomweb://pacs/studies/{STUDY}/series/{SERIES_A}", "text": "A"},
        {"id": "b", "volume": f"dicomweb://pacs/studies/{STUDY}/series/{SERIES_B}", "text": "B"}])
    scheme = {"annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
              "labels": ["Lesion"], "source_field": "volume",
              "display_tags": ["Modality", "PatientName"]}
    config = create_test_config(test_dir, [scheme], data_files=[data], require_password=False,
                                assignment_strategy="fixed_order", max_annotations_per_user=1,
                                max_annotations_per_item=1,
                                additional_config={"media_directory": "media", "dicomweb": {
                                    "servers": {"pacs": {"url": stub[0],
                                                         "token_env": "STUB_PACS_TOKEN"}}}})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9961), config_file=config)
    if not srv.start():
        pytest.fail("server did not start")
    srv.test_dir = Path(test_dir)
    from potato.server_utils import media_item_access
    media_item_access.reset()
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _participant(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "p"}, timeout=10)
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "p"}, timeout=10)
    s.get(f"{server.base_url}/annotate", timeout=10)
    item = s.get(f"{server.base_url}/api/current_instance", timeout=10).json()["instance_id"]
    return s, item


def _info(server, s, series):
    return s.get(f"{server.base_url}/media/volume/_dicomweb/pacs/studies/{STUDY}/series/{series}",
                 params={"info": 1, "schema": "ct"}, timeout=60)


def test_a_series_is_fetched_with_the_token_and_read_like_one_on_disk(server):
    s, item = _participant(server, "dw_one")
    series = SERIES_A if item == "a" else SERIES_B
    Stub.log.clear()
    r = _info(server, s, series)
    assert r.status_code == 200, r.text
    info = r.json()
    assert info["shape"] == [96, 80, 48] and info["kind"] == "dicom"
    assert info["tags"] == {"Modality": "CT"}                  # PatientName withheld
    assert Stub.log == [("GET", f"/dicom-web/studies/{STUDY}/series/{series}", "Bearer s3cret-token")]
    # Cached: a slice and a second info call fetch nothing more.
    s.get(f"{server.base_url}/media/volume/_dicomweb/pacs/studies/{STUDY}/series/{series}",
          params={"axis": "axial", "index": 24}, timeout=30)
    _info(server, s, series)
    assert len(Stub.log) == 1
    cached = list((server.test_dir / ".potato" / "dicomweb").glob("*/*.dcm"))
    assert len(cached) == 48 and not any("media" in p.parts for p in cached)


def test_another_items_series_and_an_unnamed_series_are_refused(server):
    s, item = _participant(server, "dw_two")
    other = SERIES_B if item == "a" else SERIES_A
    Stub.log.clear()
    assert _info(server, s, other).status_code == 403
    assert _info(server, s, UNNAMED).status_code == 403
    r = s.get(f"{server.base_url}/media/volume-tools/prefill", params={
        "volume": f"dicomweb://pacs/studies/{STUDY}/series/{UNNAMED}", "schema": "ct",
        "rtstruct": "x.dcm"}, timeout=30)
    assert r.status_code == 403
    assert Stub.log == []                                       # nothing was fetched


@pytest.mark.parametrize("method, route", [("post", "threshold"), ("post", "grow-cut"),
                                           ("get", "overlay")])
def test_the_volume_tools_refuse_a_series_that_is_not_yours(server, method, route):
    # Found 2026-12-08 (potato-skill review): the gate's DICOMweb check read
    # ?volume= only for the prefill route, so Threshold, Grow and the overlay
    # route had the server fetch any series and answer with its anatomy.
    s, item = _participant(server, f"dw_tool_{route}")
    other = SERIES_B if item == "a" else SERIES_A
    for series in (other, UNNAMED):
        Stub.log.clear()
        r = getattr(s, method)(f"{server.base_url}/media/volume-tools/{route}", params={
            "volume": f"dicomweb://pacs/studies/{STUDY}/series/{series}", "path": "x.gii"},
            json={"axis": "axial", "index": 1, "box": [0, 0, 9, 9], "seeds": {}}, timeout=30)
        assert r.status_code == 403, r.text
        assert Stub.log == []                                   # nothing was fetched


def test_refs_name_servers_and_uids_only():
    for bad in ("dicomweb://pacs/studies/1.2/series/x;rm", "dicomweb://evil.example.org:80/"
                "studies/1/series/2", "dicomweb://pacs/studies/1", "dicomweb://pa/cs/studies/1/series/2"):
        with pytest.raises(dicomweb.DicomWebError):
            dicomweb.parse_ref(bad)
    with pytest.raises(dicomweb.DicomWebError, match="no DICOMweb server 'other'"):
        dicomweb.fetch_series({"dicomweb": {"servers": {}}}, "dicomweb://other/studies/1/series/2")


def test_redirects_are_not_followed_and_size_is_capped(stub, tmp_path, monkeypatch):
    config = {"output_annotation_dir": str(tmp_path),
              "dicomweb": {"servers": {"pacs": {"url": stub[0] + "/redirect"},
                                       "real": {"url": stub[0]}}}}
    with pytest.raises(dicomweb.DicomWebError, match="HTTP 302"):
        dicomweb.fetch_series(config, "dicomweb://pacs/studies/9/series/9")
    monkeypatch.setattr(dicomweb, "MAX_FETCH_BYTES", 1000)
    with pytest.raises(dicomweb.DicomWebError, match="larger than Potato fetches"):
        dicomweb.fetch_series(config, f"dicomweb://real/studies/{STUDY}/series/{UNNAMED}")
    assert not list(tmp_path.rglob("*.dcm"))


def test_qido_lists_series_without_their_descriptions(stub):
    config = {"dicomweb": {"servers": {"pacs": {"url": stub[0]}}}}
    items = dicomweb.list_series(config, "pacs", study=STUDY)
    assert [i["volume"] for i in items] == [
        f"dicomweb://pacs/studies/{STUDY}/series/{SERIES_A}",
        f"dicomweb://pacs/studies/{STUDY}/series/{SERIES_B}"]
    assert items[0]["text"] == "CT 48 images" and "Jane" not in json.dumps(items)


def test_stow_pushes_files_as_multipart(stub, tmp_path):
    config = {"dicomweb": {"servers": {"pacs": {"url": stub[0]}}}}
    Stub.stored.clear()
    stored = dicomweb.push(config, "pacs", Stub.files[:2])
    assert stored == 2
    content_type, body = Stub.stored[-1]
    assert content_type.startswith('multipart/related; type="application/dicom"')
    parts = dicomweb.split_multipart(body, content_type)
    assert parts == [Path(f).read_bytes() for f in Stub.files[:2]]


def test_a_series_that_is_a_prefix_of_an_items_series_is_refused(server):
    """Series 1.2.3 is a substring of 1.2.3.1: the gate compares whole refs."""
    s, item = _participant(server, "dw_three")
    own = SERIES_A if item == "a" else SERIES_B
    prefix = own.rsplit(".", 1)[0]
    assert own.startswith(prefix) and prefix != own
    Stub.log.clear()
    assert _info(server, s, prefix).status_code == 403
    assert Stub.log == []


def test_fetched_series_stay_out_of_every_backup(server, tmp_path):
    """The cache is outside the output directory, and the archive and both
    sinks skip cache folders wherever they are."""
    from potato.server_utils.backup.hf_sink import HuggingFaceSink
    from potato.server_utils.backup.s3_sink import S3Sink
    from potato.server_utils.data_archive import collect_entries
    s, item = _participant(server, "dw_four")
    _info(server, s, SERIES_A if item == "a" else SERIES_B)
    output = server.test_dir / "annotation_output"
    assert list((server.test_dir / ".potato" / "dicomweb").rglob("*.dcm"))
    assert not list(output.rglob("*.dcm"))
    # An output directory that is the task directory, holding caches of every kind.
    out = tmp_path / "out"
    for rel in (".potato/dicomweb/k/00000.dcm", ".dicomweb/k/00000.dcm", "x/.dicomweb/k/1.dcm",
                "series.partial/00000.dcm", "user_state.json"):
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(b"Jane^Doe" if rel.endswith(".dcm") else b"{}")
    names = [name for name, _path in collect_entries(str(out), str(tmp_path))]
    assert not any(n.endswith(".dcm") for n in names) and any("user_state" in n for n in names)

    class Client:
        uploaded = []

        def upload_file(self, path, bucket, key):
            Client.uploaded.append(key)
    sink = S3Sink({"bucket": "b"}, {"output_annotation_dir": str(out)})
    sink._client = Client()
    sink._sync(str(out), "annotations")
    assert Client.uploaded and not any(k.endswith(".dcm") for k in Client.uploaded)

    import fnmatch
    patterns = HuggingFaceSink({"repo_id": "me/x", "private": False},
                               {"output_annotation_dir": str(out)}).output_ignore_patterns()
    files = [str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()]
    uploaded = [f for f in files if not any(fnmatch.fnmatch(f, p) for p in patterns)]
    assert uploaded == ["user_state.json"]
