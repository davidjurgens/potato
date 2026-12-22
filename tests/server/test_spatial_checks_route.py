"""/api/spatial_checks and /admin/api/spatial_checks on a live server: the
automatic track checks over a sequence answer, with the clouds read through
the media directory for the empty-box check."""

import json
import os
import struct

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file, create_test_directory)

SCHEME = {"annotation_type": "spatial_annotation", "name": "objs", "description": "d",
          "labels": ["Car"], "tools": ["cuboid_3d"]}


def car(frame, x, track="a", length=4.0):
    return {"type": "cuboid_3d", "label": "Car", "frame": frame, "track_id": track,
            "coordinates": {"center": [x, 0.0, 0.0], "size": [length, 2.0, 1.5],
                            "rotation": [0, 0, 0, 1]}}


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("spatial_checks_route")
    try:
        media = os.path.join(test_dir, "media")
        os.makedirs(media, exist_ok=True)
        # Frame 0 has a point at x=10; frame 1 has none near x=11.
        for k, pts in enumerate([[(10.0, 0, 0, 0)], [(50.0, 0, 0, 0)]]):
            with open(os.path.join(media, "f%d.bin" % k), "wb") as fh:
                fh.write(b"".join(struct.pack("<4f", *p) for p in pts))
        items = [{"id": "seq", "text": "s", "point_cloud": ["f0.bin", "f1.bin"]},
                 {"id": "one", "text": "o", "point_cloud": "f0.bin"}]
        create_test_data_file(test_dir, items)
        config_file = create_test_config(
            test_dir, [SCHEME], data_files=["test_data.jsonl"],
            annotation_task_name="Spatial checks route",
            additional_config={"media_directory": "media"})
        srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
        if not srv.start():
            pytest.fail("server did not start")
        s = requests.Session()
        s.post(f"{srv.base_url}/register", data={"email": "u1", "pass": "pw"})
        s.post(f"{srv.base_url}/auth", data={"email": "u1", "pass": "pw"})
        s.get(f"{srv.base_url}/annotate")
        objects = [car(0, 10.0), car(1, 11.0, length=5.0)]
        r = s.post(f"{srv.base_url}/updateinstance", json={
            "instance_id": "seq", "annotations": {"objs:::_data": json.dumps(objects)},
            "span_annotations": []})
        assert r.status_code == 200, r.text
        srv.session = s
        yield srv
        srv.stop()
    finally:
        cleanup_test_directory(test_dir)


def test_the_page_checks_its_current_answer(server):
    r = server.session.post(f"{server.base_url}/api/spatial_checks", json={
        "instance_id": "seq", "schema": "objs",
        "objects": [car(0, 10.0), car(1, 11.0, length=5.0)]})
    assert r.status_code == 200, r.text
    found = {(f["check"], f["frame"]) for f in r.json()["findings"]}
    # 4 m vs 5 m is 25% (with two keyframes the first is named); frame 1's
    # cloud has nothing at x=11.
    assert found == {("size_drift", 0), ("empty_box", 1)}
    drift = next(f for f in r.json()["findings"] if f["check"] == "size_drift")
    assert drift["params"] == {"dimension": "length", "lo": "4.00", "hi": "5.00", "pct": "25"}


def test_bad_requests_are_refused(server):
    url = f"{server.base_url}/api/spatial_checks"
    assert requests.post(url, json={"instance_id": "seq", "schema": "objs",
                                    "objects": []}).status_code == 401
    s = server.session
    assert s.post(url, json={"instance_id": "seq", "schema": "nope",
                             "objects": []}).status_code == 400
    assert s.post(url, json={"instance_id": "missing", "schema": "objs",
                             "objects": []}).status_code == 404
    r = s.post(url, json={"instance_id": "one", "schema": "objs", "objects": []})
    assert r.status_code == 400 and "not a sequence" in r.json()["error"]
    assert s.post(url, json={"instance_id": "seq", "schema": "objs",
                             "objects": "x"}).status_code == 400


def test_the_admin_api_lists_saved_answers_with_findings(server):
    url = f"{server.base_url}/admin/api/spatial_checks"
    assert requests.get(url).status_code == 403
    headers = {"X-API-Key": server.admin_api_key}
    fast = requests.get(url, headers=headers).json()
    (row,) = fast["answers"]
    assert row["user"] == "u1" and row["instance_id"] == "seq"
    assert row["counts"] == {"size_drift": 1} and fast["points_checked"] is False
    full = requests.get(url, params={"points": "1"}, headers=headers).json()
    assert full["answers"][0]["counts"] == {"size_drift": 1, "empty_box": 1}


def test_only_the_annotators_own_items_are_checked(server):
    other = requests.Session()
    other.post(f"{server.base_url}/register", data={"email": "u2", "pass": "pw"})
    other.post(f"{server.base_url}/auth", data={"email": "u2", "pass": "pw"})
    # The server runs in this process: take "seq" out of u2's assignments.
    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state("u2")
    assigned = state.get_assigned_instance_ids()
    state.assigned_instance_ids.discard("seq")
    try:
        r = other.post(f"{server.base_url}/api/spatial_checks", json={
            "instance_id": "seq", "schema": "objs", "objects": []})
        assert r.status_code == 404
    finally:
        state.assigned_instance_ids |= assigned


def test_too_many_boxes_or_a_running_check_are_refused(server):
    from potato import routes
    from potato.spatial_checks import MAX_OBJECTS
    url = f"{server.base_url}/api/spatial_checks"
    many = [car(0, 10.0, track=str(k)) for k in range(MAX_OBJECTS + 1)]
    assert server.session.post(url, json={"instance_id": "seq", "schema": "objs",
                                          "objects": many}).status_code == 400
    routes._SPATIAL_CHECKS_RUNNING.add("u1")
    try:
        r = server.session.post(url, json={"instance_id": "seq", "schema": "objs",
                                           "objects": [car(0, 10.0)]})
        assert r.status_code == 429
    finally:
        routes._SPATIAL_CHECKS_RUNNING.discard("u1")
    assert server.session.post(url, json={"instance_id": "seq", "schema": "objs",
                                          "objects": [car(0, 10.0)]}).status_code == 200
