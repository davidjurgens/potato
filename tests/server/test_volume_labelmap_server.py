"""Label-map prefill on a real server, and the per-item gate on the prefill
route, whose media paths arrive as query arguments.

Each of two items names its own copy of the phantom's label map; with one
item per annotator, a request for the other item's label map is refused.
"""

import importlib.util
import os
import shutil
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
SCHEME = {"annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
          "labels": [{"name": "Lesion", "value": 3}, {"name": "Bone", "value": 7}],
          "source_field": "volume", "prefill_labelmap_field": "labels"}


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("volume_labelmap")
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = Path(test_dir)
    gen.main()
    media = Path(test_dir) / "media"
    for name in ("a", "b"):
        shutil.copy(media / "phantom.nii.gz", media / f"scan_{name}.nii.gz")
        shutil.copy(media / "phantom_labels.mgz", media / f"labels_{name}.mgz")
    nib.save(nib.Nifti1Image(np.zeros((8, 8, 8), np.int16), np.eye(4)),
             str(media / "wrong_grid.nii.gz"))
    data = create_test_data_file(test_dir, [
        {"id": "a", "volume": "scan_a.nii.gz", "labels": "labels_a.mgz", "text": "A"},
        {"id": "b", "volume": "scan_b.nii.gz", "labels": "labels_b.mgz", "text": "B"}])
    config = create_test_config(test_dir, [SCHEME], data_files=[data], require_password=False,
                                assignment_strategy="fixed_order",
                                max_annotations_per_user=1, max_annotations_per_item=1,
                                additional_config={"media_directory": "media"})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9931), config_file=config)
    if not srv.start():
        pytest.fail("server did not start")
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


def _prefill(server, s, item, labelmap):
    return s.get(f"{server.base_url}/media/volume-tools/prefill",
                 params={"volume": f"scan_{item}.nii.gz", "labelmap": labelmap,
                         "schema": "ct"}, timeout=30)


def test_the_label_map_becomes_masks_by_value(server):
    s, item = _participant(server, "lm_one")
    r = _prefill(server, s, item, f"labels_{item}.mgz")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body["masks"]) == {"Lesion", "Bone"} and body["unmatched"] == ["9"]
    from potato.media import volume_masks as vm
    lesion = vm.label_volume({"masks": body["masks"]}, (96, 80, 48), "Lesion")
    assert lesion.sum() == 1927        # the generator's lesion, voxel for voxel


def test_another_items_label_map_is_refused(server):
    s, item = _participant(server, "lm_two")
    other = "b" if item == "a" else "a"
    r = _prefill(server, s, item, f"labels_{other}.mgz")
    assert r.status_code == 403 and "not yours" in r.text
    # Nor through the other item's volume with one's own label map.
    r = s.get(f"{server.base_url}/media/volume-tools/prefill",
              params={"volume": f"scan_{other}.nii.gz", "labelmap": f"labels_{item}.mgz",
                      "schema": "ct"}, timeout=30)
    assert r.status_code == 403


def test_a_label_map_on_another_grid_is_refused_with_the_reason(server):
    s, item = _participant(server, "lm_three")
    r = _prefill(server, s, item, "wrong_grid.nii.gz")
    assert r.status_code == 422 and "Resample the label map" in r.json()["error"]
    assert "/" not in r.json()["error"].split("Resample")[0]   # no server paths


def test_the_page_carries_the_label_map_field(server):
    s, _item = _participant(server, "lm_four")
    page = s.get(f"{server.base_url}/annotate", timeout=10).text
    assert '"prefillLabelmapField": "labels"' in page


# -- the read-only `volume` display ---------------------------------------------

