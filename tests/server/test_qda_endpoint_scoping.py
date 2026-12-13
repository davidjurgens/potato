"""
What the QDA read endpoints give an annotator, on the served app.

An annotator's case list holds the cases of their own items only (case
names often name participants); they cannot filter on an item's own fields,
which can hold what they are not shown; a participant the study has sent
away reads no item text through any of the corpus tools or code memos; and
a code's colour must be a colour.
"""

from unittest.mock import patch

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

ITEMS = [
    {"id": "i1", "text": "The commute was too long.", "gold": "pos", "participant_id": "P1"},
    {"id": "i2", "text": "My commute is short.", "gold": "neg", "participant_id": "P2"},
    {"id": "i3", "text": "A commute nobody else reads.", "gold": "pos",
     "participant_id": "Hidden Person"},
]
SCHEMES = [{"name": "codes", "description": "Codes", "annotation_type": "span",
            "codebook": True, "labels": ["Time", "Cost"]}]


def _login(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _code(iid, phrase):
    text = next(i["text"] for i in ITEMS if i["id"] == iid)
    start = text.index(phrase)
    return {"schema": "codes", "name": "Time", "title": "Time", "start": start,
            "end": start + len(phrase), "value": phrase}


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("qda_endpoint_scoping")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"qda_mode": {"enabled": True},
                           "assignment_strategy": "fixed_order",
                           "max_annotations_per_user": 2,
                           "search": {"annotator_claim": False}})
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    alice = _login(srv, "alice")
    for iid in ("i1", "i2"):
        r = alice.post(f"{srv.base_url}/updateinstance", json={
            "instance_id": iid, "annotations": {},
            "span_annotations": [_code(iid, "commute")]})
        assert r.status_code == 200, r.text
    srv.alice = alice
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _admin(server):
    return {"X-API-Key": server.admin_api_key}


def _queue(user):
    from potato.user_state_management import get_user_state_manager
    return sorted(str(i) for i in get_user_state_manager().get_user_state(user)
                  .get_assigned_instance_ids())


def test_the_fixture_keeps_one_item_out_of_alices_queue(server):
    assert _queue("alice") == ["i1", "i2"]


def test_an_annotators_case_list_holds_only_their_items_cases(server):
    body = server.alice.get(f"{server.base_url}/api/codebook/segments",
                            params={"facets": 1}).json()
    assert {c["name"] for c in body["facets"]["cases"]} == {"P1", "P2"}
    admin = requests.get(f"{server.base_url}/api/codebook/segments",
                         params={"facets": 1}, headers=_admin(server)).json()
    assert {c["name"] for c in admin["facets"]["cases"]} == {"P1", "P2", "Hidden Person"}


def test_an_annotator_cannot_filter_on_an_items_own_fields(server):
    for value in ("pos", "neg", ""):
        body = server.alice.get(f"{server.base_url}/api/codebook/segments",
                                params={"attribute": "gold", "value": value}).json()
        assert body["total"] == 0, value
    admin = requests.get(f"{server.base_url}/api/codebook/segments",
                         params={"attribute": "gold", "value": "pos"},
                         headers=_admin(server)).json()
    assert [s["instance_id"] for s in admin["segments"]] == ["i1"]


READS = [
    ("/api/codebook/kwic", {"q": "commute"}),
    ("/api/codebook/words", {}),
    ("/api/codebook/speakers", {}),
    ("/api/codebook/segments", {}),
    ("/api/codebook/autocode/preview", {"kind": "search", "q": "commute",
                                        "code": "codes::Time"}),
]


@pytest.mark.parametrize("path,params", READS)
def test_corpus_reads_serve_a_participant_in_the_study(server, path, params):
    r = server.alice.get(f"{server.base_url}{path}", params=params)
    assert r.status_code == 200, r.text


@pytest.fixture
def alice_sent_away():
    from potato.server_utils import item_access
    real = item_access.excluded
    with patch.object(item_access, "excluded",
                      lambda state: state.get_user_id() == "alice" or real(state)):
        yield


@pytest.mark.parametrize("path,params", READS)
def test_corpus_reads_refuse_a_participant_sent_away(server, alice_sent_away, path, params):
    r = server.alice.get(f"{server.base_url}{path}", params=params)
    assert r.status_code == 403, (path, r.status_code, r.text[:200])
    assert "commute" not in r.text


def _code_id(server, name):
    body = requests.get(f"{server.base_url}/api/codebook/segments",
                        params={"facets": 1}, headers=_admin(server)).json()
    return body["facets"]["code_ids"][name]


def test_code_memos_refuse_a_participant_sent_away(server, alice_sent_away):
    cid = _code_id(server, "Time")
    assert server.alice.get(f"{server.base_url}/api/memos",
                            params={"code_id": cid}).status_code == 403
    r = server.alice.post(f"{server.base_url}/api/memos",
                          json={"code_id": cid, "body": "note", "visibility": "shared"})
    assert r.status_code == 403


def test_code_memos_still_work_for_a_participant(server):
    cid = _code_id(server, "Time")
    r = server.alice.post(f"{server.base_url}/api/memos",
                          json={"code_id": cid, "body": "Time means waiting."})
    assert r.status_code in (200, 201), r.text


def test_a_code_colour_must_be_a_colour(server):
    r = server.alice.post(f"{server.base_url}/api/codebook",
                          json={"name": "Beacon", "color": "url(https://attacker.example/x)"})
    assert r.status_code == 400, r.text
    ok = server.alice.post(f"{server.base_url}/api/codebook",
                           json={"name": "Calm", "color": "#4e79a7"})
    assert ok.status_code in (200, 201), ok.text
    cid = ok.json()["code"]["id"]
    bad = server.alice.patch(f"{server.base_url}/api/codebook/{cid}",
                             json={"color": "red;background:url(x)"})
    assert bad.status_code == 400, bad.text


def test_word_counts_say_when_they_stopped_early(server):
    from potato.codebook import api
    with patch.object(api, "MAX_WORD_ITEMS", 1):
        body = requests.get(f"{server.base_url}/api/codebook/words",
                            headers=_admin(server)).json()
    assert body["capped"] is True and body["items"] == 1


def test_a_recolour_proposal_must_carry_a_colour(server):
    cid = _code_id(server, "Cost")
    r = server.alice.post(f"{server.base_url}/api/codebook/proposals",
                          json={"op": "recolor",
                                "payload": {"code_id": cid, "color": "url(https://x.example/a)"}})
    assert r.status_code == 400, r.text
