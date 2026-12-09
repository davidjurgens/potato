"""The volume routes added 2026-12-08 on a real server: 4D frames, oblique
planes, the threshold and grow-cut tools, surface and tract overlays, and
registration transforms; and the per-item gate on each, whose media paths
arrive as query arguments.

Two items, one per annotator: a request naming the other item's files is
refused.
"""

import struct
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

SCHEME = {"annotation_type": "volume_annotation", "name": "mr", "description": "Segment",
          "labels": ["Lesion", "Edema"], "tools": ["navigate", "brush", "threshold", "grow_cut"],
          "views": ["axial", "coronal", "sagittal", "oblique"],
          "overlays": [{"name": "Pial", "field": "pial"}, {"name": "Tracts", "field": "tracts"}],
          "compare": {"field": "baseline", "transform_field": "reg"}}
SHAPE = (24, 20, 16)


def _write_item(media: Path, name: str):
    grid = np.indices(SHAPE).astype(float)
    ball = np.sqrt(((grid - np.array(SHAPE)[:, None, None, None] / 2) ** 2).sum(0)) < 5
    frames = np.stack([np.where(ball, 100.0 + 10 * t, 0.0) for t in range(3)], -1)
    nib.save(nib.Nifti1Image(frames.astype(np.float32), np.eye(4)), str(media / f"cine_{name}.nii.gz"))
    nib.save(nib.Nifti1Image(frames[..., 0].astype(np.float32), np.eye(4)),
             str(media / f"base_{name}.nii.gz"))
    gii = nib.gifti.GiftiImage(darrays=[
        nib.gifti.GiftiDataArray(np.array([[2, 2, 2], [10, 2, 9], [2, 10, 9]], np.float32),
                                 intent="NIFTI_INTENT_POINTSET"),
        nib.gifti.GiftiDataArray(np.array([[0, 1, 2]], np.int32), intent="NIFTI_INTENT_TRIANGLE")])
    nib.save(gii, str(media / f"pial_{name}.surf.gii"))
    tractogram = nib.streamlines.Tractogram([np.array([[1, 1, 1], [5, 5, 5]], np.float32)],
                                            affine_to_rasmm=np.eye(4))
    nib.streamlines.save(tractogram, str(media / f"cst_{name}.tck"))
    (media / f"reg_{name}.txt").write_text("1 0 0 2\n0 1 0 0\n0 0 1 0\n0 0 0 1\n")


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("volume_tools")
    media = Path(test_dir) / "media"
    media.mkdir(exist_ok=True)
    items = []
    for name in ("a", "b"):
        _write_item(media, name)
        items.append({"id": name, "volume": f"cine_{name}.nii.gz", "baseline": f"base_{name}.nii.gz",
                      "pial": f"pial_{name}.surf.gii", "tracts": f"cst_{name}.tck",
                      "reg": f"reg_{name}.txt", "text": name})
    data = create_test_data_file(test_dir, items)
    config = create_test_config(test_dir, [SCHEME], data_files=[data], require_password=False,
                                assignment_strategy="fixed_order",
                                max_annotations_per_user=1, max_annotations_per_item=1,
                                additional_config={"media_directory": "media"})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9947), config_file=config)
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
    return s, item, ("b" if item == "a" else "a")


def test_info_counts_frames_and_each_frame_is_served(server):
    s, item, _other = _participant(server, "vt_frames")
    url = f"{server.base_url}/media/volume/cine_{item}.nii.gz"
    info = s.get(url, params={"info": 1}, timeout=30).json()
    assert info["frames"] == 3 and info["shape"] == list(SHAPE)
    assert info["oblique"]["cells"] > max(SHAPE)
    values = []
    for frame in (0, 2):
        r = s.get(url, params={"axis": "axial", "index": 8, "raw": 1, "frame": frame}, timeout=30)
        assert r.status_code == 200
        values.append(np.frombuffer(r.content, "<" + r.headers["X-Volume-Dtype"]).max())
    assert values == [100, 120]
    assert s.get(url, params={"axis": "axial", "index": 8, "frame": 3}, timeout=30).status_code == 400


def test_an_oblique_plane_is_a_png_or_raw_values(server):
    s, item, _other = _participant(server, "vt_oblique")
    url = f"{server.base_url}/media/volume/cine_{item}.nii.gz"
    params = {"axis": "oblique", "center": "12,10,8", "tilt": "30,-20", "offset": "1.5"}
    r = s.get(url, params=params, timeout=30)
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    r = s.get(url, params={**params, "raw": 1}, timeout=30)
    size = int(r.headers["X-Oblique-Size"])
    plane = np.frombuffer(r.content, "<f4").reshape(size, size)
    assert np.nanmax(plane) == pytest.approx(100, abs=1)
    bad = s.get(url, params={"axis": "oblique", "center": "1,2"}, timeout=30)
    assert bad.status_code == 400 and "center" in bad.json()["error"]


