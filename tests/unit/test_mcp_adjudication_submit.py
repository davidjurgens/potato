"""A machine adjudicator decides queued items only, and never overrules one.

`/adjudicate/api/submit` stores a decision for whatever id it is given and
replaces any decision already there. The MCP tool sits in front of it: the
item must be in the queue, and a decision another adjudicator already made
stands.
"""

from types import SimpleNamespace

import pytest
from flask import Flask

from potato.mcp_server import live_handlers
from potato.mcp_server.live_handlers import Refusal, adjudication_submit
from potato.mcp_server.principal import Principal

CONFIG = {"annotation_schemes": [{"annotation_type": "radio", "name": "s",
                                  "description": "d", "labels": ["a", "b"]}],
          "mcp": {"enabled": True}}
BOT = Principal(name="bot-token", role="adjudicator", machine_id="bot")


class Manager:
    def __init__(self, queue, decisions=None):
        self.adj_config = SimpleNamespace(enabled=True)
        self.queue = {i: object() for i in queue}
        self.decisions = decisions or {}
        self.rebuilt = 0

    def is_adjudicator(self, who):
        return who == "bot"

    def build_queue(self):
        self.rebuilt += 1


@pytest.fixture
def submit(monkeypatch):
    app = Flask(__name__)
    app.config["mcp_task_config"] = CONFIG
    posted = []
    monkeypatch.setattr(live_handlers, "internal",
                        lambda *a, **k: (posted.append(k["payload"]) or (200, {})))
    monkeypatch.setattr(live_handlers, "audit", lambda *a, **k: None)

    def run(manager, instance_id):
        monkeypatch.setattr("potato.adjudication.get_adjudication_manager",
                            lambda: manager)
        with app.app_context():
            return adjudication_submit(BOT, {"instance_id": instance_id,
                                             "answers": {"s": "a"}})
    run.posted = posted
    return run


def test_an_item_outside_the_queue_is_refused(submit):
    manager = Manager(queue=["q1"])
    with pytest.raises(Refusal) as e:
        submit(manager, "does-not-exist")
    assert e.value.status == 404
    assert manager.rebuilt == 1
    assert submit.posted == []


def test_a_queued_item_is_decided(submit):
    assert submit(Manager(queue=["q1"]), "q1")["status"] == "ok"
    assert submit.posted[0]["instance_id"] == "q1"


def test_another_adjudicators_decision_stands(submit):
    manager = Manager(queue=["q1"],
                      decisions={"q1": SimpleNamespace(adjudicator_id="dana")})
    with pytest.raises(Refusal) as e:
        submit(manager, "q1")
    assert e.value.status == 409
    assert submit.posted == []


def test_the_machine_may_revise_its_own_decision(submit):
    manager = Manager(queue=["q1"],
                      decisions={"q1": SimpleNamespace(adjudicator_id="bot")})
    assert submit(manager, "q1")["status"] == "ok"


def test_the_rationale_is_sent_as_the_decisions_notes(submit, monkeypatch):
    manager = Manager(queue=["q1"])
    monkeypatch.setattr("potato.adjudication.get_adjudication_manager",
                        lambda: manager)
    app = Flask(__name__)
    app.config["mcp_task_config"] = CONFIG
    with app.app_context():
        adjudication_submit(BOT, {"instance_id": "q1", "answers": {"s": "a"},
                                  "rationale": "both readings fit; a is literal"})
    assert submit.posted[-1]["notes"] == "both readings fit; a is literal"
