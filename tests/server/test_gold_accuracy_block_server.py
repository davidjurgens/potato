"""gold_standards.accuracy.on_below_threshold: block, through the live routes.

The unit tests cover the manager. This drives /updateinstance, where the block
has to be acted on: the save answers `status: blocked`, and the annotator gets
no more items and the failure completion state.
"""

import json
import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)


@pytest.fixture(scope="module")
def gold_server(request):
    d = create_test_directory("gold_accuracy_block_server")
    create_test_data_file(d, [{"id": f"w{i}", "text": f"word{i}"} for i in range(8)])
    with open(os.path.join(d, "gold.json"), "w") as f:
        json.dump([{"id": f"gold_{k}", "text": "A real word",
                    "gold_label": {"decision": "word"}} for k in range(1, 5)], f)
    config_file = create_test_config(
        d,
        annotation_schemes=[{"name": "decision", "annotation_type": "radio",
                             "labels": ["word", "nonword"], "description": "Word?"}],
        data_files=["test_data.jsonl"],
        assignment_strategy="fixed_order",
        additional_config={
            "gold_standards": {
                "enabled": True, "items_file": "gold.json", "mode": "mixed",
                "frequency": 1,
                "accuracy": {"min_threshold": 0.9, "evaluation_count": 2,
                             "on_below_threshold": "block",
                             "block_message": "Gold accuracy too low."},
            }},
    )
    server = FlaskTestServer(config=config_file)
    if not server.start():
        pytest.fail("Failed to start Flask test server")
    request.addfinalizer(lambda: (server.stop(), cleanup_test_directory(d)))
    return server


def _login(base, user):
    s = requests.Session()
    s.post(f"{base}/register", data={"action": "signup", "email": user, "pass": "p"}, timeout=5)
    s.post(f"{base}/auth", data={"action": "login", "email": user, "pass": "p"}, timeout=5)
    return s


def _walk(server, user, gold_answer, steps=12):
    """Answer every item; gold items get `gold_answer`. Returns the save
    responses for gold items, in order."""
    from potato.quality_control import get_quality_control_manager
    from potato.user_state_management import get_user_state_manager
    base = server.base_url
    s = _login(base, user)
    qc = get_quality_control_manager()
    state = get_user_state_manager().get_user_state(user)
    gold_saves = []
    for _ in range(steps):
        s.get(f"{base}/annotate", timeout=5)
        cur = state.get_current_instance()
        if cur is None:
            break
        iid = cur.get_id()
        is_gold = qc.is_gold_standard(iid)
        label = gold_answer if is_gold else "word"
        body = s.post(f"{base}/updateinstance", json={
            "instance_id": iid,
            "annotations": {f"decision:::{label}": label}}, timeout=5).json()
        if is_gold:
            gold_saves.append(body)
        if body.get("status") == "blocked":
            break
        s.post(f"{base}/annotate", json={"action": "next_instance", "instance_id": iid},
               timeout=5)
    return gold_saves


def test_wrong_gold_answers_block_through_the_route(gold_server):
    from potato.quality_control import get_quality_control_manager
    saves = _walk(gold_server, "careless", gold_answer="nonword")
    assert len(saves) >= 2, "precondition: the run reached two gold items"
    assert saves[0].get("status") != "blocked", "blocked before evaluation_count"
    assert saves[-1]["status"] == "blocked"
    assert saves[-1]["message"] == "Gold accuracy too low."
    # Silent study: the block does not reveal the expected answer.
    assert "gold_label" not in saves[-1]["qc_result"]
    assert get_quality_control_manager().is_user_blocked("careless") is True


def test_a_blocked_annotator_cannot_clear_spans(gold_server):
    """/api/spans/<id>/clear answered 200 after the block; every other save
    route answered 403."""
    _walk(gold_server, "careless3", gold_answer="nonword")
    s = _login(gold_server.base_url, "careless3")
    r = s.post(f"{gold_server.base_url}/api/spans/w1/clear", timeout=5)
    assert r.status_code == 403
    assert r.json()["message"] == "Gold accuracy too low."


def test_after_the_block_the_page_says_why(gold_server):
    """A reload after the block ends the task. The page used to say the
    annotator had failed attention checks, which this study does not have."""
    _walk(gold_server, "careless2", gold_answer="nonword")
    s = _login(gold_server.base_url, "careless2")
    page = s.get(f"{gold_server.base_url}/annotate", timeout=5)
    assert "Gold accuracy too low." in page.text
    assert "attention check" not in page.text.lower()
    assert "Your part of this study has ended" in page.text


def test_right_gold_answers_are_not_blocked(gold_server):
    from potato.quality_control import get_quality_control_manager
    saves = _walk(gold_server, "careful", gold_answer="word")
    assert len(saves) >= 2, "precondition: the run reached two gold items"
    assert all(s.get("status") != "blocked" for s in saves)
    assert get_quality_control_manager().is_user_blocked("careful") is False


def test_an_admin_can_unblock_and_the_annotator_works_again(gold_server):
    """The block reclaimed the annotator's items and ended their task; the
    unblock route reopens it and gives them items again."""
    from potato.quality_control import get_quality_control_manager
    from potato.user_state_management import get_user_state_manager
    base = gold_server.base_url
    _walk(gold_server, "wronglabel", gold_answer="nonword")
    s = _login(base, "wronglabel")
    s.get(f"{base}/annotate", timeout=5)          # the reload that ends the task
    state = get_user_state_manager().get_user_state("wronglabel")
    assert str(state.get_phase().value).lower() == "done"

    refused = requests.post(f"{base}/admin/api/user/wronglabel/unblock", timeout=5)
    assert refused.status_code == 403             # no admin key

    r = requests.post(f"{base}/admin/api/user/wronglabel/unblock", timeout=5,
                      headers={"X-API-Key": gold_server.admin_api_key})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["lifted"] == ["gold_standards"] and body["reopened"] is True
    assert get_quality_control_manager().is_user_blocked("wronglabel") is False

    page = s.get(f"{base}/annotate", timeout=5)
    assert page.status_code == 200 and "Your part of this study has ended" not in page.text
    cur = get_user_state_manager().get_user_state("wronglabel").get_current_instance()
    assert cur is not None
    saved = s.post(f"{base}/updateinstance", json={
        "instance_id": cur.get_id(),
        "annotations": {"decision:::word": "word"}}, timeout=5)
    assert saved.status_code == 200 and saved.json().get("status") != "blocked"

    again = requests.post(f"{base}/admin/api/user/wronglabel/unblock", timeout=5,
                          headers={"X-API-Key": gold_server.admin_api_key})
    assert again.json()["lifted"] == []
