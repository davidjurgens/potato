"""
GHSA-v3gr-5pqf-3435's proof of concept, against the current code: the
deprecated POST /submit_annotation must refuse an item the annotator was not
assigned and an instance id that does not exist, as /updateinstance does,
and write nothing for either. (Fixed with GHSA-x2hq; this report duplicates
it.)
"""

import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("submit_annotation_assignment")
    data_file = create_test_data_file(test_dir, [{"id": f"item_{n}", "text": f"Text {n}"}
                                                 for n in range(1, 5)])
    config_file = create_test_config(
        test_dir,
        [{"annotation_type": "radio", "name": "sentiment", "description": "Sentiment?",
          "labels": ["good", "bad"]}],
        data_files=[data_file],
        additional_config={"num_annotators_per_item": 1, "max_annotations_per_user": 2},
    )
    srv = FlaskTestServer(port=9887, config_file=config_file)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv, test_dir
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def test_unassigned_and_nonexistent_items_are_refused(server):
    from potato.user_state_management import get_user_state_manager
    srv, test_dir = server
    alice = _session(srv, "alice")
    alice_items = list(get_user_state_manager().get_user_state("alice").instance_id_ordering)
    for iid in alice_items:
        r = alice.post(f"{srv.base_url}/submit_annotation",
                       json={"instance_id": iid, "annotations": {"sentiment": {"good": True}}})
        assert r.status_code == 200, r.text
    carol = _session(srv, "carol")
    carol_items = set(get_user_state_manager().get_user_state("carol").instance_id_ordering)
    assert carol_items and not carol_items & set(alice_items)

    for target in (alice_items[0], "phantom-xyz-999"):
        r = carol.post(f"{srv.base_url}/submit_annotation",
                       json={"instance_id": target, "annotations": {"sentiment": {"bad": True}}})
        assert r.status_code in (403, 404), (target, r.status_code, r.text)
        got = carol.get(f"{srv.base_url}/get_annotations", params={"instance_id": target})
        assert "bad" not in got.text, (target, got.text)

    # Her own item still saves.
    own = sorted(carol_items)[0]
    r = carol.post(f"{srv.base_url}/submit_annotation",
                   json={"instance_id": own, "annotations": {"sentiment": {"good": True}}})
    assert r.status_code == 200, r.text
    state = get_user_state_manager().get_user_state("carol")
    assert set(state.get_annotated_instance_ids()) == {own}
