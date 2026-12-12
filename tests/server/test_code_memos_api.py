"""
Memos about a code (not an item): POST /api/memos with code_id, read back
with GET /api/memos?code_id=. Visibility is the memo's own, as for item
memos; no item is involved, so there is no item check.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

SCHEMES = [{"name": "codes", "description": "Codes", "annotation_type": "span",
            "codebook": True, "labels": ["Cost", "Access"]}]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("code_memos_api")
    data_file = create_test_data_file(test_dir, [{"id": "i1", "text": "The bill."}])
    config_file = create_test_config(test_dir, SCHEMES, data_files=[data_file],
                                     require_password=False,
                                     additional_config={"qda_mode": {"enabled": True}})
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _login(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _code_id(server, s, name):
    facets = s.get(f"{server.base_url}/api/codebook/segments", params={"facets": 1}).json()
    return facets["facets"]["code_ids"][name]


def test_write_and_read_a_memo_about_a_code(server):
    s = _login(server, "ann")
    cid = _code_id(server, s, "Cost")
    r = s.post(f"{server.base_url}/api/memos",
               json={"code_id": cid, "body": "Cost means money, not effort.",
                     "visibility": "shared"})
    assert r.status_code == 200, r.text
    assert r.json()["memo"]["instance_id"] == ""
    memos = s.get(f"{server.base_url}/api/memos", params={"code_id": cid}).json()["memos"]
    assert [m["body"] for m in memos] == ["Cost means money, not effort."]
    # Not on any item.
    item = s.get(f"{server.base_url}/api/memos", params={"instance_id": "i1"}).json()["memos"]
    assert item == []


def test_a_private_code_memo_is_its_authors(server):
    a, b = _login(server, "priv_a"), _login(server, "priv_b")
    cid = _code_id(server, a, "Access")
    a.post(f"{server.base_url}/api/memos", json={"code_id": cid, "body": "mine",
                                                 "visibility": "private"})
    seen_b = b.get(f"{server.base_url}/api/memos", params={"code_id": cid}).json()["memos"]
    assert "mine" not in [m["body"] for m in seen_b]


def test_replies_follow_the_thread(server):
    s = _login(server, "rep")
    cid = _code_id(server, s, "Cost")
    root = s.post(f"{server.base_url}/api/memos", json={"code_id": cid, "body": "q?",
                                                        "visibility": "shared"}).json()["memo"]
    r = s.post(f"{server.base_url}/api/memos/{root['id']}/reply", json={"body": "a."})
    assert r.status_code == 201, r.text
    bodies = [m["body"] for m in s.get(f"{server.base_url}/api/memos",
                                       params={"code_id": cid}).json()["memos"]]
    assert bodies[-2:] == ["q?", "a."]


def test_bad_requests(server):
    s = _login(server, "bad")
    cid = _code_id(server, s, "Cost")
    url = f"{server.base_url}/api/memos"
    assert s.post(url, json={"code_id": "nope", "body": "x"}).status_code == 400
    assert s.post(url, json={"code_id": cid, "body": "  "}).status_code == 400
    assert s.post(url, json={"code_id": cid, "body": "x", "issue": True}).status_code == 400
    assert s.post(url, json={"code_id": cid, "body": "x",
                             "anchor": {"start": 0, "end": 1}}).status_code == 400
    assert s.post(url, json=[1]).status_code == 400
    assert requests.get(url, params={"code_id": cid}).status_code == 401
