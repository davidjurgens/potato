"""A machine adjudicator can rule "Nothing to mark here".

adjudication_submit required `answers`, so an item whose contested scheme
could only be decided as "no marks" (spans every annotator ticked, a tick
against a box) could not be decided over MCP.
"""

from types import SimpleNamespace

import pytest
from flask import Flask

from potato.mcp_server import live_handlers
from potato.mcp_server.live_handlers import Refusal, adjudication_submit
from potato.mcp_server.principal import Principal

CONFIG = {"annotation_schemes": [
    {"annotation_type": "span", "name": "people", "description": "d",
     "labels": ["PER"], "required": True},
    {"annotation_type": "radio", "name": "tone", "description": "d",
     "labels": ["calm", "tense"]}],
    "mcp": {"enabled": True}}
BOT = Principal(name="bot-token", role="adjudicator", machine_id="bot")


class Manager:
    adj_config = SimpleNamespace(enabled=True)
    queue = {"q1": object()}
    decisions = {}

    def is_adjudicator(self, who):
        return who == "bot"

    def build_queue(self):
        pass


@pytest.fixture
def submit(monkeypatch):
    app = Flask(__name__)
    app.config["mcp_task_config"] = CONFIG
    posted = []
    monkeypatch.setattr(live_handlers, "internal",
                        lambda *a, **k: (posted.append(k["payload"]) or (200, {})))
    monkeypatch.setattr(live_handlers, "audit", lambda *a, **k: None)
    monkeypatch.setattr("potato.adjudication.get_adjudication_manager", lambda: Manager())

    def run(**args):
        with app.app_context():
            return adjudication_submit(BOT, {"instance_id": "q1", **args})
    run.posted = posted
    return run


def test_nothing_here_alone_is_a_decision(submit):
    assert submit(nothing_here=["people"])["status"] == "ok"
    payload = submit.posted[-1]
    assert payload["nothing_here"] == ["people"]
    assert payload["label_decisions"] == {}
    assert payload["source"] == {"people": "adjudicator"}


def test_a_scheme_without_the_option_and_an_empty_call_are_refused(submit):
    with pytest.raises(Refusal) as e:
        submit(nothing_here=["tone"])
    assert e.value.status == 400 and "tone" in str(e.value)
    with pytest.raises(Refusal) as e:
        submit()
    assert e.value.status == 400
    assert submit.posted == []
