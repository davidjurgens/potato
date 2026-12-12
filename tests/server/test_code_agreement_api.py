"""
/admin/api/code_agreement and /admin/api/code_comparison on the served app.

Two coders code the same transcript. The numbers are worked by hand from
the spans below, so the test does not lean on the module's own arithmetic.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

T1 = "abcdefghij"            # 10 characters
T2 = "klmnopqrst"
T4 = "uvwxyzabcd"            # 10 characters
ITEMS = [{"id": "t1", "text": T1}, {"id": "t2", "text": T2}, {"id": "t3", "text": "only alice"},
         {"id": "t4", "text": T4}]
SCHEMES = [
    {"name": "codes", "description": "Codes", "annotation_type": "span",
     "codebook": True, "labels": ["X", "Y", "Z"]},
    {"name": "themes", "description": "Themes", "annotation_type": "multiselect",
     "codebook": True, "labels": ["X", "Y"]},
]


def _span(name, start, end):
    return {"schema": "codes", "name": name, "title": name, "start": start, "end": end,
            "value": name}


def _login(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _save(server, s, iid, spans, labels=None):
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": iid, "annotations": labels or {}, "span_annotations": spans})
    assert r.status_code == 200, r.text


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("code_agreement_api")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"qda_mode": {"enabled": True}})
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    alice, bob = _login(srv, "alice"), _login(srv, "bob")
    # t1, code X: alice [0, 5), bob [0, 4)  -> kappa 0.8 on t1 alone.
    # t2, code X: neither; code Y: alice [0, 10), bob [0, 10).
    _save(srv, alice, "t1", [_span("X", 0, 5)], {"themes:::X": "X"})
    _save(srv, bob, "t1", [_span("X", 0, 4)], {"themes:::Y": "Y"})
    _save(srv, alice, "t2", [_span("Y", 0, 10)], {"themes:::X": "X"})
    _save(srv, bob, "t2", [_span("Y", 0, 10)], {"themes:::X": "X"})
    _save(srv, alice, "t3", [_span("X", 0, 4)])     # bob never saved t3
    # t4: alice applies the whole-item code X; bob codes a span (Z) and no
    # whole-item code. He saved the item, so for themes::X he said "no".
    _save(srv, alice, "t4", [], {"themes:::X": "X"})
    _save(srv, bob, "t4", [_span("Z", 0, 2)])
    srv.alice = alice
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _admin(server):
    return {"X-API-Key": server.admin_api_key}


def _codes(server, **params):
    r = requests.get(f"{server.base_url}/admin/api/code_agreement",
                     params=params, headers=_admin(server))
    assert r.status_code == 200, r.text
    return {c["code"]: c for c in r.json()["codes"]}, r.json()


def test_requires_admin(server):
    assert server.alice.get(f"{server.base_url}/admin/api/code_agreement").status_code == 403
    assert requests.get(f"{server.base_url}/admin/api/code_comparison",
                        params={"coder_a": "alice", "coder_b": "bob"}).status_code == 403


def test_span_code_kappa_pools_both_items(server):
    codes, body = _codes(server)
    assert body["n_items_compared"] == 3          # t3 has one coder
    x = codes["codes::X"]
    # t1 + t2 + t4, 30 characters: n11 = 4, n10 = 1, n00 = 25.
    # po = 29/30, pa = 5/30, pb = 4/30,
    # pe = (5/30)(4/30) + (25/30)(26/30) = 670/900,
    # kappa = (29/30 - 670/900) / (1 - 670/900) = 200/230 = 0.869565...
    assert x["kappa"] == pytest.approx(200 / 230, abs=1e-3)
    assert x["percent_agreement"] == pytest.approx(29 / 30, abs=1e-3)
    assert x["overlap"] == pytest.approx(0.8)
    assert x["unit"] == "character" and x["items_coded"] == 1


def test_identical_coding_is_perfect(server):
    codes, _ = _codes(server)
    assert codes["codes::Y"]["kappa"] == 1.0
    assert codes["codes::Y"]["alpha"] == 1.0


def test_whole_item_codes_use_items_as_units(server):
    codes, _ = _codes(server)
    x = codes["themes::X"]
    # t1: alice X, bob not; t2: both X; t4: alice X, bob saved it with
    # nothing chosen. A coder who saved an item counts for whole-item codes
    # as for span codes; t4 used to be skipped, giving 1/2.
    assert x["unit"] == "item"
    assert x["percent_agreement"] == pytest.approx(1 / 3, abs=1e-3)


def test_comparison_lists_items_most_different_first(server):
    r = requests.get(f"{server.base_url}/admin/api/code_comparison",
                     params={"coder_a": "alice", "coder_b": "bob"}, headers=_admin(server))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["instance_id"] for i in items] == ["t1", "t4", "t2"]
    assert items[0]["a_only"] == 1 and items[0]["both"] == 4
    assert set(items[0]["codes_differing"]) == {"codes::X", "themes::X", "themes::Y"}
    assert items[1]["codes_differing"] == ["codes::Z", "themes::X"]
    assert items[2]["codes_differing"] == []


def test_comparison_detail_marks_who_coded_what(server):
    r = requests.get(f"{server.base_url}/admin/api/code_comparison",
                     params={"coder_a": "alice", "coder_b": "bob", "instance_id": "t1"},
                     headers=_admin(server))
    body = r.json()
    field = body["fields"][0]
    assert field["text"] == T1
    x = next(c for c in field["codes"] if c["code"] == "codes::X")
    assert x["ranges"] == [{"start": 0, "end": 4, "state": "both"},
                           {"start": 4, "end": 5, "state": "a"}]
    assert {e["code"]: (e["a"], e["b"]) for e in body["item_codes"]} == {
        "themes::X": (True, False), "themes::Y": (False, True)}


def test_comparison_rejects_bad_coders(server):
    url = f"{server.base_url}/admin/api/code_comparison"
    assert requests.get(url, params={"coder_a": "alice", "coder_b": "alice"},
                        headers=_admin(server)).status_code == 400
    assert requests.get(url, params={"coder_a": "alice", "coder_b": "nobody"},
                        headers=_admin(server)).status_code == 404
    assert requests.get(url, params={"coder_a": "alice", "coder_b": "bob",
                                     "instance_id": "t3"},
                        headers=_admin(server)).status_code == 404
