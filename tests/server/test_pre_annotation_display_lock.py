"""
`pre_annotation`'s display and lock keys, end to end on a running server.

`allow_modification`, `show_confidence` and `highlight_low_confidence` were
parsed into the quality-control config and handed to the page template, which
read none of them: confidence never showed, nothing was highlighted, and a
pre-filled answer could be changed with `allow_modification: false`. The lock
is checked on the save path as well as on the page, so a save sent by hand
that changes a locked answer is refused.

`agreement_metrics.refresh_interval` was validated and read by nothing; the
dashboard's Agreement panel now reloads itself at that interval.
"""

import pytest
import requests
from bs4 import BeautifulSoup

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory,
)

SCHEMES = [
    {"annotation_type": "radio", "name": "sentiment", "description": "Sentiment?",
     "labels": ["positive", "negative", "neutral"]},
    {"annotation_type": "multiselect", "name": "topics", "description": "Topics?",
     "labels": ["price", "quality", "service"]},
    {"annotation_type": "text", "name": "note", "description": "Note"},
    {"annotation_type": "number", "name": "stars", "description": "Stars?",
     "min_value": 0, "max_value": 5},
    # No prediction for this one: it stays editable.
    {"annotation_type": "radio", "name": "useful", "description": "Useful?",
     "labels": ["yes", "no"]},
]

ITEMS = [
    {"id": "p1", "text": "Great value and fast shipping.",
     "predictions": {
         "sentiment": {"label": "positive", "confidence": 0.42},
         "topics": [{"label": "price", "confidence": 0.9},
                    {"label": "service", "confidence": 0.8}],
         "note": "mentions shipping",
         "stars": 4,
         "confidence": 0.95}},
    {"id": "p2", "text": "No predictions here."},
]


@pytest.fixture(scope="module")
def server():
    test_dir = create_test_directory("pre_annotation_display_lock")
    data_file = create_test_data_file(test_dir, ITEMS)
    port = find_free_port(preferred_port=9871)
    config_file = create_test_config(
        test_dir, SCHEMES, data_files=[data_file], port=port,
        item_properties={"id_key": "id", "text_key": "text"},
        user_config={"allow_all_users": True, "users": []},
        additional_config={"pre_annotation": {
            "enabled": True, "field": "predictions",
            "allow_modification": False, "show_confidence": True,
            "highlight_low_confidence": 0.7},
            "agreement_metrics": {"enabled": True, "refresh_interval": 15}})
    srv = FlaskTestServer(port=port, debug=False, config_file=config_file)
    if not srv.start():
        cleanup_test_directory(test_dir)
        pytest.fail("Failed to start server")
    yield srv
    srv.stop()
    cleanup_test_directory(test_dir)


def _session(server, username):
    session = requests.Session()
    session.post(f"{server.base_url}/register",
                 data={"email": username, "pass": "pw", "action": "signup"})
    session.post(f"{server.base_url}/auth",
                 data={"email": username, "pass": "pw", "action": "login"})
    return session


def _page(session, server):
    response = session.get(f"{server.base_url}/annotate")
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    assert soup.find("input", {"id": "instance_id"})["value"] == "p1"
    return soup


def _form(soup, name):
    form = soup.find("form", {"data-schema-name": name})
    assert form is not None, name
    return form


def _save(session, server, annotations, **extra):
    return session.post(f"{server.base_url}/updateinstance",
                        json={"instance_id": "p1", "annotations": annotations, **extra})


def _stored(session, server):
    response = session.get(f"{server.base_url}/get_annotations",
                           params={"instance_id": "p1"})
    assert response.ok, response.text
    return response.json().get("label_values") or {}


THE_PREFILL = {"sentiment:::positive": "positive",
               "topics:::price": "price", "topics:::service": "service",
               "note:::text_box": "mentions shipping", "stars:::number": "4"}


class TestConfidenceOnThePage:

    def test_each_prefilled_option_shows_its_confidence(self, server):
        soup = _page(_session(server, "conf_reader"), server)
        label = _form(soup, "sentiment").find("label", {"for": "sentiment_positive_radio"})
        badge = label.find("span", class_="pre-annotation-badge")
        assert badge is not None and badge.get_text(strip=True) == "Model 42%, low"
        topics = _form(soup, "topics")
        badges = {b.find_parent("label")["for"]: b.get_text(strip=True)
                  for b in topics.find_all("span", class_="pre-annotation-badge")}
        assert badges == {"topics_price_checkbox": "Model 90%",
                          "topics_service_checkbox": "Model 80%"}

    def test_a_question_without_options_says_its_confidence_in_words(self, server):
        soup = _page(_session(server, "conf_reader2"), server)
        # From the item-level `confidence` of the predictions.
        note = _form(soup, "note").find("p", class_="pre-annotation-note")
        assert "Model confidence: 95%." in note.get_text(" ", strip=True)

    def test_low_confidence_is_marked_with_a_class_and_words(self, server):
        soup = _page(_session(server, "low_reader"), server)
        sentiment = _form(soup, "sentiment")
        assert "pre-annotation-low-confidence" in sentiment["class"]
        assert "Low model confidence (below 70%)" in sentiment.find(
            "p", class_="pre-annotation-note").get_text(" ", strip=True)
        assert "pre-annotation-low-confidence" not in _form(soup, "topics")["class"]


