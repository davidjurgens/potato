"""A DICOM whole-slide image served as deep-zoom tiles, and refused by the
image proxy, on a real server."""

import io
from pathlib import Path

import numpy as np
import pytest
import requests

openslide = pytest.importorskip("openslide")
pytest.importorskip("pydicom")
pytestmark = pytest.mark.skipif(
    int(openslide.__library_version__.split(".")[0]) < 4, reason="openslide 4 reads DICOM")

from tests.helpers.dicom_wsi import HEIGHT, WIDTH, write_dicom_wsi  # noqa: E402
from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.port_manager import find_free_port  # noqa: E402
from tests.helpers.test_utils import (  # noqa: E402
    cleanup_test_directory, create_test_config, create_test_data_file, create_test_directory)


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("dicom_wsi")
    media = Path(test_dir) / "media"
    media.mkdir()
    write_dicom_wsi(media / "slide.dcm")
    data = create_test_data_file(test_dir, [{"id": "s1", "text": "/media/tiles/slide.dcm.dzi"}])
    config = create_test_config(test_dir, [{"annotation_type": "radio", "name": "ok",
                                            "description": "ok?", "labels": ["yes", "no"]}],
                                data_files=[data], require_password=False,
                                additional_config={"media_directory": "media"})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9951), config_file=config)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": "wsi", "pass": "p"}, timeout=10)
    s.post(f"{server.base_url}/auth", data={"email": "wsi", "pass": "p"}, timeout=10)
    s.get(f"{server.base_url}/annotate", timeout=10)
    return s


def test_the_slide_is_served_as_deep_zoom_tiles(server):
    s = _session(server)
    dzi = s.get(f"{server.base_url}/media/tiles/slide.dcm.dzi", timeout=20)
    assert dzi.status_code == 200 and f'Width="{WIDTH}"' in dzi.text and f'Height="{HEIGHT}"' in dzi.text
    from PIL import Image
    level = 9            # ceil(log2(256)) + 1 levels: the full-resolution one is 8
    tile = s.get(f"{server.base_url}/media/tiles/slide.dcm_files/8/0_0.jpg", timeout=20)
    assert tile.status_code == 200, tile.text[:200]
    pixels = np.asarray(Image.open(io.BytesIO(tile.content)).convert("RGB"))
    assert abs(int(pixels[50, 100, 0]) - 100) <= 6    # red = x, through JPEG
    assert b"Slide^Patient" not in tile.content and b"Slide^Patient" not in dzi.content
    assert level


def test_the_image_proxy_refuses_it(server):
    s = _session(server)
    r = s.get(f"{server.base_url}/media/proxy/slide.dcm", timeout=20)
    assert r.status_code == 415 and "deep-zoom" in r.json()["error"]
