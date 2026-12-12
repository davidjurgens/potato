"""
Batch E server behaviour: sending an item back for rework (W1), filtering
the admin instances table (W2), and AI code suggestions (Q9).

The suggestion tests replace the AI endpoint in-process (FlaskTestServer runs
the app in this process) with one that answers a fixed JSON, so what is
tested is Potato's handling: quotes located in the text, unknown codes and
absent quotes dropped, already-coded passages skipped, and an accepted
suggestion saved as the coder's span.
"""

import json
from unittest.mock import patch

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

T1 = "The commute is long and the copay went up."
ITEMS = [{"id": "i1", "text": T1}, {"id": "i2", "text": "Nothing to say."}]
SCHEMES = [
    {"name": "codes", "description": "Codes", "annotation_type": "span", "codebook": True,
     "labels": [{"name": "access", "description": "Getting to care"},
                {"name": "cost", "description": "Money"}]},
    {"name": "mood", "description": "Mood", "annotation_type": "radio",
     "labels": ["calm", "upset"]},
    {"name": "tags", "description": "Tags", "annotation_type": "multiselect",
     "labels": ["ns::odd", "plain"]},
]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("rework_filters_suggest")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], require_password=False,
        additional_config={"qda_mode": {"enabled": True},
                           "review_workflow": {"enabled": True, "auto_enroll": True},
                           "ai_support": {"enabled": True, "endpoint_type": "openai",
                                          "ai_config": {"model": "x", "api_key": "EMPTY",
                                                        "base_url": "http://127.0.0.1:9/v1"}}})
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


def _admin(server):
    return {"X-API-Key": server.admin_api_key}


def _save(server, s, iid, labels=None, spans=None):
    r = s.post(f"{server.base_url}/updateinstance", json={
        "instance_id": iid, "annotations": labels or {}, "span_annotations": spans or []})
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------- W2


def test_instances_filter_by_annotator_label_and_disagreement(server):
    a, b = _login(server, "fa"), _login(server, "fb")
    _save(server, a, "i1", {"mood:::calm": "calm"})
    _save(server, b, "i1", {"mood:::upset": "upset"})
    _save(server, a, "i2", {"mood:::calm": "calm"})
    url = f"{server.base_url}/admin/api/instances"

    def ids(**params):
        r = requests.get(url, params=params, headers=_admin(server))
        assert r.status_code == 200, r.text
        return sorted(i["id"] for i in r.json()["instances"])

    assert ids(annotator="fb") == ["i1"]
    assert ids(label="mood::upset") == ["i1"]
    assert ids(label="calm") == ["i1", "i2"]
    assert ids(min_disagreement="0.4") == ["i1"]
    assert requests.get(url, params={"min_disagreement": "lots"},
                        headers=_admin(server)).status_code == 400
    assert requests.get(url, params={"page": "x"}, headers=_admin(server)).status_code == 400
    # The page's choices: every chosen label, not only each item's most common.
    options = requests.get(url, params={"annotator": "fb"}, headers=_admin(server)).json()["filter_options"]
    assert {"mood::calm", "mood::upset"} <= set(options["labels"])
    assert {"fa", "fb"} <= set(options["annotators"])


# --------------------------------------------------------------------- W1