def test_threshold_and_grow_cut_answer_masks(server):
    s, item, _other = _participant(server, "vt_tools")
    base = f"{server.base_url}/media/volume-tools"
    r = s.post(f"{base}/threshold", params={"volume": f"cine_{item}.nii.gz"},
               json={"axis": "axial", "index": 8, "box": [4, 4, 20, 16]}, timeout=30)
    assert r.status_code == 200, r.text
    assert r.json()["low"] is not None and r.json()["voxels"] > 40
    seeds = np.zeros((SHAPE[1], SHAPE[0]), np.uint8)
    seeds[10, 12] = 1
    from potato.media.volume_masks import rle_encode
    r = s.post(f"{base}/grow-cut", params={"volume": f"cine_{item}.nii.gz", "frame": 1},
               json={"seeds": {"8": rle_encode(seeds)}, "margin": 6}, timeout=60)
    assert r.status_code == 200, r.text
    grown = r.json()["grown"]
    assert len(grown) >= 7 and r.json()["converged"]
    r = s.post(f"{base}/grow-cut", params={"volume": f"cine_{item}.nii.gz"},
               json={"seeds": {}}, timeout=30)
    assert r.status_code == 422 and "paint the label" in r.json()["error"]


def test_overlays_and_transforms_are_served_on_the_volume_grid(server):
    s, item, _other = _participant(server, "vt_overlays")
    base = f"{server.base_url}/media/volume-tools"
    r = s.get(f"{base}/overlay", params={"path": f"pial_{item}.surf.gii",
                                         "volume": f"cine_{item}.nii.gz"}, timeout=30)
    assert r.status_code == 200 and r.headers["X-Overlay-Kind"] == "surface"
    assert struct.unpack("<II", r.content[:8]) == (3, 1)
    assert b"gifti" not in r.content.lower()                   # numbers only, no file text
    r = s.get(f"{base}/overlay", params={"path": f"cst_{item}.tck",
                                         "volume": f"cine_{item}.nii.gz"}, timeout=30)
    assert r.status_code == 200 and r.headers["X-Overlay-Kind"] == "tracts"
    r = s.get(f"{base}/transform", params={"path": f"reg_{item}.txt"}, timeout=30)
    assert r.status_code == 200 and r.json()["matrix"][0][3] == 2
    r = s.get(f"{base}/overlay", params={"path": f"reg_{item}.txt",
                                         "volume": f"cine_{item}.nii.gz"}, timeout=30)
    assert r.status_code == 415


@pytest.mark.parametrize("method, route, params", [
    ("post", "threshold", {"volume": "cine_{other}.nii.gz"}),
    ("post", "grow-cut", {"volume": "cine_{other}.nii.gz"}),
    ("get", "overlay", {"path": "pial_{other}.surf.gii", "volume": "cine_{item}.nii.gz"}),
    ("get", "overlay", {"path": "pial_{item}.surf.gii", "volume": "cine_{other}.nii.gz"}),
    ("get", "transform", {"path": "reg_{other}.txt"}),
])
def test_another_items_files_are_refused(server, method, route, params):
    s, item, other = _participant(server, f"vt_gate_{route}_{len(params)}_{method}")
    filled = {k: v.format(item=item, other=other) for k, v in params.items()}
    call = getattr(s, method)
    kwargs = {"json": {"axis": "axial", "index": 1, "box": [0, 0, 5, 5]}} if method == "post" else {}
    r = call(f"{server.base_url}/media/volume-tools/{route}", params=filled, timeout=30, **kwargs)
    assert r.status_code == 403, r.text


@pytest.mark.parametrize("method, route", [("post", "threshold"), ("post", "grow-cut"),
                                           ("get", "overlay"), ("get", "transform")])
def test_the_tools_need_a_sign_in(server, method, route):
    r = getattr(requests, method)(f"{server.base_url}/media/volume-tools/{route}",
                                  params={"volume": "cine_a.nii.gz", "path": "reg_a.txt"}, timeout=10)
    assert r.status_code == 401


def test_the_page_carries_the_new_options(server):
    s, _item, _other = _participant(server, "vt_page")
    page = s.get(f"{server.base_url}/annotate", timeout=10).text
    for text in ('data-axis="oblique"', 'data-action="grow-cut"', 'data-tool="threshold"',
                 'class="vol-compare"', 'data-overlay="Pial"', '"linkZoom": true'):
        assert text in page


def test_a_library_error_in_a_tool_is_logged_not_returned(server, monkeypatch):
    """CodeQL py/stack-trace-exposure: the threshold tool returned any
    ValueError's text. One raised inside numpy now stays in the server log;
    the tool's own messages still reach the page."""
    import potato.media.volume_tools as volume_tools

    def broken(plane, box):
        np.reshape(np.zeros(3), (2, 2))       # numpy: "cannot reshape array of size 3 ..."

    s, item, _other = _participant(server, "vt_library_error")
    base = f"{server.base_url}/media/volume-tools"
    good = {"axis": "axial", "index": 8, "box": [4, 4, 20, 16]}
    monkeypatch.setattr(volume_tools, "threshold_region", broken)
    r = s.post(f"{base}/threshold", params={"volume": f"cine_{item}.nii.gz"}, json=good, timeout=30)
    assert r.status_code == 400
    assert r.json()["error"] == "bad request: The threshold tool failed; see the server log"
    assert "reshape" not in r.text
    monkeypatch.undo()
    r = s.post(f"{base}/threshold", params={"volume": f"cine_{item}.nii.gz"},
               json={**good, "box": [1, 2]}, timeout=30)
    assert r.status_code == 400 and r.json()["error"] == "bad request: box must be four numbers"
