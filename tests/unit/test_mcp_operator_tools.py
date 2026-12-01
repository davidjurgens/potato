"""
Operator tools that change a study: add_items, engine_run, engine_certify.
Each is driven through the JSON route so the gate, the handler and the audit
log are exercised together.
"""

import json
import time

import pytest
from flask import Flask

from potato.mcp_server import live_handlers
from potato.mcp_server.routes import mcp_bp
from potato.server_utils.agent_tokens import issue_token
from tests.helpers.test_utils import create_test_directory


@pytest.fixture
def surface():
    from potato.item_state_management import (clear_item_state_manager,
                                              init_item_state_manager)
    task_dir = create_test_directory(f"mcp_operator_{time.time_ns()}")
    config = {
        "annotation_task_name": "Ops", "task_dir": task_dir,
        "output_annotation_dir": f"{task_dir}/out",
        "item_properties": {"id_key": "id", "text_key": "text"},
        "annotation_schemes": [],
        "mcp": {"enabled": True, "audit_log": f"{task_dir}/audit.jsonl",
                "tools": ["add_items", "engine_run", "engine_certify", "get_item"]},
    }
    clear_item_state_manager()
    ism = init_item_state_manager(config)
    ism.add_item("existing", {"id": "existing", "text": "first"})
    app = Flask(__name__)
    app.config["mcp_task_config"] = config
    app.register_blueprint(mcp_bp)
    admin = issue_token("ops", role="admin", config=config)
    weak = issue_token("weak", role="annotator", config=config)
    yield app.test_client(), admin, weak, ism, config
    clear_item_state_manager()


def _post(client, tool, token, payload=None):
    return client.post(f"/api/mcp/tools/{tool}", json=payload or {},
                       headers={"Authorization": f"Bearer {token}"})


def _events(config):
    with open(config["mcp"]["audit_log"]) as f:
        return [json.loads(line) for line in f]


class TestAddItems:
    def test_items_are_added_and_journalled(self, surface):
        client, admin, _, ism, config = surface
        r = _post(client, "add_items", admin,
                  {"items": [{"id": "n1", "text": "new one"}, {"id": "n2", "text": "two"}]})
        assert r.status_code == 200, r.get_json()
        assert r.get_json()["added"] == ["n1", "n2"]
        assert ism.find_item("n1") is not None
        assert _post(client, "get_item", admin, {"instance_id": "n2"}).status_code == 200
        assert any(e["event"] == "items_added" and e["count"] == 2 for e in _events(config))

        # A restart brings them back from the journal.
        from potato.item_state_management import (clear_item_state_manager,
                                                  init_item_state_manager)
        from potato.server_utils.runtime_items import load_runtime_items
        clear_item_state_manager()
        fresh = init_item_state_manager(config)
        assert load_runtime_items(config, fresh) == 2
        assert fresh.find_item("n1") is not None

    def test_an_item_without_its_id_adds_nothing(self, surface):
        client, admin, _, ism, _ = surface
        r = _post(client, "add_items", admin,
                  {"items": [{"id": "ok", "text": "x"}, {"text": "no id"}]})
        assert r.status_code == 400
        assert ism.find_item("ok") is None, "validated before anything is written"

    def test_a_duplicate_id_adds_nothing(self, surface):
        client, admin, _, ism, _ = surface
        r = _post(client, "add_items", admin,
                  {"items": [{"id": "fresh", "text": "x"}, {"id": "existing", "text": "y"}]})
        assert r.status_code == 409
        assert r.get_json()["existing"] == ["existing"]
        assert ism.find_item("fresh") is None
        r = _post(client, "add_items", admin,
                  {"items": [{"id": "twice", "text": "x"}, {"id": "twice", "text": "y"}]})
        assert r.status_code == 409 and r.get_json()["repeated"] == ["twice"]
        assert ism.find_item("twice") is None

    def test_an_annotator_token_cannot_add(self, surface):
        client, _, weak, ism, _ = surface
        r = _post(client, "add_items", weak, {"items": [{"id": "z", "text": "x"}]})
        assert r.status_code == 403
        assert ism.find_item("z") is None


