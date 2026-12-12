"""
Auto-coding, keyword in context, word frequency and speakers, on the
served app.

Auto-coding writes through /updateinstance as the coder, so a run must
look exactly like the coder's own saves: spans on their record, the item
counting them as an annotator, and nothing else of theirs disturbed. Undo
removes what the run added and nothing more.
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

I1 = ("Interviewer: How was it?\nPat: The commute was long and the commute cost "
      "money.\nInterviewer: Anything else?\nPat: No.")
I2 = "Sam: I never commute.\nInterviewer: Why?"
I3 = "Nothing relevant here."
ITEMS = [{"id": "i1", "text": I1}, {"id": "i2", "text": I2}, {"id": "i3", "text": I3}]
SCHEMES = [
    {"name": "codes", "description": "Codes", "annotation_type": "span",
     "codebook": True, "labels": ["A", "B"]},
    {"name": "themes", "description": "Themes", "annotation_type": "multiselect",
     "codebook": True, "labels": ["T1", "T2"]},
]


def _login(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("autocode_api")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"qda_mode": {"enabled": True},
                           "search": {"annotator_claim": True}})
    srv = FlaskTestServer(config_file=config_file, debug=False)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _api(server, path):
    return f"{server.base_url}/api/codebook{path}"


def _my_spans(server, s, code="codes::A"):
    body = s.get(_api(server, "/segments"), params={"code": code}).json()
    return sorted((x["instance_id"], x["text"]) for x in body["segments"])


def test_anonymous_and_unauthenticated_are_refused(server):
    assert requests.get(_api(server, "/autocode/preview"),
                        params={"q": "x", "code": "codes::A"}).status_code == 401
    assert requests.get(_api(server, "/kwic"), params={"q": "x"}).status_code == 401


def test_preview_lists_matches_with_context(server):
    s = _login(server, "pre")
    body = s.get(_api(server, "/autocode/preview"),
                 params={"kind": "search", "q": "commut", "code": "codes::A"}).json()
    assert body["total"] == 3 and body["items"] == 2 and body["new"] == 3
    texts = sorted((m["instance_id"], m["text"]) for m in body["matches"])
    assert texts == [("i1", "commute"), ("i1", "commute"), ("i2", "commute")]
    first = next(m for m in body["matches"] if m["instance_id"] == "i2")
    assert first["before"] == "Sam: I never " and first["after"] == ".\nInterviewer: Why?"


def test_bad_codes_are_refused(server):
    s = _login(server, "bad")
    url = _api(server, "/autocode/preview")
    assert s.get(url, params={"q": "x", "code": "A"}).status_code == 400
    assert s.get(url, params={"q": "x", "code": "codes::Nope"}).status_code == 404
    assert s.get(url, params={"q": "x", "code": "nope::A"}).status_code == 404
    assert s.get(url, params={"q": "", "code": "codes::A"}).status_code == 400


def test_apply_then_undo_a_search_run(server):
    s = _login(server, "ann")
    # A span of the coder's own that the run must leave alone.
    i1_b = I1.index("long")
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "i1", "annotations": {}, "span_annotations": [
            {"schema": "codes", "name": "B", "title": "B", "start": i1_b,
             "end": i1_b + 4, "value": "long"}]})
    assert r.status_code == 200, r.text

    run = s.post(_api(server, "/autocode"), json={
        "kind": "search", "q": "commut", "code": "codes::A"}).json()
    assert run["coded"] == 3 and run["items"] == 2 and run["run_id"]
    assert _my_spans(server, s) == [("i1", "commute"), ("i1", "commute"), ("i2", "commute")]
    assert _my_spans(server, s, "codes::B") == [("i1", "long")]

    # The item side knows the coder annotated i2, as after a page save.
    from potato.item_state_management import get_item_state_manager
    assert "ann" in get_item_state_manager().get_annotators_for_item("i2")

    again = s.post(_api(server, "/autocode"), json={
        "kind": "search", "q": "commut", "code": "codes::A"}).json()
    assert again["coded"] == 0 and again["already_coded"] == 3 and again["run_id"] is None

    runs = s.get(_api(server, "/autocode/runs")).json()["runs"]
    assert [(r["query"], r["coded"], r["undone"]) for r in runs] == [("commut", 3, False)]

    undone = s.post(_api(server, f"/autocode/{run['run_id']}/undo")).json()
    assert undone["removed"] == 3
    assert _my_spans(server, s) == []
    assert _my_spans(server, s, "codes::B") == [("i1", "long")]
    assert s.post(_api(server, f"/autocode/{run['run_id']}/undo")).status_code == 409


def test_another_coder_cannot_undo_my_run(server):
    s = _login(server, "own")
    run = s.post(_api(server, "/autocode"), json={
        "kind": "search", "q": "relevant", "code": "codes::B"}).json()
    other = _login(server, "thief")
    assert other.post(_api(server, f"/autocode/{run['run_id']}/undo")).status_code == 404
    assert _my_spans(server, s, "codes::B") == [("i3", "relevant")]


def test_instance_subset_codes_only_those_items(server):
    s = _login(server, "sub")
    run = s.post(_api(server, "/autocode"), json={
        "kind": "search", "q": "commute", "code": "codes::A",
        "instance_ids": ["i2"]}).json()
    assert run["coded"] == 1
    assert _my_spans(server, s) == [("i2", "commute")]


def test_speaker_turns(server):
    s = _login(server, "spk")
    body = s.get(_api(server, "/autocode/preview"),
                 params={"kind": "speaker", "q": "pat", "code": "codes::A"}).json()
    assert [m["text"] for m in body["matches"]] == [
        "The commute was long and the commute cost money.", "No."]
    speakers = s.get(_api(server, "/speakers")).json()["speakers"]
    assert {(x["name"], x["turns"]) for x in speakers} == {
        ("Interviewer", 3), ("Pat", 2), ("Sam", 1)}


def test_whole_item_code_keeps_the_other_boxes(server):
    s = _login(server, "whole")
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "i2", "annotations": {"themes:::T2": "T2"}, "span_annotations": []})
    assert r.status_code == 200
    run = s.post(_api(server, "/autocode"), json={
        "kind": "speaker", "q": "Sam", "code": "themes::T1"}).json()
    assert run["items"] == 1

    def themes():
        return sorted(x["name"] for x in s.get(_api(server, "/segments")).json()["segments"]
                      if x["schema"] == "themes" and x["instance_id"] == "i2")
    assert themes() == ["T1", "T2"]
    s.post(_api(server, f"/autocode/{run['run_id']}/undo"))
    assert themes() == ["T2"]


def test_kwic_and_words(server):
    s = _login(server, "reader")
    k = s.get(_api(server, "/kwic"), params={"q": "commute"}).json()
    assert k["total"] == 3 and k["items"] == 2
    assert {line["text"] for line in k["lines"]} == {"commute"}
    words = {w["word"]: w for w in s.get(_api(server, "/words")).json()["words"]}
    assert words["commute"]["count"] == 3 and words["commute"]["documents"] == 2
    assert "the" not in words
    # Speaker labels are layout, not words of the transcript.
    assert "interviewer" not in words and "pat" not in words
    with_stop = {w["word"] for w in s.get(_api(server, "/words"),
                                          params={"stopwords": "0"}).json()["words"]}
    assert "the" in with_stop


def test_words_inside_one_codes_passages(server):
    s = _login(server, "wc")
    s.post(_api(server, "/autocode"), json={"kind": "speaker", "q": "Pat", "code": "codes::B"})
    body = s.get(_api(server, "/words"), params={"code": "codes::B"}).json()
    counts = {w["word"]: w["count"] for w in body["words"]}
    assert counts["commute"] == 2 and "interviewer" not in counts
    assert body["items"] == 1


def test_not_offered_outside_qda_mode():
    from potato.codebook import autocode
    assert autocode.enabled({"qda_mode": {"enabled": True}})
    assert not autocode.enabled({})


def test_a_page_save_after_a_run_does_not_duplicate_spans(server):
    """The page posts target_field ''; a run used to store None, and span
    equality includes target_field, so the page's next save doubled them."""
    s = _login(server, "dup")
    s.post(_api(server, "/autocode"), json={"kind": "search", "q": "never commute",
                                            "code": "codes::A"})
    start = I2.index("never commute")
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "i2", "annotations": {}, "span_annotations": [
            {"schema": "codes", "name": "A", "title": "A", "start": start,
             "end": start + 13, "target_field": "", "value": "never commute"}]})
    assert r.status_code == 200
    assert _my_spans(server, s) == [("i2", "never commute")]


def test_undoing_an_earlier_run_leaves_a_later_runs_spans(server):
    s = _login(server, "two")
    first = s.post(_api(server, "/autocode"), json={
        "kind": "search", "q": "commute", "code": "codes::A", "instance_ids": ["i2"]}).json()
    start = I2.index("commute")
    s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": "i2", "annotations": {}, "span_annotations": [
            {"schema": "codes", "name": "A", "title": "A", "start": start, "end": start + 7,
             "target_field": "", "id": f"autocode_{first['run_id'][:12]}_0_0", "value": None}]})
    assert _my_spans(server, s) == []
    second = s.post(_api(server, "/autocode"), json={
        "kind": "search", "q": "commute", "code": "codes::A", "instance_ids": ["i2"]}).json()
    assert second["coded"] == 1
    undone = s.post(_api(server, f"/autocode/{first['run_id']}/undo")).json()
    assert undone["removed"] == 0
    assert _my_spans(server, s) == [("i2", "commute")]
