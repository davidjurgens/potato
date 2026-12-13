"""
Partial loading's auto-load on a running server.

With ``partial_loading.auto_load_threshold`` set, an annotation saved through
``/updateinstance`` that brings the annotated share of the pool to the
threshold must fetch the next batch from the data source, in the background,
into the same item pool assignment draws from. Before the fix nothing ever
called the check, and the pool stayed at ``initial_count`` until an admin
pressed "load more".
"""

import time

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

SCHEMES = [{"name": "mood", "description": "Mood", "annotation_type": "radio",
            "labels": ["happy", "sad"]}]
ROWS = [{"id": f"row_{i}", "text": f"Row number {i}"} for i in range(10)]
API_KEY = "auto-load-test-key"


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("data_source_auto_load")
    data_file = create_test_data_file(test_dir, ROWS, filename="source.jsonl")
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[],
        admin_api_key=API_KEY,
        additional_config={
            "data_sources": [{"type": "file", "path": data_file, "id": "rows"}],
            "data_cache": {"enabled": False},
            "partial_loading": {
                "enabled": True,
                "initial_count": 2,
                "batch_size": 3,
                "auto_load_threshold": 0.5,
            },
        })
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _items_loaded(server):
    r = requests.get(f"{server.base_url}/admin/api/data_sources",
                     headers={"X-API-Key": API_KEY}, timeout=5)
    assert r.status_code == 200, r.text
    (source,) = [s for s in r.json()["sources"] if s.get("source_id") == "rows"]
    return source.get("items_loaded")


def test_a_save_at_the_threshold_loads_the_next_batch(server):
    from potato.item_state_management import get_item_state_manager

    ism = get_item_state_manager()
    assert ism.item_count() == 2
    assert _items_loaded(server) == 2

    s = _session(server, "alice")
    iid = s.get(f"{server.base_url}/api/current_instance").json()["data"]["id"]
    saved = s.post(f"{server.base_url}/updateinstance",
                   json={"instance_id": iid, "annotations": {"mood:::happy": "happy"},
                         "span_annotations": []}, timeout=5)
    assert saved.status_code == 200, saved.text

    # 1 of 2 annotated reaches 0.5; the batch arrives on a background thread.
    deadline = time.monotonic() + 15
    while ism.item_count() < 5 and time.monotonic() < deadline:
        time.sleep(0.1)
    assert ism.item_count() == 5
    assert set(ism.get_instance_ids()) == {f"row_{i}" for i in range(5)}
    assert _items_loaded(server) == 5

    # The new rows are in the pool assignment draws from.
    remaining = set(ism.get_remaining_instance_ids())
    assert {"row_2", "row_3", "row_4"} <= remaining
