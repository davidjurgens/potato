"""
"Nothing to mark here" on a running server (schemas/nothing_option.py).

A required span question with no entity in the sentence is answered by
ticking the box; the page posts `nothing_schemas` with each save, the server
keeps it outside the labels, and Next goes through. The box comes back ticked
when the annotator returns to the item, and unticking it clears the answer.
"""

import re

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

ITEMS = [{"id": "a", "text": "The sky is blue."}, {"id": "b", "text": "It rained."},
         {"id": "c", "text": "Alice left."}]
SCHEMES = [
    {"annotation_type": "span", "name": "ents", "description": "Mark people",
     "labels": ["PER"], "required": True},
    {"annotation_type": "radio", "name": "stance", "description": "Factual?",
     "labels": ["fact", "opinion"], "required": True},
]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("nothing_option_server")
    data_file = create_test_data_file(test_dir, ITEMS)
    config_file = create_test_config(test_dir, SCHEMES, data_files=[data_file])
    srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
    if not srv.start():
        pytest.fail("server did not start")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server, user):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": user, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": user, "pass": "pw"})
    s.get(f"{server.base_url}/annotate")
    return s


def _current(server, s):
    data = s.get(f"{server.base_url}/api/current_instance").json()
    return (data.get("data") or {}).get("id") or data.get("instance_id")


def _save(server, s, iid, nothing, radio=True):
    body = {"instance_id": iid, "annotations": {}, "span_annotations": [],
            "nothing_schemas": nothing}
    if radio:
        body["annotations"]["stance:::fact"] = "fact"
    r = s.post(f"{server.base_url}/updateinstance", json=body)
    assert r.status_code == 200, r.text
    return r


def _next(server, s):
    return s.post(f"{server.base_url}/annotate", json={"action": "next_instance"})


def _box_ticked(html, schema="ents"):
    tag = re.search(r'<input[^>]*class="nothing-here-checkbox"[^>]*data-schema="%s"[^>]*>'
                    % schema, html)
    assert tag, "no nothing-here box on the page"
    return "checked" in tag.group(0)


def test_the_page_offers_it_on_the_required_span_only(server):
    s = _session(server, "offer_user")
    html = s.get(f"{server.base_url}/annotate").text
    assert html.count('class="nothing-here-checkbox"') == 1
    assert not _box_ticked(html)


def test_nothing_here_answers_and_comes_back_ticked(server):
    from potato.user_state_management import get_user_state_manager
    user = "nothing_user"
    s = _session(server, user)
    first = _current(server, s)

    # Nothing ticked, no span: refused.
    _save(server, s, first, [])
    refused = _next(server, s)
    assert refused.status_code == 400
    assert refused.json()["unsatisfied_schemas"] == ["ents"]

    # Ticked: answered. A save with no labels at all is still accepted.
    _save(server, s, first, ["ents"], radio=False)
    _save(server, s, first, ["ents"])
    assert _next(server, s).status_code == 200
    assert _current(server, s) != first

    state = get_user_state_manager().get_user_state(user)
    assert state.get_nothing_schemas(first) == {"ents"}
    # Kept outside the labels.
    assert all(l.get_schema() != "ents" or l.get_name() != "_nothing"
               for l in state.instance_id_to_label_to_value.get(first, {}))

    # Back to the item: the box is ticked by the server.
    s.post(f"{server.base_url}/annotate", json={"action": "prev_instance"})
    assert _current(server, s) == first
    assert _box_ticked(s.get(f"{server.base_url}/annotate").text)

    # Unticked: the answer is gone, and Next is refused again.
    _save(server, s, first, [])
    assert state.get_nothing_schemas(first) == set()
    assert _next(server, s).status_code == 400


def test_a_scheme_without_the_option_cannot_be_answered_this_way(server):
    from potato.user_state_management import get_user_state_manager
    user = "crafted_user"
    s = _session(server, user)
    iid = _current(server, s)
    _save(server, s, iid, ["stance", "ents", "made_up"], radio=False)
    state = get_user_state_manager().get_user_state(user)
    assert state.get_nothing_schemas(iid) == {"ents"}
    refused = _next(server, s)
    assert refused.status_code == 400
    assert refused.json()["unsatisfied_schemas"] == ["stance"]
