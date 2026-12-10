"""
What an annotator's own requests can read of the decision model, through a
real server with a stub model:

- GET /api/behavioral_data/<id> returned the second look's exposure record,
  with the model's whole distribution, even when no note was shown.
- An after-answer surface left out of the pair's arm answered 403, so with
  adaptive per-class help the status named the model's predicted class.
  It now answers like the surface finding nothing.
"""

import pytest
import requests

from potato.ai.decision_endpoint import DecisionAnswer
from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

RADIO = {"annotation_type": "radio", "name": "sentiment", "description": "Sentiment?",
         "labels": ["positive", "negative"]}


class _Endpoint:
    max_options = 52

    def decide(self, text, questions):
        out = []
        for q in questions:
            negative = "terrible" in text.lower()
            p = {o: (0.97 if (o == "negative") == negative else 0.03) for o in q.options}
            top = max(p, key=p.get)
            out.append(DecisionAnswer(q.id, top, p[top], p))
        return out


class _Assist:
    model_version = "stub"
    calibration_hash = "stubcal"

    def __init__(self, config):
        self.config, self._endpoint = config, _Endpoint()

    def endpoint(self):
        return self._endpoint

    def scheme(self, name):
        return next((s for s in self.config.get("annotation_schemes") or []
                     if s.get("name") == name), None)

    def questions(self, name):
        from potato.ai.decision_endpoint import questions_for_scheme
        s = self.scheme(name)
        return questions_for_scheme(s, "") if s else []

    def ready(self, name):
        return bool(self.questions(name))

    def _text(self, iid):
        from potato.item_state_management import get_item_state_manager
        return str(get_item_state_manager().get_item(str(iid)).get_text() or "")

    def predict(self, iid, scheme, text=None):
        answers = self._endpoint.decide(text if text is not None else self._text(iid),
                                        self.questions(scheme))
        return {a.id: a for a in answers}

    cached = predict

    def wait(self, iid, scheme, timeout=5.0):
        return self.predict(iid, scheme)

    def status(self, name):
        return {"ready": self.ready(name), "n": 1000, "reason": ""}

    def predict_many(self, ids, scheme):
        return {str(i): self.predict(i, scheme) for i in ids}

    def scheme_names(self):
        return [s["name"] for s in self.config.get("annotation_schemes") or []]

    def prefetch(self, iid, schemes=None):
        return None


@pytest.fixture
def stub_model(monkeypatch):
    import potato.ai.decision_assist as da
    made = {}

    def fake(config=None):
        if config is None:
            from potato.server_utils.config_module import config as task_config
            config = task_config
        if not (config.get("decision_assist") or {}).get("enabled"):
            return None
        return made.setdefault(id(config), _Assist(config))

    monkeypatch.setattr(da, "get_decision_assist", fake)


def _server(name, extra):
    d = create_test_directory(name)
    data = create_test_data_file(d, [{"id": "r1", "text": "The food was terrible."},
                                     {"id": "r2", "text": "Lovely place."}])
    cfg = create_test_config(d, [RADIO], data_files=[data], additional_config=extra,
                             assignment_strategy="fixed_order")
    srv = FlaskTestServer(port=find_free_port(preferred_port=9910), debug=False, config_file=cfg)
    assert srv.start(), "server did not start"
    return srv, d


def _login(srv, user):
    s = requests.Session()
    s.post(f"{srv.base_url}/register", data={"action": "signup", "email": user, "pass": "pw"})
    s.post(f"{srv.base_url}/auth", data={"action": "login", "email": user, "pass": "pw"})
    s.get(f"{srv.base_url}/annotate")
    return s


def _save(s, srv, label):
    r = s.post(f"{srv.base_url}/updateinstance", json={
        "instance_id": "r1", "annotations": {f"sentiment:::{label}": label},
        "span_annotations": []})
    assert r.status_code == 200, r.text


def test_behavioural_data_carries_no_model_view(stub_model):
    srv, d = _server("ai_hardening_bd", {"decision_assist": {
        "enabled": True, "source": {"endpoint_type": "laya", "model": "stub"},
        "second_look": {"enabled": True, "reveal": "none", "placebo_rate": 0.0,
                        "max_rate": 1.0}}})
    try:
        s = _login(srv, "annot")
        _save(s, srv, "negative")
        r = s.post(f"{srv.base_url}/api/second_look", json={"instance_id": "r1"})
        assert r.status_code == 200 and r.json() == {"prompt": False}
        from potato.ai.exposure import exposures
        from potato.user_state_management import get_user_state_manager
        assert exposures(get_user_state_manager().get_user_state("annot"), "r1", "second_look")
        bd = s.get(f"{srv.base_url}/api/behavioral_data/r1")
        assert bd.status_code == 200
        assert "model_distribution" not in bd.text
        # The stub model's 0.97 as a whole number, in a value or inside a JSON
        # string. A plain search for "0.97" also matched a timestamp such as
        # 1796943120.973957 and failed at random.
        import re
        assert not re.search(r'(?<![\d.])0\.97(?!\d)', bd.text)
    finally:
        srv.stop()
        cleanup_test_directory(d)


def test_an_after_answer_surface_off_in_the_arm_answers_like_nothing_found(stub_model):
    srv, d = _server("ai_hardening_arm", {
        "decision_assist": {"enabled": True,
                            "source": {"endpoint_type": "laya", "model": "stub"},
                            "second_look": {"enabled": True, "placebo_rate": 0.0,
                                            "max_rate": 1.0},
                            "where_to_look": {"enabled": True, "schemes": ["sentiment"]}},
        "assist_experiment": {"unit": "pair", "salt": "x", "arms": [
            {"name": "a", "surfaces": ["option_sets"]},
            {"name": "b", "surfaces": ["option_sets"]}]}})
    try:
        s = _login(srv, "annot2")
        _save(s, srv, "positive")
        r = s.post(f"{srv.base_url}/api/second_look", json={"instance_id": "r1"})
        assert r.status_code == 200 and r.json() == {"prompt": False}
        # A before-answer surface still says plainly that it is off.
        w = s.get(f"{srv.base_url}/api/where_to_look", params={"scheme": "sentiment"})
        assert w.status_code == 403
    finally:
        srv.stop()
        cleanup_test_directory(d)


def test_hidden_files_are_not_served_from_the_media_directory():
    """potato-skill: with media_directory "." the new assistance secret, in
    .potato/, would have been a /media/ download."""
    import os
    d = create_test_directory("ai_hardening_dotfiles")
    os.makedirs(os.path.join(d, ".potato"), exist_ok=True)
    with open(os.path.join(d, ".potato", "assist_secret"), "w") as handle:
        handle.write("s" * 32)
    with open(os.path.join(d, "visible.txt"), "w") as handle:
        handle.write("hello")
    data = create_test_data_file(d, [{"id": "r1", "text": "Some text."}])
    cfg = create_test_config(d, [RADIO], data_files=[data],
                             additional_config={"media_directory": "."})
    srv = FlaskTestServer(port=find_free_port(preferred_port=9915), debug=False, config_file=cfg)
    assert srv.start(), "server did not start"
    try:
        s = _login(srv, "annot3")
        assert s.get(f"{srv.base_url}/media/visible.txt").status_code == 200
        hidden = s.get(f"{srv.base_url}/media/.potato/assist_secret")
        assert hidden.status_code == 404 and "s" * 32 not in hidden.text
    finally:
        srv.stop()
        cleanup_test_directory(d)
