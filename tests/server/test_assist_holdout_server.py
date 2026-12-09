"""
The no-assistance comparison group on a running server.

With `ai_support.holdout.fraction: 1.0` every (annotator, item) pair is held
out, so every assistance route must refuse with the same 403 the labeling
engine's blind items get, the pre-annotation must not reach the page or the
instance-data JSON, and /admin/api/ai_influence must answer.
"""

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory,
)

ADMIN_KEY = "holdout-admin-key"
SCHEME = {"annotation_type": "radio", "name": "sentiment", "description": "Sentiment?",
          "labels": ["positive", "negative"]}


def _server(name, fraction, extra=None):
    test_dir = create_test_directory(name)
    data_file = create_test_data_file(test_dir, [
        {"id": f"item_{n}", "text": f"Text {n}", "predictions": {"sentiment": "positive"}}
        for n in range(1, 4)])
    port = find_free_port(preferred_port=9895)
    config_file = create_test_config(
        test_dir, [SCHEME], data_files=[data_file], port=port,
        additional_config={
            "admin_api_key": ADMIN_KEY,
            "pre_annotation": {"enabled": True, "field": "predictions",
                               "allow_modification": True},
            "ai_support": {"enabled": False,
                           "holdout": {"fraction": fraction, "salt": "test"}},
            **(extra or {}),
        })
    server = FlaskTestServer(port=port, debug=False, config_file=config_file)
    if not server.start():
        pytest.fail("Failed to start server")
    return server, test_dir


def _login(server, name):
    s = requests.Session()
    s.post(f"{server.base_url}/register", data={"email": name, "pass": "pw"})
    s.post(f"{server.base_url}/auth", data={"email": name, "pass": "pw"})
    return s


# One server at a time: FlaskTestServer runs in-process and servers share the
# global config, so two live at once would both see whichever started last.
@pytest.fixture
def held_out_server():
    server, test_dir = _server("assist_holdout_all", 1.0)
    yield server
    server.stop()
    cleanup_test_directory(test_dir)


def test_every_assistance_route_refuses_a_held_out_pair(held_out_server):
    from potato.routes import ENGINE_BLIND_ROUTES
    s = _login(held_out_server, "held")
    page = s.get(f"{held_out_server.base_url}/annotate").text
    assert 'id="instance_id"' in page
    for method, path in ENGINE_BLIND_ROUTES:
        url = f"{held_out_server.base_url}{path}"
        if method == "GET":
            r = s.get(url, params={"annotationId": 0, "annotation_id": 0,
                                   "instance_id": "item_1", "schema": "sentiment"})
        else:
            r = s.post(url, json={"message": "what is the label?", "instance_id": "item_1"})
        if path == "/api/chat/send" and r.status_code == 404:
            # Chat is off in this study, which is also no assistance; the
            # engine's test covers the order of the checks with chat on.
            assert "not enabled" in r.text
            continue
        assert r.status_code == 403, (path, r.status_code, r.text[:200])
        assert "no-assistance comparison group" in r.text, (path, r.text[:200])


def _what_the_page_shows(server, name):
    from bs4 import BeautifulSoup
    s = _login(server, name)
    soup = BeautifulSoup(s.get(f"{server.base_url}/annotate").text, "html.parser")
    boxes = [i.get("value") for i in soup.find_all("input", {"name": "sentiment"})
             if i.has_attr("checked")]
    data = s.get(f"{server.base_url}/api/current_instance").json().get("data") or {}
    return boxes, "predictions" in data


def test_an_assisted_pair_gets_the_prediction():
    server, test_dir = _server("assist_holdout_none", 0.0)
    try:
        assert _what_the_page_shows(server, "assisted") == (["positive"], True)
    finally:
        server.stop()
        cleanup_test_directory(test_dir)


def test_a_held_out_pair_gets_neither_page_nor_json_prediction(held_out_server):
    assert _what_the_page_shows(held_out_server, "held2") == ([], False)


def test_the_influence_report_answers(held_out_server):
    r = requests.get(f"{held_out_server.base_url}/admin/api/ai_influence",
                     headers={"X-API-Key": ADMIN_KEY})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["holdout_fraction"] == 1.0
    assert "sentiment" in body["schemas"]