def test_rework_reopens_a_finished_annotator_and_opens_an_issue(server):
    s = _login(server, "rw")
    _save(server, s, "i1", {"mood:::calm": "calm"})
    _save(server, s, "i2", {"mood:::calm": "calm"})
    assert "Thank" in s.get(f"{server.base_url}/annotate").text      # finished
    r = requests.post(f"{server.base_url}/admin/api/review/rework", headers=_admin(server),
                      json={"instance_id": "i1", "annotator": "rw",
                            "note": "The mood here is upset, not calm."})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["reopened"] is True
    page = s.get(f"{server.base_url}/annotate").text
    assert "Thank" not in page and 'value="i1"' in page
    issues = s.get(f"{server.base_url}/api/memos/issues", params={"assignee": "me"}).json()
    mine = [i for i in issues.get("issues", []) if i["id"] == body["memo_id"]]
    assert mine and "upset, not calm" in mine[0]["body"] and mine[0]["status"] == "open"
    listed = requests.get(f"{server.base_url}/admin/api/review/rework", headers=_admin(server),
                          params={"instance_id": "i1"}).json()["requests"]
    assert listed[0]["open"] is True and listed[0]["username"] == "rw"
    board = requests.get(f"{server.base_url}/admin/api/review/board",
                         headers=_admin(server)).json()["board"]
    card = next(c for col in board.values() for c in col if c["instance_id"] == "i1")
    assert card["rework_open"] >= 1 and "rw" in card["annotators"]


def test_next_at_the_end_still_finishes_during_rework(server):
    """The open request keeps the page from finishing the annotator on its
    own; it does not trap them. Next past the last item finishes as before."""
    s = _login(server, "rw_next")
    _save(server, s, "i1", {"mood:::calm": "calm"})
    _save(server, s, "i2", {"mood:::calm": "calm"})
    s.get(f"{server.base_url}/annotate")
    requests.post(f"{server.base_url}/admin/api/review/rework", headers=_admin(server),
                  json={"instance_id": "i1", "annotator": "rw_next", "note": "Recheck."})
    assert 'value="i1"' in s.get(f"{server.base_url}/annotate").text
    page = s.post(f"{server.base_url}/annotate", json={"action": "next_instance"}).text
    assert 'value="i2"' in page and "Thank" not in page
    s.post(f"{server.base_url}/annotate", json={"action": "next_instance"})
    assert "Thank" in s.get(f"{server.base_url}/annotate").text


def test_rework_needs_a_note_and_a_real_annotation(server):
    url = f"{server.base_url}/admin/api/review/rework"
    assert requests.post(url, headers=_admin(server),
                         json={"instance_id": "i1", "annotator": "fa", "note": " "}).status_code == 400
    assert requests.post(url, headers=_admin(server),
                         json={"instance_id": "i2", "annotator": "nobody",
                               "note": "x"}).status_code == 404
    assert requests.post(url, json={"instance_id": "i1", "annotator": "fa",
                                    "note": "x"}).status_code in (401, 403)


# --------------------------------------------------------------------- Q9


class _FakeEndpoint:
    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def query(self, prompt, output_format=None):
        self.prompts.append(prompt)
        return json.dumps(self.reply)


def _suggest(server, s, fake, cooldown=0):
    with patch("potato.codebook.suggest._endpoint", return_value=fake), \
            patch("potato.codebook.suggest.COOLDOWN_SECONDS", cooldown):
        return s.post(f"{server.base_url}/api/codebook/suggest", json={"instance_id": "i1"})


def test_suggestions_are_located_and_filtered(server):
    s = _login(server, "sg")
    fake = _FakeEndpoint({"suggestions": [
        {"code": "access", "quote": "The commute is long", "reason": "travel"},
        {"code": "cost", "quote": "copay   went up", "reason": "money"},      # spacing differs
        {"code": "nope", "quote": "The commute", "reason": "not a code"},
        {"code": "cost", "quote": "never in the text", "reason": "absent"},
    ]})
    r = _suggest(server, s, fake)
    assert r.status_code == 200, r.text
    got = [(x["name"], x["text"]) for x in r.json()["suggestions"]]
    assert got == [("access", "The commute is long"), ("cost", "copay went up")]
    # The codebook's definitions reach the model.
    assert "access: Getting to care" in fake.prompts[0] and T1 in fake.prompts[0]


