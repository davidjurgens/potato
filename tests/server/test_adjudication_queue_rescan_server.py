"""A fix-up round reaches adjudication without a restart.

Two coders' answers come in from a spreadsheet (``human_annotations_file``);
a third coder answers in the browser and changes an answer. The adjudication queue was built once per
process, so the new disagreement waited for a restart. ``?refresh=1`` (the
queue's Refresh button) rescans now, and a stale queue rescans on read.
"""

import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
    issue_account,
)

STANCE = [{"annotation_type": "radio", "name": "stance", "description": "Stance",
           "labels": ["favor", "against", "none"]}]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("adjudication_queue_rescan_server")
    try:
        create_test_data_file(test_dir, [{"id": i, "text": f"Post {i}"}
                                         for i in ("q1", "q2")])
        with open(os.path.join(test_dir, "human.csv"), "w") as f:
            f.write("id,coder_1,coder_2\nq1,favor,favor\nq2,favor,against\n")
        config_file = create_test_config(
            test_dir, STANCE, data_files=["test_data.jsonl"],
            annotation_task_name="Fix-up round",
            additional_config={
                "human_annotations_file": "human.csv",
                "admin_api_key": "rescan-key",
                # With passwords off an imported coder signs in by name; the
                # account gap is only there when they are required.
                "require_password": True,
                "adjudication": {"enabled": True, "adjudicator_users": ["curator"],
                                 "min_annotations": 2,
                                 "agreement_threshold": 0.75},
            })
        srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
        if not srv.start():
            pytest.fail("server did not start")
        yield srv
        srv.stop()
    finally:
        cleanup_test_directory(test_dir)


def _session(base, user):
    issue_account(user, "pw")
    s = requests.Session()
    s.post(f"{base}/register", data={"email": user, "pass": "pw"})
    s.post(f"{base}/auth", data={"email": user, "pass": "pw"})
    return s


def _queued(session, base, **params):
    resp = session.get(f"{base}/adjudicate/api/queue", params=params)
    assert resp.status_code == 200, resp.text
    return {item["instance_id"] for item in resp.json()["items"]}


def test_a_changed_answer_reaches_the_queue_on_refresh(server):
    base = server.base_url
    curator = _session(base, "curator")
    assert _queued(curator, base, refresh="1") == {"q2"}

    # A third coder agrees on q1, so it stays out of the queue...
    coder = _session(base, "coder_3")
    coder.get(f"{base}/annotate")
    resp = coder.post(f"{base}/updateinstance", json={
        "instance_id": "q1", "annotations": {"stance:::favor": "favor"}})
    assert resp.status_code == 200, resp.text
    assert _queued(curator, base, refresh="1") == {"q2"}

    # ...then goes back and changes the answer.
    resp = coder.post(f"{base}/updateinstance", json={
        "instance_id": "q1", "annotations": {"stance:::against": "against"}})
    assert resp.status_code == 200, resp.text
    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state("coder_3")
    assert {label.get_name() for label in
            state.instance_id_to_label_to_value.get("q1", {})} == {"against"}

    # Read again at once: the queue is fresh, so it is not rescanned yet.
    assert _queued(curator, base) == {"q2"}
    assert _queued(curator, base, refresh="1") == {"q1", "q2"}

    # Settling the dispute takes it back out on the next rescan.
    resp = coder.post(f"{base}/updateinstance", json={
        "instance_id": "q1", "annotations": {"stance:::favor": "favor"}})
    assert resp.status_code == 200, resp.text
    assert _queued(curator, base, refresh="1") == {"q2"}


def test_a_stale_queue_rescans_on_read(server):
    from potato.adjudication import AdjudicationManager, get_adjudication_manager
    from potato.item_state_management import Label
    from potato.phase import UserPhase
    from potato.user_state_management import get_user_state_manager

    base = server.base_url
    curator = _session(base, "curator")
    assert _queued(curator, base, refresh="1") == {"q2"}

    state = get_user_state_manager().get_user_state("coder_1")
    phase = state.get_current_phase_and_page()
    state.advance_to_phase(UserPhase.ANNOTATION, None)
    state.clear_schema_labels("q2", "stance")
    state.add_label_annotation("q2", Label("stance", "against"), "against")
    state.advance_to_phase(*phase)

    mgr = get_adjudication_manager()
    mgr._built_at -= AdjudicationManager.RESCAN_SECONDS + 1
    assert _queued(curator, base) == set()


def test_an_item_an_adjudicator_opened_stays_after_agreement(server):
    # Opening an item through the page marks it, so the rescan that follows
    # its annotators coming to agree does not take it from the adjudicator.
    from potato.item_state_management import Label
    from potato.phase import UserPhase
    from potato.user_state_management import get_user_state_manager

    base = server.base_url
    curator = _session(base, "curator")
    state = get_user_state_manager().get_user_state("coder_1")

    def answer(label):
        phase = state.get_current_phase_and_page()
        state.advance_to_phase(UserPhase.ANNOTATION, None)
        state.clear_schema_labels("q2", "stance")
        state.add_label_annotation("q2", Label("stance", label), label)
        state.advance_to_phase(*phase)

    answer("favor")                       # coder_2 said against: a split
    assert "q2" in _queued(curator, base, refresh="1")
    assert curator.get(f"{base}/adjudicate/api/item/q2").status_code == 200
    answer("against")                     # now they agree
    assert "q2" in _queued(curator, base, refresh="1")
    assert curator.get(f"{base}/adjudicate/api/item/q2").status_code == 200


def test_an_imported_coder_can_be_issued_an_account(server):
    # A coder loaded from human_annotations_file owns saved work and has no
    # account. /register refuses the name (a stranger must not adopt that
    # work), and the admin routes only created accounts for role names, so
    # nothing could ever let the coder sign in.
    base = server.base_url
    resp = requests.post(f"{base}/register", data={"email": "coder_1", "pass": "x"})
    assert "restore your account" in resp.text

    resp = requests.post(f"{base}/admin/create_reset_token",
                         json={"username": "coder_1"},
                         headers={"X-API-Key": "rescan-key"})
    assert resp.status_code == 200, resp.text
    token = resp.json()["token"]
    resp = requests.post(f"{base}/reset/{token}",
                         data={"password": "fresh", "confirm_password": "fresh"})
    assert resp.status_code == 200

    session = requests.Session()
    # A wrong password redirects too; what tells them apart is whether the
    # session is signed in afterwards.
    wrong = requests.Session()
    wrong.post(f"{base}/auth", data={"email": "coder_1", "pass": "nope"})
    session.post(f"{base}/auth", data={"email": "coder_1", "pass": "fresh"})
    assert 'id="login-email"' in wrong.get(f"{base}/").text
    assert 'id="login-email"' not in session.get(f"{base}/").text
    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state("coder_1")
    assert "q1" in state.instance_id_to_label_to_value   # the imported work


def test_a_name_with_no_work_still_gets_no_account(server):
    resp = requests.post(f"{server.base_url}/admin/create_reset_token",
                         json={"username": "nobody_here"},
                         headers={"X-API-Key": "rescan-key"})
    assert resp.status_code == 404
