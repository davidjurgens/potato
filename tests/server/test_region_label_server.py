"""
/api/region_label checks only a shape the annotator has saved, once per
shape, and records every check (potato-skill review of waves 3-4).
"""

import json

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("region_label_server")
    data_file = create_test_data_file(test_dir, [{"id": "img1", "image": "https://example.org/x.png"}])
    config_file = create_test_config(
        test_dir,
        [{"annotation_type": "image_annotation", "name": "objects", "description": "Box things",
          "source_field": "image", "tools": ["bbox"],
          "labels": [{"name": "car", "color": "#d6604d"}, {"name": "person", "color": "#4575b4"}]}],
        data_files=[data_file],
        item_properties={"id_key": "id", "text_key": "image"},
        additional_config={"region_labels": {"enabled": True, "schemes": ["objects"]}},
    )
    srv = FlaskTestServer(port=9885, config_file=config_file)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def test_unsaved_shapes_are_pending_and_saved_ones_are_checked_once(server):
    from unittest.mock import patch

    from PIL import Image

    from potato.ai.exposure import exposures
    from potato.user_state_management import get_user_state_manager
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": "boxer", "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": "boxer", "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    url = f"{server.base_url}/api/region_label"
    body = {"instance_id": "img1", "schema": "objects", "object_id": "s1"}
    # Without a fitted classifier nothing runs, and nothing is recorded.
    assert s.post(url, json=body).json() == {}

    ready = patch("potato.ai.region_label.status", lambda c, n: {"ready": True})
    chip = patch("potato.ai.region_label.chip", lambda *a, **k: {"label": "person", "p": 0.95})
    image = patch("potato.ai.critique_service.load_image",
                  lambda ref, cfg: Image.new("RGB", (100, 100)))
    ready.start(), chip.start(), image.start()
    try:
        assert s.post(url, json=body).json() == {"pending": True}

        shape = {"id": "s1", "type": "bbox", "label": "car",
                 "coordinates": {"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}}
        s.post(f"{server.base_url}/updateinstance",
               json={"instance_id": "img1", "annotations": {"objects:::_data": json.dumps([shape])},
                     "span_annotations": []})
        assert s.post(url, json=body).json() == {"label": "person", "p": 0.95}
        import time
        time.sleep(0.6)
        assert s.post(url, json=body).json() == {}        # checked once
    finally:
        ready.stop(), chip.stop(), image.stop()
    state = get_user_state_manager().get_user_state("boxer")
    records = exposures(state, "img1", "region_label")
    assert len(records) == 1 and records[0]["object_id"] == "s1" and records[0]["noted"] is True