def _page_flag(page):
    import re
    found = re.search(r"assist_withheld: (true|false)", page)
    return found.group(1) if found else None


def test_the_browser_tools_and_keyword_hints_are_withheld_too(held_out_server):
    """The surfaces B4 left out: admin keyword highlights, SAM 2 tracking,
    and the in-browser segmentation tools (switched off by a page flag)."""
    s = _login(held_out_server, "held3")
    page = s.get(f"{held_out_server.base_url}/annotate").text
    assert _page_flag(page) == "true"
    current = s.get(f"{held_out_server.base_url}/api/current_instance").json()["instance_id"]

    keywords = s.get(f"{held_out_server.base_url}/api/keyword_highlights/{current}")
    assert keywords.status_code == 200
    assert keywords.json()["keywords"] == [] and keywords.json()["withheld"] is True

    tracked = s.post(f"{held_out_server.base_url}/api/track/propagate",
                     json={"points": [[10, 10, 1]], "video": "clip.mp4", "start_frame": 0})
    assert tracked.status_code == 403
    assert "no-assistance comparison group" in tracked.json()["error"]


def test_an_assisted_pair_keeps_the_browser_tools():
    server, test_dir = _server("assist_holdout_tools", 0.0)
    try:
        s = _login(server, "assisted2")
        assert _page_flag(s.get(f"{server.base_url}/annotate").text) == "false"
        current = s.get(f"{server.base_url}/api/current_instance").json()["instance_id"]
        body = s.get(f"{server.base_url}/api/keyword_highlights/{current}").json()
        assert "withheld" not in body
    finally:
        server.stop()
        cleanup_test_directory(test_dir)


def test_a_saved_answer_decides_what_the_suggestion_led_to():
    """Accept or reject is decided at save, from the saved answer: changing
    one's mind after taking a suggestion records the later answer."""
    server, test_dir = _server("assist_decisions", 0.0)
    try:
        s = _login(server, "decider")
        base = server.base_url
        s.get(f"{base}/annotate")
        item = s.get(f"{base}/api/current_instance").json()["instance_id"]
        for event in ({"event_type": "request"},
                      {"event_type": "response", "suggestions": ["positive"]}):
            assert s.post(f"{base}/api/track_ai_usage",
                          json={"instance_id": item, "schema_name": "sentiment", **event}).ok

        def save(label):
            r = s.post(f"{base}/updateinstance", json={
                "instance_id": item, "annotations": {f"sentiment:::{label}": label},
                "cleared_schemas": [], "span_annotations": []})
            assert r.status_code == 200, r.text
            return s.get(f"{base}/api/behavioral_data/{item}").json()["ai_usage"][-1]

        took = save("positive")
        assert (took["decision"], took["suggestion_accepted"]) == ("accepted", "positive")
        assert took["time_to_decision_ms"] is not None
        changed = save("negative")
        assert (changed["decision"], changed["suggestion_accepted"]) == ("rejected", None)
    finally:
        server.stop()
        cleanup_test_directory(test_dir)


def test_a_check_looks_like_any_held_out_item(held_out_server, monkeypatch):
    """Attention checks and gold items get no assistance, in exactly the state
    a held-out pair is in: same refusal, same page flag, no prediction, and
    nothing that says which items are checks."""
    from potato.labeling_engine.integration import hooks
    from potato.routes import ENGINE_BLIND_ROUTES
    monkeypatch.setattr(hooks, "is_quality_control_item", lambda item_id: str(item_id) == "item_1")
    s = _login(held_out_server, "checked")
    page = s.get(f"{held_out_server.base_url}/annotate").text
    assert _page_flag(page) == "true" and "judgement" not in page.lower()
    for method, path in ENGINE_BLIND_ROUTES:
        url = f"{held_out_server.base_url}{path}"
        answers = []
        for item in ("item_1", "item_2"):  # a check, and an ordinary held-out item
            if method == "GET":
                r = s.get(url, params={"annotationId": 0, "annotation_id": 0,
                                       "instance_id": item, "schema": "sentiment"})
            else:
                r = s.post(url, json={"message": "what is the label?", "instance_id": item})
            answers.append((r.status_code, r.text))
        assert answers[0] == answers[1], (path, answers)
        assert "judgement" not in answers[0][1].lower()


