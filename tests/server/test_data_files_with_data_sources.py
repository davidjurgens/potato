"""data_files and data_sources together.

The docs show a config with both ("Can combine with data_sources"), and the
partial-loading threshold counts items from data_files. But with
data_sources set, data_files was never read: the study ran without those
items and nothing said so.
"""

import json
import os

import pytest

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file, create_test_directory)

SCHEMES = [{"name": "q", "description": "Q", "annotation_type": "radio", "labels": ["a", "b"]}]


@pytest.fixture(scope="module")
def server():
    d = create_test_directory("data_files_with_sources")
    files_items = create_test_data_file(d, [{"id": f"file_{n}", "text": f"From the file {n}"}
                                            for n in range(2)])
    source_path = os.path.join(d, "source.jsonl")
    with open(source_path, "w") as f:
        for n in range(3):
            f.write(json.dumps({"id": f"src_{n}", "text": f"From the source {n}"}) + "\n")
    cfg = create_test_config(d, SCHEMES, data_files=[files_items], require_password=False,
                             additional_config={"data_sources": [
                                 {"type": "file", "path": source_path, "id": "extra"}]})
    srv = FlaskTestServer(config_file=cfg, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(d)


def test_both_the_files_and_the_sources_are_loaded(server):
    from potato.item_state_management import get_item_state_manager
    ids = set(get_item_state_manager().get_instance_ids())
    assert {"file_0", "file_1"} <= ids, ids
    assert {"src_0", "src_1", "src_2"} <= ids, ids