def test_accepting_saves_the_span_and_it_is_not_suggested_again(server):
    s = _login(server, "acc")
    fake = _FakeEndpoint({"suggestions": [
        {"code": "access", "quote": "The commute is long", "reason": "travel"}]})
    sug = _suggest(server, s, fake).json()["suggestions"][0]
    r = s.post(f"{server.base_url}/api/codebook/suggest/accept",
               json={"instance_id": "i1", "code": sug["code"], "start": sug["start"],
                     "end": sug["end"]})
    assert r.status_code == 200, r.text
    segs = s.get(f"{server.base_url}/api/codebook/segments", params={"code": "codes::access"}).json()
    assert [x["text"] for x in segs["segments"]] == ["The commute is long"]
    assert _suggest(server, s, fake).json()["suggestions"] == []


def test_accept_rejects_offsets_outside_the_text(server):
    s = _login(server, "bad_acc")
    r = s.post(f"{server.base_url}/api/codebook/suggest/accept",
               json={"instance_id": "i1", "code": "codes::access", "start": 0, "end": 9999})
    assert r.status_code == 400


def test_an_unreachable_endpoint_is_a_clean_error(server):
    s = _login(server, "down")

    class _Down:
        def query(self, prompt, output_format=None):
            raise RuntimeError("connection refused")
    r = _suggest(server, s, _Down())
    assert r.status_code == 502 and "did not answer" in r.json()["error"]


def test_rework_does_not_reopen_an_excluded_participant(server):
    """Screened out, failed training or blocked: finished, and staying so."""
    s = _login(server, "rw_out")
    _save(server, s, "i1", {"mood:::calm": "calm"})
    _save(server, s, "i2", {"mood:::calm": "calm"})
    s.get(f"{server.base_url}/annotate")
    with patch("potato.server_utils.item_access.excluded", return_value=True):
        r = requests.post(f"{server.base_url}/admin/api/review/rework", headers=_admin(server),
                          json={"instance_id": "i1", "annotator": "rw_out", "note": "Recheck."})
    assert r.status_code == 200 and r.json()["reopened"] is False


def test_a_quote_past_what_the_model_saw_is_dropped(server):
    s = _login(server, "sg_cut")
    fake = _FakeEndpoint({"suggestions": [
        {"code": "access", "quote": "The commute", "reason": "in view"},
        {"code": "cost", "quote": "copay went up", "reason": "past the cut"}]})
    with patch("potato.codebook.suggest.MAX_TEXT_CHARS", 20):
        got = _suggest(server, s, fake).json()["suggestions"]
    assert [g["text"] for g in got] == ["The commute"]
    assert "copay" not in fake.prompts[0]


def test_a_repeated_quote_moves_to_the_next_occurrence(server):
    s = _login(server, "sg_rep")
    fake = _FakeEndpoint({"suggestions": [{"code": "access", "quote": "e c", "reason": "x"}]})
    first = _suggest(server, s, fake).json()["suggestions"][0]
    assert (first["start"], first["end"]) == (2, 5)
    s.post(f"{server.base_url}/api/codebook/suggest/accept",
           json={"instance_id": "i1", "code": first["code"], "start": 2, "end": 5})
    again = _suggest(server, s, fake).json()["suggestions"]
    assert [(g["start"], g["end"]) for g in again] == [(26, 29)]


def test_suggestions_are_rate_limited_per_coder(server):
    s, other = _login(server, "sg_rate"), _login(server, "sg_rate2")
    fake = _FakeEndpoint({"suggestions": []})
    assert _suggest(server, s, fake, cooldown=60).status_code == 200
    assert _suggest(server, s, fake, cooldown=60).status_code == 429
    assert _suggest(server, other, fake, cooldown=60).status_code == 200


def test_a_label_containing_the_separator_still_filters(server):
    s = _login(server, "f_sep")
    _save(server, s, "i2", {"tags:::ns::odd": "ns::odd"})
    url = f"{server.base_url}/admin/api/instances"
    for label in ("tags::ns::odd", "ns::odd"):
        r = requests.get(url, params={"label": label}, headers=_admin(server))
        assert [i["id"] for i in r.json()["instances"]] == ["i2"], label