def test_a_study_with_checks_and_no_holdout_gets_a_floor():
    from potato.assist_holdout import QC_FLOOR, holdout_settings
    checks = {"attention_checks": {"enabled": True}}
    assert holdout_settings(checks)[0] == QC_FLOOR
    assert holdout_settings({"gold_standards": {"enabled": True}})[0] == QC_FLOOR
    assert holdout_settings({})[0] == 0.0
    # A study that sets its own share keeps it.
    assert holdout_settings({**checks, "ai_support": {"holdout": {"fraction": 0.3}}})[0] == 0.3


@pytest.fixture
def assisted_server():
    server, test_dir = _server("assist_holdout_qc", 0.0)
    yield server
    server.stop()
    cleanup_test_directory(test_dir)


def test_on_an_assisted_study_a_check_still_gets_no_assistance(assisted_server, monkeypatch):
    from potato.labeling_engine.integration import hooks
    monkeypatch.setattr(hooks, "is_quality_control_item", lambda item_id: str(item_id) == "item_1")
    s = _login(assisted_server, "assisted_checked")
    r = s.get(f"{assisted_server.base_url}/api/get_ai_suggestion",
              params={"annotationId": 0, "instance_id": "item_1", "schema": "sentiment"})
    assert r.status_code == 403 and "no-assistance comparison group" in r.text
    data = s.get(f"{assisted_server.base_url}/api/current_instance").json()
    if data.get("instance_id") == "item_1":
        assert "predictions" not in (data.get("data") or {})
    from potato.assist_holdout import assist_withheld, strip_holdout_fields
    from potato.server_utils.config_module import config
    assert assist_withheld(config, "assisted_checked", "item_1") is True
    assert assist_withheld(config, "assisted_checked", "item_2") is False
    record = {"id": "item_1", "predictions": {"sentiment": "positive"}}
    assert "predictions" not in strip_holdout_fields(config, record, "u", "item_1")
    assert "predictions" in strip_holdout_fields(config, {**record, "id": "item_2"}, "u", "item_2")


def test_the_floor_is_announced_only_when_it_applies(caplog):
    import logging
    from potato.assist_holdout import announce_qc_floor
    with caplog.at_level(logging.INFO, logger="potato.assist_holdout"):
        assert announce_qc_floor({"attention_checks": {"enabled": True}}) is True
        assert announce_qc_floor({"attention_checks": {"enabled": True},
                                  "ai_support": {"holdout": {"fraction": 0}}}) is False
        assert announce_qc_floor({}) is False
    assert [r.getMessage() for r in caplog.records if "set fraction: 0" in r.getMessage()] and \
        len([r for r in caplog.records if r.name == "potato.assist_holdout"]) == 1


def test_an_arm_without_pre_annotation_or_keywords_gets_neither():
    """assist_experiment arms are applied where the page is built, not only on
    the AI routes: no prediction checked on the page or in the item JSON, no
    keyword highlights, and the shown pre-annotation leaves no record."""
    server, test_dir = _server("assist_arms_page", 0.0, {
        "ai_support": {"enabled": False},
        "assist_experiment": {"salt": "t", "arms": [
            {"name": "sets", "surfaces": ["option_sets"]},
            {"name": "look", "surfaces": ["second_look"]}]}})
    try:
        assert _what_the_page_shows(server, "armed") == ([], False)
        s = _login(server, "armed2")
        current = s.get(f"{server.base_url}/api/current_instance").json()["instance_id"]
        body = s.get(f"{server.base_url}/api/keyword_highlights/{current}").json()
        assert body["keywords"] == [] and body["withheld"] is True
    finally:
        server.stop()
        cleanup_test_directory(test_dir)


def test_a_shown_pre_annotation_is_recorded_as_assistance():
    server, test_dir = _server("assist_preann_record", 0.0)
    try:
        s = _login(server, "seen")
        s.get(f"{server.base_url}/annotate")
        current = s.get(f"{server.base_url}/api/current_instance").json()["instance_id"]
        from potato.ai.exposure import exposures
        from potato.user_state_management import get_user_state_manager
        state = get_user_state_manager().get_user_state("seen")
        [record] = exposures(state, current, "pre_annotation")
        assert record["timing"] == "before_answer"
    finally:
        server.stop()
        cleanup_test_directory(test_dir)