class TestEngineTools:
    def test_engine_run_ticks_the_planner_and_is_audited(self, surface, monkeypatch):
        client, admin, _, _, config = surface
        ticks = []

        class Planner:
            def tick(self):
                ticks.append(1)
                return {"requests": 2}

        monkeypatch.setattr(live_handlers, "_engine", lambda: object())
        import potato.labeling_engine.integration.hooks as hooks
        monkeypatch.setattr(hooks, "get_planner", lambda: Planner())
        r = _post(client, "engine_run", admin)
        assert r.status_code == 200 and r.get_json() == {"requests": 2}
        assert ticks == [1]
        assert any(e["event"] == "engine_run" for e in _events(config))

    def test_engine_run_without_a_planner_is_a_409(self, surface, monkeypatch):
        client, admin, _, _, _ = surface
        monkeypatch.setattr(live_handlers, "_engine", lambda: object())
        import potato.labeling_engine.integration.hooks as hooks
        monkeypatch.setattr(hooks, "get_planner", lambda: None)
        assert _post(client, "engine_run", admin).status_code == 409

    def test_engine_certify_passes_retest_only_when_true(self, surface, monkeypatch):
        client, admin, _, _, config = surface
        seen = []

        class Scheme:
            name = "sentiment"

        class Engine:
            def schemes(self):
                return [Scheme()]

            def certify(self, scheme, retest=False):
                seen.append(retest)
                return {"certified": True}

        monkeypatch.setattr(live_handlers, "_engine", lambda: Engine())
        r = _post(client, "engine_certify", admin, {"retest": "yes"})
        assert r.status_code == 200
        assert r.get_json() == {"sentiment": {"certified": True}}
        _post(client, "engine_certify", admin, {"retest": True})
        assert seen == [False, True]
        assert any(e["event"] == "engine_certify" for e in _events(config))

    def test_the_engine_being_off_is_refused_not_a_500(self, surface):
        client, admin, _, _, _ = surface
        r = _post(client, "engine_certify", admin)
        assert 400 <= r.status_code < 500
        assert "error" in r.get_json()


class TestBounds:
    def test_add_items_takes_a_bounded_batch(self, surface):
        client, admin, _, ism, _ = surface
        items = [{"id": f"n{i}", "text": "x"} for i in range(live_handlers.MAX_ADD_ITEMS + 1)]
        r = _post(client, "add_items", admin, {"items": items})
        assert r.status_code == 400
        assert not ism.has_item("n0")


@pytest.mark.parametrize("value", ["nan", float("nan"), "inf", float("-inf")])
def test_a_number_answer_must_be_finite(value):
    from potato.mcp_server.answer_shapes import AnswerError, _number

    with pytest.raises(AnswerError, match="finite"):
        _number(value, {"min_value": 1, "max_value": 10}, "score")


class TestEverySpanProblemAtOnce:
    """Label answers named every problem together; spans stopped at the
    first, so three bad spans took three round trips."""

    SCHEMES = {"ner": {"annotation_type": "span", "name": "ner",
                       "labels": ["PER", "ORG"]},
               "s": {"annotation_type": "radio", "name": "s", "labels": ["a", "b"]}}

    def test_three_bad_spans_are_named_together(self):
        from potato.mcp_server.answer_shapes import AnswerError, build_payload

        with pytest.raises(AnswerError) as e:
            build_payload(self.SCHEMES, {"s": "zzz"}, spans=[
                {"schema": "nope", "label": "PER", "start": 0, "end": 2},
                {"schema": "ner", "label": "zzz", "start": 0, "end": 2},
                {"schema": "ner", "label": "PER", "start": 0, "end": 99},
            ], text="Ada Lovelace")
        message = str(e.value)
        for part in ("spans[0].schema 'nope'", "spans[1].label 'zzz'",
                     "spans[2] ends at 99", "'zzz'"):
            assert part in message, message

    def test_good_spans_still_come_through(self):
        from potato.mcp_server.answer_shapes import spans_to_payload

        out = spans_to_payload(self.SCHEMES, [
            {"schema": "ner", "label": "PER", "start": 0, "end": 3}], "Ada Lovelace")
        assert out == [{"schema": "ner", "name": "PER", "title": "PER",
                        "start": 0, "end": 3, "value": 1}]
