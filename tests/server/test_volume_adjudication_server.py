"""Adjudicating volume_annotation: consensus starting masks, the viewer
endpoint, the access check, and the adjudicated masks in the BIDS export."""

import json
import os
import subprocess
import sys
from pathlib import Path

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

REPO = Path(__file__).resolve().parents[2]
SHAPE = [12, 10, 6]
SCHEME = {"annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
          "labels": [{"name": "Lesion", "value": 3}], "source_field": "volume",
          # Annotators start from a label map; the adjudicator must not.
          "prefill_labelmap_field": "labels", "engine": "niivue"}


def cube(x0):
    m = np.zeros(SHAPE, bool)
    m[x0:x0 + 4, 3:7, 1:5] = True
    return m


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("volume_adjudication")
    media = Path(test_dir) / "media"
    media.mkdir()
    nib.save(nib.Nifti1Image(np.zeros(SHAPE, np.int16), np.eye(4)), str(media / "scan.nii.gz"))
    data = create_test_data_file(test_dir, [{"id": "v1", "volume": "scan.nii.gz", "text": "V"}])
    config = create_test_config(
        test_dir, [SCHEME], data_files=[data], require_password=False,
        max_annotations_per_item=3,
        additional_config={"media_directory": "media", "adjudication": {
            "enabled": True, "adjudicator_users": ["adj"], "min_annotations": 2,
            "agreement_threshold": 1.0, "show_all_items": True}})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9941), config_file=config)
    if not srv.start():
        pytest.fail("server did not start")
    srv.config_path = config
    for user, x0 in (("r1", 2), ("r2", 2), ("r3", 7)):
        s = _signed_in(srv, user)
        s.get(f"{srv.base_url}/annotate", timeout=20)
        value = {"volume": "scan.nii.gz", "shape": SHAPE, "labels": ["Lesion"],
                 "masks": {"Lesion": masks_from_volume(cube(x0))}, "shapes": []}
        r = s.post(f"{srv.base_url}/updateinstance", json={
            "instance_id": "v1", "annotations": {"ct:::_data": json.dumps(value)}}, timeout=20)
        assert r.status_code == 200, r.text
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _signed_in(server, user):
    from tests.helpers.test_utils import issue_account
    issue_account(user, "p")
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "p"}, timeout=10)
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "p"}, timeout=10)
    return s


def _decode(masks, label="Lesion"):
    from potato.media.volume_masks import label_volume
    return label_volume({"masks": masks}, SHAPE, label)


def test_majority_and_staple_consensus(server):
    s = _signed_in(server, "adj")
    s.get(f"{server.base_url}/adjudicate/api/queue", timeout=20)
    for method in ("majority", "staple"):
        r = s.post(f"{server.base_url}/adjudicate/api/volume_consensus",
                   json={"instance_id": "v1", "schema": "ct", "method": method}, timeout=30)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["readers"] == 3 and body["method"] == method
        assert np.array_equal(_decode(body["masks"]), cube(2)), method   # r3's outlier dropped


def test_the_viewer_comes_with_the_items_volume_and_no_prefill(server):
    s = _signed_in(server, "adj")
    r = s.get(f"{server.base_url}/adjudicate/api/volume_viewer",
              params={"schema": "ct", "instance_id": "v1"}, timeout=20)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["config"]["volumePath"] == "scan.nii.gz"
    assert not body["config"]["prefillField"] and not body["config"]["prefillLabelmapField"]
    assert 'class="volume-annotation-container' in body["html"]
    assert body["config"]["engine"] == "canvas" and 'data-vol-engine' not in body["html"]


def test_readers_cannot_use_the_adjudication_endpoints(server):
    s = _signed_in(server, "r1")
    assert s.post(f"{server.base_url}/adjudicate/api/volume_consensus",
                  json={"instance_id": "v1", "schema": "ct"}, timeout=20).status_code == 403
    assert s.get(f"{server.base_url}/adjudicate/api/volume_viewer",
                 params={"schema": "ct", "instance_id": "v1"}, timeout=20).status_code == 403


def test_the_adjudicated_mask_is_exported_as_desc_adjudicated(server, tmp_path):
    s = _signed_in(server, "adj")
    decided = {"volume": "scan.nii.gz", "shape": SHAPE, "labels": ["Lesion"],
               "masks": {"Lesion": masks_from_volume(cube(3))}, "shapes": []}
    r = s.post(f"{server.base_url}/adjudicate/api/submit", json={
        "instance_id": "v1", "label_decisions": {"ct": json.dumps(decided)},
        "source": {"ct": "adjudicator"}, "confidence": "high"}, timeout=20)
    assert r.status_code == 200, r.text
    out = tmp_path / "bids"
    result = subprocess.run([sys.executable, "-m", "potato.export", "-c", server.config_path,
                             "-f", "bids_dseg", "-o", str(out)], cwd=str(REPO),
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
    adjudicated = list(out.rglob("*desc-adjudicated_dseg.nii.gz"))
    assert len(adjudicated) == 1
    data = np.asanyarray(nib.load(str(adjudicated[0])).dataobj)
    assert np.array_equal(data == 3, cube(3))
    rater_files = [p.name for p in out.rglob("*_dseg.nii.gz") if "rater" in p.name]
    assert len(rater_files) == 3
    assert "adjudicat" not in (out / "raters.tsv").read_text()


def test_masks_on_another_version_of_the_file_get_409(server):
    """The readers painted a 12x10x6 volume; the file is now another shape.
    (Last in the module: it replaces the file.)"""
    media = Path(server.config_path).parent / "media"
    nib.save(nib.Nifti1Image(np.zeros((8, 8, 8), np.int16), np.eye(4)), str(media / "scan.nii.gz"))
    s = _signed_in(server, "adj")
    r = s.post(f"{server.base_url}/adjudicate/api/volume_consensus",
               json={"instance_id": "v1", "schema": "ct", "method": "majority"}, timeout=30)
    assert r.status_code == 409 and "another shape" in r.json()["error"]
