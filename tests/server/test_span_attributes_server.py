"""Per-span attributes through the real save and read routes.

The browser saves a span with `{type: "span", schema, state: [...]}` and an
attribute edit resends the same span with new `attributes`. The server keeps
ONE span and replaces its values; a save without the key keeps them; values
the scheme does not declare are dropped. `/api/spans` returns what is stored,
and the page-level (`span_annotations`) format used by MCP takes the same key.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import TestConfigManager

SCHEMES = [{
    "annotation_type": "span",
    "name": "evidence",
    "description": "Highlight claims",
    "labels": ["claim", "evidence"],
    "attributes": [
        {"name": "stance", "type": "select", "options": ["for", "against", "neutral"],
         "labels": ["claim"], "required": True},
        {"name": "hedged", "type": "bool"},
    ],
}]

# The helper's items: "1" -> "Test item 1"; the claim is "Test item" (0, 9).

@pytest.fixture(scope="module")
def server():
    with TestConfigManager("span_attributes_server", SCHEMES) as cfg:
        srv = FlaskTestServer(port=find_free_port(), config_file=cfg.config_path)
        if not srv.start():
            pytest.fail("Failed to start Flask server")
        yield srv
        srv.stop()


def _session(server, name):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": name, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": name, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _save(s, server, instance_id, **extra):
    state = {"name": "claim", "start": 0, "end": 9, "title": "claim", "value": 1,
             "target_field": "", "span_id": "evidence_claim_0_9"}
    state.update(extra)
    r = s.post(f"{server.base_url}/updateinstance",
               json={"type": "span", "schema": "evidence", "state": [state],
                     "instance_id": instance_id})
    assert r.status_code == 200, r.text
    return r


def _spans(s, server, instance_id):
    r = s.get(f"{server.base_url}/api/spans/{instance_id}")
    assert r.status_code == 200, r.text
    return r.json()["spans"]


def test_editing_attributes_keeps_one_span(server):
    s = _session(server, "editor")
    _save(s, server, "1", attributes={"stance": "for"})
    _save(s, server, "1", attributes={"stance": "against", "hedged": True})

    spans = _spans(s, server, "1")
    assert len(spans) == 1
    assert spans[0]["attributes"] == {"stance": "against", "hedged": True}
    assert spans[0]["id"] == "evidence_claim_0_9"


def test_a_save_without_the_key_keeps_them(server):
    s = _session(server, "keeper")
    _save(s, server, "1", attributes={"stance": "neutral"})
    _save(s, server, "1")          # an older page re-saving the span
    assert _spans(s, server, "1")[0]["attributes"] == {"stance": "neutral"}


def test_undeclared_or_wrong_values_are_dropped(server):
    s = _session(server, "sloppy")
    _save(s, server, "1", attributes={"stance": "maybe", "mood": "x", "hedged": True})
    assert _spans(s, server, "1")[0]["attributes"] == {"hedged": True}


@pytest.mark.parametrize("sent, kept", [
    # Not an option: that attribute keeps its stored value. The dict is
    # still the span's complete set, so `hedged`, not sent, is cleared.
    ({"stance": "maybe"}, {"stance": "for"}),
    # Not an object at all: treated as not sent, and everything is kept.
    (None, {"stance": "for", "hedged": True}),
    (["for"], {"stance": "for", "hedged": True}),
    ("for", {"stance": "for", "hedged": True}),
])
def test_a_bad_value_keeps_the_stored_one(server, sent, kept):
    """Bad input used to store nothing in place of the annotator's choice."""
    s = _session(server, f"keep_{type(sent).__name__}")
    _save(s, server, "1", attributes={"stance": "for", "hedged": True})
    _save(s, server, "1", attributes=sent)
    assert _spans(s, server, "1")[0]["attributes"] == kept


def test_a_mixed_save_keeps_its_valid_part_and_the_stored_rest(server):
    s = _session(server, "mixed")
    _save(s, server, "1", attributes={"stance": "for"})
    _save(s, server, "1", attributes={"stance": "maybe", "hedged": True})
    assert _spans(s, server, "1")[0]["attributes"] == {"stance": "for", "hedged": True}


def test_blank_values_and_an_empty_object_still_clear(server):
    s = _session(server, "clearer")
    _save(s, server, "1", attributes={"stance": "for", "hedged": True})
    _save(s, server, "1", attributes={"stance": "", "hedged": True})
    assert _spans(s, server, "1")[0]["attributes"] == {"hedged": True}
    _save(s, server, "1", attributes={})
    assert "attributes" not in _spans(s, server, "1")[0]


def test_a_span_without_attributes_reads_back_without_the_key(server):
    s = _session(server, "plain")
    _save(s, server, "1")
    assert "attributes" not in _spans(s, server, "1")[0]


def test_the_page_level_format_takes_them(server):
    # The shape MCP's submit_annotation posts.
    s = _session(server, "agent")
    span = {"schema": "evidence", "name": "claim", "title": "claim",
            "start": 0, "end": 9, "value": 1, "attributes": {"stance": "for"}}
    for stance in ("for", "against"):
        span["attributes"] = {"stance": stance}
        r = s.post(f"{server.base_url}/updateinstance",
                   json={"instance_id": "1", "annotations": {},
                         "span_annotations": [span]})
        assert r.status_code == 200, r.text
    spans = _spans(s, server, "1")
    assert len(spans) == 1
    assert spans[0]["attributes"] == {"stance": "against"}


def test_deleting_the_span_removes_it(server):
    s = _session(server, "deleter")
    _save(s, server, "1", attributes={"stance": "for"})
    r = s.post(f"{server.base_url}/updateinstance",
               json={"type": "span", "schema": "evidence", "instance_id": "1",
                     "state": [{"id": "evidence_claim_0_9", "name": "claim", "start": 0,
                                "end": 9, "title": "claim", "value": None}]})
    assert r.status_code == 200
    assert _spans(s, server, "1") == []