class TestTheLock:

    def test_prefilled_inputs_are_disabled_with_a_reason(self, server):
        soup = _page(_session(server, "lock_reader"), server)
        for name in ("sentiment", "topics", "note", "stars"):
            form = _form(soup, name)
            fields = [f for f in form.find_all(["input", "textarea"])
                      if f.get("type") != "hidden"]
            assert fields and all(f.has_attr("disabled") for f in fields), name
            assert "does not allow changes" in form.find(
                "p", class_="pre-annotation-note").get_text(" ", strip=True)
        useful = _form(soup, "useful")
        assert not any(f.has_attr("disabled") for f in useful.find_all("input"))
        # The pre-fill itself is still on the page.
        assert soup.find("input", {"id": "sentiment_positive_radio"}).has_attr("checked")

    def test_a_save_that_changes_a_locked_answer_is_refused(self, server):
        session = _session(server, "lock_changer")
        _page(session, server)
        changed = dict(THE_PREFILL)
        del changed["sentiment:::positive"]
        changed["sentiment:::negative"] = "negative"
        response = _save(session, server, changed)
        assert response.status_code == 409, response.text
        assert "pre-filled by a model" in response.json()["message"]
        assert _stored(session, server) == {}

    def test_clearing_a_locked_multiselect_is_refused(self, server):
        session = _session(server, "lock_clearer")
        _page(session, server)
        cleared = {k: v for k, v in THE_PREFILL.items() if not k.startswith("topics")}
        response = _save(session, server, cleared, cleared_schemas=["topics"])
        assert response.status_code == 409, response.text

    def test_editing_locked_text_is_refused(self, server):
        session = _session(server, "lock_typist")
        _page(session, server)
        response = _save(session, server,
                         dict(THE_PREFILL, **{"note:::text_box": "my own words"}))
        assert response.status_code == 409, response.text

    def test_the_legacy_one_input_format_is_refused_too(self, server):
        session = _session(server, "lock_legacy")
        _page(session, server)
        response = session.post(f"{server.base_url}/updateinstance", json={
            "instance_id": "p1", "schema": "sentiment", "type": "label",
            "state": [{"name": "negative", "value": "negative"}]})
        assert response.status_code == 409, response.text

    def test_saving_the_prefill_unchanged_is_stored(self, server):
        session = _session(server, "lock_keeper")
        _page(session, server)
        # A number box reports 4 as "4.0" in some browsers; it is the same answer.
        response = _save(session, server, dict(THE_PREFILL, **{
            "stars:::number": "4.0", "useful:::yes": "yes"}))
        assert response.status_code == 200, response.text
        stored = _stored(session, server)
        assert stored.get("sentiment") == {"positive": "positive"}
        assert stored.get("useful") == {"yes": "yes"}
        # Back on the item, the answer is still locked and still marked.
        soup = _page(session, server)
        assert soup.find("input", {"id": "sentiment_positive_radio"}).has_attr("disabled")
        assert _form(soup, "sentiment").find("span", class_="pre-annotation-badge") is not None

    def test_an_unlocked_question_can_still_change(self, server):
        session = _session(server, "lock_free")
        _page(session, server)
        assert _save(session, server, dict(THE_PREFILL, **{"useful:::no": "no"})).status_code == 200
        assert _save(session, server, dict(THE_PREFILL, **{"useful:::yes": "yes"})).status_code == 200
        assert _stored(session, server).get("useful") == {"yes": "yes"}


class TestAgreementRefresh:

    def test_the_dashboard_reloads_agreement_at_the_configured_interval(self, server):
        response = requests.get(f"{server.base_url}/admin",
                                headers={"X-API-Key": server.admin_api_key})
        assert response.status_code == 200
        assert "const AGREEMENT_REFRESH_SECONDS = 15;" in response.text
        note = BeautifulSoup(response.text, "html.parser").find(id="agreementRefreshNote")
        assert note is not None and note.get_text(strip=True) == "Updates every 15\u00a0s"


class TestOnlyAnswersThePageShowsAreLocked:
    """The page pre-fills only when the annotator has stored nothing on the
    item. Saving another question first meant the model's answer was never
    shown there, yet the question was locked to it (potato-skill F2 review)."""

    def test_saving_another_question_first_leaves_the_rest_unlocked(self, server):
        session = _session(server, "other_first")
        _page(session, server)
        assert _save(session, server, {"useful:::yes": "yes"}).status_code == 200
        soup = _page(session, server)
        topics = _form(soup, "topics")
        assert not topics.find("input", {"value": "quality"}).has_attr("disabled")
        assert topics.get("data-pre-annotation-locked") is None
        response = _save(session, server, {"useful:::yes": "yes", "topics:::quality": "quality"})
        assert response.status_code == 200, response.text

    def test_a_saved_prefill_stays_locked_on_every_question(self, server):
        session = _session(server, "kept_prefill")
        _page(session, server)
        assert _save(session, server, dict(THE_PREFILL, **{"useful:::yes": "yes"})).status_code == 200
        soup = _page(session, server)
        for name in ("sentiment", "topics", "note", "stars"):
            assert _form(soup, name).get("data-pre-annotation-locked") == "true", name
        assert _save(session, server, dict(THE_PREFILL, **{
            "topics:::quality": "quality", "useful:::yes": "yes"})).status_code == 409