@pytest.fixture(scope="module")
def display_server():
    test_dir = create_test_directory("volume_display")
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = Path(test_dir)
    gen.main()
    data = create_test_data_file(test_dir, [
        {"id": "qc1", "scan": "phantom.nii.gz", "aseg": "phantom_labels.mgz", "text": "QC"}])
    config = create_test_config(
        test_dir, [{"annotation_type": "radio", "name": "acceptable",
                    "description": "Is the segmentation acceptable?", "labels": ["yes", "no"]}],
        data_files=[data], require_password=False,
        additional_config={"media_directory": "media", "instance_display": {"fields": [
            {"key": "scan", "type": "volume", "label": "Scan",
             "display_options": {"labelmap_field": "aseg",
                                 "labels": [{"name": "Lesion", "value": 3}]}}]}})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9937), config_file=config)
    if not srv.start():
        pytest.fail("server did not start")
    srv.media = Path(test_dir) / "media"
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def test_the_display_is_a_viewer_without_an_answer(display_server):
    s, item = _participant(display_server, "disp_one")
    page = s.get(f"{display_server.base_url}/annotate", timeout=10).text
    assert 'data-schema="display:scan"' in page and 'data-read-only="true"' in page
    assert 'name="display:scan"' not in page            # no answer input
    assert "volume-annotation.js" in page               # the viewer's assets load
    info = s.get(f"{display_server.base_url}/media/volume/phantom.nii.gz",
                 params={"info": 1, "schema": "display:scan"}, timeout=20).json()
    assert info["shape"] == [96, 80, 48] and len(info["affine"]) == 4


def test_the_display_overlays_its_label_map(display_server):
    s, item = _participant(display_server, "disp_two")
    r = s.get(f"{display_server.base_url}/media/volume-tools/prefill",
              params={"volume": "phantom.nii.gz", "labelmap": "phantom_labels.mgz",
                      "schema": "display:scan"}, timeout=30)
    assert r.status_code == 200, r.text
    body = r.json()
    assert list(body["masks"]) == ["Lesion"] and body["unmatched"] == ["7", "9"]


def test_raw_slices_are_the_files_values(display_server):
    s, _item = _participant(display_server, "disp_three")
    r = s.get(f"{display_server.base_url}/media/volume/phantom.nii.gz",
              params={"axis": "axial", "index": 24, "raw": 1}, timeout=20)
    assert r.status_code == 200 and r.headers["X-Volume-Dtype"] == "i2"
    from potato.media import volumes as vol
    expected = vol.view_slice(vol.read_volume(str(display_server.media / "phantom.nii.gz")),
                              "axial", 24)
    assert np.array_equal(np.frombuffer(r.content, "<i2").reshape(expected.shape), expected)


def test_the_3d_engine_gets_a_header_stripped_nifti(display_server):
    import gzip
    import io
    s, _item = _participant(display_server, "disp_four")
    r = s.get(f"{display_server.base_url}/media/volume/phantom.nii.gz",
              params={"format": "nii"}, timeout=30)
    assert r.status_code == 200
    raw = gzip.decompress(r.content)
    image = nib.Nifti1Image.from_bytes(raw)
    from potato.media import volumes as vol
    source = vol.read_volume(str(display_server.media / "phantom.nii.gz"))
    assert np.array_equal(np.asanyarray(image.dataobj), source.data)
    assert np.allclose(image.affine, source.affine)
    assert image.header["descrip"].tobytes().strip(b"\0") == b""


def test_the_3d_engine_file_is_built_once_per_volume():
    from potato.media import volumes as vol
    volume = vol.Volume(data=np.zeros((4, 4, 4), np.float32), affine=np.eye(4),
                        spacing=(1, 1, 1), kind="nifti")
    first = vol.engine_nifti(volume)
    assert vol.engine_nifti(volume) is first
    other = vol.Volume(data=np.ones((4, 4, 4), np.float32), affine=np.eye(4),
                       spacing=(1, 1, 1), kind="nifti")
    assert vol.engine_nifti(other) != first


def test_the_3d_engine_has_a_size_cap(display_server, monkeypatch):
    from potato.media import volumes as vol
    monkeypatch.setattr(vol, "MAX_ENGINE_VOXELS", 10)
    s, _item = _participant(display_server, "disp_five")
    r = s.get(f"{display_server.base_url}/media/volume/phantom.nii.gz",
              params={"format": "nii"}, timeout=30)
    assert r.status_code == 413 and "slice views still work" in r.json()["error"]
