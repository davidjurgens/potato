"""
/api/codebook/segments and /codebook/segments: every passage coded with a
code, across items, on the served app.

Access is the point to pin down: an annotator sees only their own segments,
whatever ``coder`` they ask for; an admin sees everyone's and can narrow by
coder. Each segment carries the words it covers, sliced from the item, plus
the position in the viewer's own queue that the "Open item" button sends to
``go_to``.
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

TEXT_1 = "The commute was too long and the pay was low."
TEXT_2 = "I left because of my manager."
ITEMS = [
    {"id": "i1", "text": TEXT_1, "site": "A", "participant_id": "P1"},
    {"id": "i2", "text": TEXT_2, "site": "B", "participant_id": "P2"},
]
SCHEMES = [{
    "name": "codes", "description": "Codes", "annotation_type": "span",
    "codebook": True, "labels": ["Time", "Cost", "People"],
}]


def _span(name, text, phrase):
    start = text.index(phrase)
    return {"schema": "codes", "name": name, "title": name,
            "start": start, "end": start + len(phrase), "value": phrase}


def _login(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _save(server, s, iid, spans):
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": iid, "annotations": {}, "span_annotations": spans})
    assert r.status_code == 200, r.text


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("codebook_segments_api")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"qda_mode": {"enabled": True}},
    )
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")

    alice = _login(srv, "alice")
    _save(srv, alice, "i1", [_span("Time", TEXT_1, "commute was too long")])
    _save(srv, alice, "i2", [_span("People", TEXT_2, "my manager")])
    bob = _login(srv, "bob")
    _save(srv, bob, "i1", [_span("Cost", TEXT_1, "pay was low"),
                           _span("Time", TEXT_1, "too long")])
    srv.alice, srv.bob = alice, bob
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _admin(server):
    return {"X-API-Key": server.admin_api_key}


def _get(server, session=None, headers=None, **params):
    getter = session.get if session is not None else requests.get
    return getter(f"{server.base_url}/api/codebook/segments",
                  params=params, headers=headers or {})


def test_anonymous_caller_is_refused(server):
    assert _get(server).status_code == 401


def test_annotator_sees_only_their_own_segments(server):
    r = _get(server, server.alice)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scope"] == "own"
    assert {s["coder"] for s in body["segments"]} == {"alice"}
    assert body["total"] == 2
    assert body["coders"] == ["alice"]


def test_annotator_cannot_read_another_coder_by_asking(server):
    body = _get(server, server.alice, coder="bob").json()
    assert body["total"] == 0
    assert body["segments"] == []


def test_admin_sees_every_coder(server):
    body = _get(server, headers=_admin(server)).json()
    assert body["scope"] == "all"
    assert body["total"] == 4
    assert body["coders"] == ["alice", "bob"]


def test_code_filter_returns_the_covered_words_with_context(server):
    body = _get(server, headers=_admin(server), code="codes::Time").json()
    assert body["total"] == 2
    texts = sorted(s["text"] for s in body["segments"])
    assert texts == ["commute was too long", "too long"]
    seg = next(s for s in body["segments"] if s["text"] == "commute was too long")
    assert seg["before"] == "The "
    assert seg["after"] == " and the pay was low."
    assert seg["instance_id"] == "i1" and seg["kind"] == "span"


def test_bare_code_name_works(server):
    assert _get(server, headers=_admin(server), code="Cost").json()["total"] == 1


def test_code_counts_ignore_the_code_filter(server):
    body = _get(server, headers=_admin(server), code="codes::Cost").json()
    counts = {c["name"]: c["count"] for c in body["codes"]}
    assert counts == {"Time": 2, "Cost": 1, "People": 1}


def test_admin_coder_filter(server):
    body = _get(server, headers=_admin(server), coder="bob").json()
    assert {s["coder"] for s in body["segments"]} == {"bob"}
    assert body["total"] == 2


def test_attribute_filter_reads_item_metadata(server):
    body = _get(server, headers=_admin(server), attribute="site", value="B").json()
    assert [s["instance_id"] for s in body["segments"]] == ["i2"]


def test_case_filter_and_facets(server):
    body = _get(server, headers=_admin(server), facets=1).json()
    cases = {c["name"]: c["id"] for c in body["facets"]["cases"]}
    assert set(cases) == {"P1", "P2"}
    only_p1 = _get(server, headers=_admin(server), case=cases["P1"]).json()
    assert {s["instance_id"] for s in only_p1["segments"]} == {"i1"}
    assert {s["case_name"] for s in only_p1["segments"]} == {"P1"}


def test_position_is_the_viewers_queue_index(server):
    from potato.user_state_management import get_user_state_manager
    ordering = list(get_user_state_manager().get_user_state("alice").instance_id_ordering)
    for seg in _get(server, server.alice).json()["segments"]:
        assert seg["position"] == ordering.index(seg["instance_id"])


def test_paging(server):
    first = _get(server, headers=_admin(server), limit=3).json()
    rest = _get(server, headers=_admin(server), limit=3, offset=3).json()
    assert len(first["segments"]) == 3 and len(rest["segments"]) == 1
    seen = {(s["coder"], s["instance_id"], s["start"]) for s in first["segments"] + rest["segments"]}
    assert len(seen) == 4


def test_page_renders_for_a_signed_in_user(server):
    r = server.alice.get(f"{server.base_url}/codebook/segments")
    assert r.status_code == 200
    assert 'id="cbs-list"' in r.text


def test_page_redirects_anonymous_visitors(server):
    r = requests.get(f"{server.base_url}/codebook/segments", allow_redirects=False)
    assert r.status_code in (301, 302, 303)


def test_stale_worklist_jumps_by_the_users_own_queue(server):
    """The codebook worklist's "Go" used the item's position in the
    project; go_to indexes the user's own queue, so it opened the wrong item
    whenever the two orders differed."""
    from potato.user_state_management import get_user_state_manager
    carol = _login(server, "carol")
    state = get_user_state_manager().get_user_state("carol")
    state.instance_id_ordering.reverse()
    ordering = list(state.instance_id_ordering)
    assert ordering.index("i1") == 1       # the project's own order has it at 0

    _save(server, carol, "i1", [_span("Time", TEXT_1, "commute")])
    assert carol.post(f"{server.base_url}/api/codebook",
                      json={"name": "Later code"}).status_code == 200
    stale = carol.get(f"{server.base_url}/api/codebook/stale").json()["stale"]
    row = next(r for r in stale if r["instance_id"] == "i1")
    assert row["index"] == 1


def test_a_finished_coder_gets_no_jump_position(server):
    """go_to does nothing once a coder's queue is finished; the page would
    land on the completion page, so no "Open item" is offered."""
    dave = _login(server, "dave")
    _save(server, dave, "i1", [_span("Cost", TEXT_1, "pay was low")])
    _save(server, dave, "i2", [_span("People", TEXT_2, "manager")])
    assert "Thank" in dave.get(f"{server.base_url}/annotate").text   # finished
    segments = _get(server, dave).json()["segments"]
    assert len(segments) == 2
    assert all("position" not in s for s in segments)
