"""A panel of machine coders reaching adjudication without anyone signing in.

Two routes in: a ``predictions_file`` on each declared machine annotator,
read at boot, and labeling-engine sources marked ``machine_annotator: true``.
Both must write the user side and the item side, or agreement and the
adjudication queue see nobody (the MCP bug of 2026-09).
"""

import json
import os
import time

import pytest

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

SCHEMES = [{"annotation_type": "radio", "name": "sentiment",
            "description": "Sentiment",
            "labels": ["positive", "negative", "neutral"]}]

ADJUDICATION = {"enabled": True, "adjudicator_users": ["curator"],
                "include_machine_annotators": True, "min_human_annotations": 0,
                "min_annotations": 2, "agreement_threshold": 0.75}

PANEL = [
    ("a1", "gpt_a", "positive"), ("a1", "gpt_b", "positive"), ("a1", "gpt_c", "negative"),
    ("a2", "gpt_a", "negative"), ("a2", "gpt_b", "negative"), ("a2", "gpt_c", "negative"),
    ("a3", "gpt_a", "neutral"), ("a3", "gpt_b", "positive"), ("a3", "gpt_c", "bogus"),
]


def _queue_ids():
    from potato.adjudication import get_adjudication_manager
    return {item.instance_id for item in get_adjudication_manager().build_queue()}


def _labels(user_id, instance_id):
    from potato.user_state_management import get_user_state_manager
    state = get_user_state_manager().get_user_state(user_id)
    return {label.get_name() for label in
            state.instance_id_to_label_to_value.get(instance_id, {})}


class TestPredictionsFile:
    @pytest.fixture(scope="class")
    def server(self):
        test_dir = create_test_directory("machine_panel_predictions_file")
        try:
            create_test_data_file(test_dir, [
                {"id": i, "text": f"Item {i}"} for i in ("a1", "a2", "a3")])
            panel = os.path.join(test_dir, "panel.jsonl")
            with open(panel, "w") as f:
                for item_id, rater, label in PANEL:
                    f.write(json.dumps({"id": item_id, "annotator": rater,
                                        "schema": "sentiment", "label": label}) + "\n")
            config_file = create_test_config(
                test_dir, SCHEMES, data_files=["test_data.jsonl"],
                annotation_task_name="Panel from a file",
                additional_config={
                    "machine_annotators": {"enabled": True, "annotators": [
                        {"id": r, "kind": "llm", "model": f"model-{r[-1]}",
                         "predictions_file": "panel.jsonl"}
                        for r in ("gpt_a", "gpt_b", "gpt_c")]},
                    "adjudication": ADJUDICATION,
                })
            srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
            if not srv.start():
                pytest.fail("server did not start")
            srv.panel_path = panel
            yield srv
            srv.stop()
        finally:
            cleanup_test_directory(test_dir)

    def test_every_rater_is_an_annotator_of_its_items(self, server):
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        assert ism.get_annotators_for_item("a1") == {"gpt_a", "gpt_b", "gpt_c"}
        # gpt_c's "bogus" is not a label; it was refused, not stored.
        assert ism.get_annotators_for_item("a3") == {"gpt_a", "gpt_b"}

    def test_answers_are_stored_as_a_browser_stores_them(self, server):
        assert _labels("gpt_a", "a1") == {"positive"}
        assert _labels("gpt_c", "a3") == set()

    def test_raters_are_declared_machines(self, server):
        from potato.annotator_origin import describe, is_machine
        from potato.user_state_management import get_user_state_manager
        state = get_user_state_manager().get_user_state("gpt_b")
        assert is_machine(state)
        assert describe(state) == "gpt_b: model-b (llm)"

    def test_only_the_split_items_are_queued(self, server):
        assert _queue_ids() == {"a1", "a3"}

    def test_the_file_replaces_the_answers_when_reloaded(self, server):
        from potato.flask_server import config
        from potato.item_state_management import get_item_state_manager
        from potato.machine_raters import load_declared_predictions
        # Queued while split, so the rescan below has a stale entry to drop.
        assert "a1" in _queue_ids()
        with open(server.panel_path, "w") as f:
            for item_id, rater, label in PANEL:
                if (item_id, rater) == ("a3", "gpt_a"):
                    continue                    # the row is gone
                if (item_id, rater) == ("a1", "gpt_c"):
                    label = "positive"          # the answer changed
                f.write(json.dumps({"id": item_id, "annotator": rater,
                                    "schema": "sentiment", "label": label}) + "\n")
        load_declared_predictions(config)
        assert _labels("gpt_a", "a3") == set()
        assert "gpt_a" not in get_item_state_manager().get_annotators_for_item("a3")
        assert _labels("gpt_c", "a1") == {"positive"}
        assert "a1" not in _queue_ids()


    def test_a_rater_with_no_rows_left_is_cleared(self, server):
        # Every row for gpt_b deleted: it belongs to its file, so it holds
        # nothing, rather than keeping what an earlier boot loaded.
        from potato.flask_server import config
        from potato.item_state_management import get_item_state_manager
        from potato.machine_raters import load_declared_predictions
        with open(server.panel_path, "w") as f:
            for item_id, rater, label in PANEL:
                if rater != "gpt_b":
                    f.write(json.dumps({"id": item_id, "annotator": rater,
                                        "schema": "sentiment", "label": label}) + "\n")
        load_declared_predictions(config)
        for item_id in ("a1", "a2", "a3"):
            assert _labels("gpt_b", item_id) == set()
            assert "gpt_b" not in get_item_state_manager().get_annotators_for_item(item_id)

    def test_the_assigned_set_is_read_once_per_write(self, server):
        # It is copied on every call, and once per item made a large rater
        # hold the global state lock for seconds on each planner pass.
        from potato.flask_server import config
        from potato.machine_raters import write_rater_answers
        from potato.user_state_management import get_user_state_manager
        state = get_user_state_manager().get_user_state("gpt_a")
        calls = []
        original = state.get_assigned_instance_ids
        state.get_assigned_instance_ids = lambda: (calls.append(1), original())[1]
        try:
            write_rater_answers(config, "gpt_a",
                                {i: {"sentiment": "positive"} for i in ("a1", "a2", "a3")},
                                ["sentiment"], source="test")
        finally:
            del state.get_assigned_instance_ids
        assert len(calls) == 1


class TestEngineSources:
    @pytest.fixture(scope="class")
    def server(self):
        test_dir = create_test_directory("machine_panel_engine_sources")
        try:
            labels = ["positive", "negative", "neutral"]
            create_test_data_file(test_dir, [
                {"id": f"e{i}", "text": f"Item {i}", "gold": labels[i % 3]}
                for i in range(12)])
            coders = [{"id": f"coder_{c}", "kind": "fixture", "error_rate": 0.3,
                       "seed": n, "machine_annotator": True}
                      for n, c in enumerate("abc")]
            config_file = create_test_config(
                test_dir, SCHEMES, data_files=["test_data.jsonl"],
                annotation_task_name="Panel from the engine",
                additional_config={
                    "labeling_engine": {
                        "enabled": True,
                        "sources": coders + [{"id": "panel", "kind": "jury",
                                              "members": [c["id"] for c in coders]}],
                        "cascade": ["panel"],
                        "runtime": {"planner_interval": 1},
                    },
                    "adjudication": ADJUDICATION,
                })
            srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
            if not srv.start():
                pytest.fail("server did not start")
            yield srv
            srv.stop()
        finally:
            cleanup_test_directory(test_dir)

    def _wait_for_raters(self):
        from potato.item_state_management import get_item_state_manager
        ism = get_item_state_manager()
        deadline = time.time() + 30
        while time.time() < deadline:
            if all(len(ism.get_annotators_for_item(f"e{i}")) == 3 for i in range(12)):
                return ism
            time.sleep(0.5)
        pytest.fail("the planner never wrote the three raters")

    def test_each_member_becomes_a_rater_on_every_item(self, server):
        ism = self._wait_for_raters()
        assert ism.get_annotators_for_item("e0") == {"coder_a", "coder_b", "coder_c"}

    def test_rater_answers_are_the_members_predictions(self, server):
        self._wait_for_raters()
        from potato.labeling_engine.integration.hooks import get_engine
        engine = get_engine()
        scheme = engine.scheme("sentiment")
        version = engine.source("coder_b").version(scheme).version_id
        predictions = engine.store.current_predictions("sentiment", version)
        for item_id, prediction in predictions.items():
            assert _labels("coder_b", item_id) == {prediction.value}

    def test_the_raters_are_declared_machines(self, server):
        self._wait_for_raters()
        from potato.annotator_origin import is_machine
        from potato.user_state_management import get_user_state_manager
        state = get_user_state_manager().get_user_state("coder_a")
        assert is_machine(state)
        assert state.origin["declared_in"] == "labeling_engine"

    def test_an_unreadable_prompt_leaves_the_rater_alone(self, server):
        # A source whose version cannot be computed this pass (a prompt file
        # gone missing) has not changed its answers; clearing them would pull
        # its queue entries every planner pass until the file is back.
        from potato.labeling_engine.integration.hooks import get_engine
        from potato.labeling_engine.integration.raters import materialize_machine_raters
        from potato.labeling_engine.sources.base import SourceError
        self._wait_for_raters()
        engine = get_engine()
        before = {f"e{i}": _labels("coder_a", f"e{i}") for i in range(12)}
        source = engine.source("coder_a")
        original = source.version

        def broken(scheme):
            raise SourceError("prompt_file could not be read")
        source.version = broken
        try:
            materialize_machine_raters(engine)
        finally:
            source.version = original
        assert {f"e{i}": _labels("coder_a", f"e{i}") for i in range(12)} == before

    def test_disagreements_are_queued(self, server):
        self._wait_for_raters()
        # Three coders at 30% error on three labels: some items split.
        assert _queue_ids()


STANCE = [{"annotation_type": "radio", "name": "sentiment", "description": "Stance",
           "labels": ["favor", "against", "none"]}]


class TestSpreadsheetPanelWithPeople:
    """The example's shape: a wide panel sheet with reasoning, people's codes
    in another sheet, majority consensus and an audit sample."""

    @pytest.fixture(scope="class")
    def server(self):
        test_dir = create_test_directory("machine_panel_spreadsheets")
        try:
            items = {"p1": ("favor", "favor", "favor"),
                     "p2": ("favor", "against", "none"),
                     "p3": ("favor", "favor", "against"),
                     "p4": ("none", "none", "none")}
            create_test_data_file(test_dir, [{"id": i, "text": f"Post {i}"} for i in items])
            with open(os.path.join(test_dir, "panel.csv"), "w") as f:
                f.write("id,gpt_a,gpt_a:rationale,sonnet_a,gemma_a\n")
                for i, (a, b, c) in items.items():
                    f.write(f"{i},{a},Reason for {a},{b},{c}\n")
            with open(os.path.join(test_dir, "human.csv"), "w") as f:
                # text is item data; gpt_a is a declared machine and refused.
                f.write("id,text,coder_1,gpt_a\np1,Post p1,favor,against\n"
                        "p2,Post p2,against,against\n")
            config_file = create_test_config(
                test_dir, STANCE, data_files=["test_data.jsonl"],
                annotation_task_name="Panel from spreadsheets",
                additional_config={
                    "admin_api_key": "panel-key",
                    "machine_annotators": {"enabled": True, "annotators": [
                        {"id": r, "kind": "llm", "predictions_file": "panel.csv"}
                        for r in ("gpt_a", "sonnet_a", "gemma_a")]},
                    "human_annotations_file": "human.csv",
                    "adjudication": dict(ADJUDICATION, consensus="majority",
                                         audit_unanimous_rate=1.0),
                })
            srv = FlaskTestServer(port=find_free_port(), config_file=config_file)
            if not srv.start():
                pytest.fail("server did not start")
            yield srv
            srv.stop()
        finally:
            cleanup_test_directory(test_dir)

    def test_people_load_as_people_and_item_columns_are_skipped(self, server):
        from potato.annotator_origin import is_human
        from potato.user_state_management import get_user_state_manager
        usm = get_user_state_manager()
        assert is_human(usm.get_user_state("coder_1"))
        assert _labels("coder_1", "p2") == {"against"}
        assert not usm.has_user("text")
        # The sheet's gpt_a column did not overwrite the machine's answer.
        assert _labels("gpt_a", "p1") == {"favor"}

    def test_reasoning_reaches_the_queue_item(self, server):
        from potato.adjudication import get_adjudication_manager
        get_adjudication_manager().build_queue()
        item = get_adjudication_manager().queue["p2"]
        assert item.rationales["gpt_a"] == {"sentiment": "Reason for favor"}

    def test_majority_settles_and_the_audit_queues_settled_items(self, server):
        from potato.adjudication import get_adjudication_manager
        mgr = get_adjudication_manager()
        mgr.build_queue()
        assert mgr.queue["p2"].audit is False      # a real split
        assert mgr.queue["p3"].audit is True       # 2-1, settled, audited at rate 1
        assert mgr.queue["p4"].audit is True       # unanimous, audited

    def test_a_persons_own_edit_survives_a_reload(self, server):
        from potato.flask_server import config
        from potato.item_state_management import Label
        from potato.machine_raters import load_human_annotations
        from potato.phase import UserPhase
        from potato.user_state_management import get_user_state_manager
        state = get_user_state_manager().get_user_state("coder_1")
        phase = state.get_current_phase_and_page()
        state.advance_to_phase(UserPhase.ANNOTATION, None)
        state.clear_schema_labels("p2", "sentiment")
        state.add_label_annotation("p2", Label("sentiment", "none"), "none")
        state.advance_to_phase(*phase)
        load_human_annotations(config)
        assert _labels("coder_1", "p2") == {"none"}

    def test_a_refused_label_on_a_kept_answer_is_counted_once(self, server):
        from potato.flask_server import config
        from potato.item_state_management import Label
        from potato.machine_raters import write_rater_answers, RaterWriteSummary
        from potato.phase import UserPhase
        from potato.user_state_management import get_user_state_manager
        state = get_user_state_manager().get_user_state("coder_1")
        phase = state.get_current_phase_and_page()
        state.advance_to_phase(UserPhase.ANNOTATION, None)
        state.clear_schema_labels("p1", "sentiment")
        state.add_label_annotation("p1", Label("sentiment", "against"), "against")
        state.advance_to_phase(*phase)
        summary = write_rater_answers(
            config, "coder_1", {"p1": {"sentiment": "bogus"}}, ["sentiment"],
            source="test", summary=RaterWriteSummary(kind="Annotator"),
            authoritative=False)
        assert summary["problems"] == 1
        assert summary.get("kept") is None
        assert _labels("coder_1", "p1") == {"against"}

    def test_a_bad_label_leaves_the_earlier_answer(self, server):
        # A typo in the file is refused; it must not delete what the earlier
        # import wrote, for a person or for a machine rater.
        from potato.flask_server import config
        from potato.machine_raters import write_rater_answers, RaterWriteSummary
        for person, authoritative in (("typo_person", False), ("typo_machine", True)):
            write_rater_answers(config, person, {"p3": {"sentiment": "favor"}},
                                ["sentiment"], source="test",
                                authoritative=authoritative)
            summary = write_rater_answers(
                config, person, {"p3": {"sentiment": "fovor"}}, ["sentiment"],
                source="test", summary=RaterWriteSummary(),
                authoritative=authoritative)
            assert _labels(person, "p3") == {"favor"}, person
            assert summary["problems"] == 1 and summary["cleared"] == 0, person
            assert summary.get("kept") is None, person

    def test_imported_people_keep_their_place_in_the_study(self, server):
        # A coder from the file who signs in later still goes through the
        # phases a new participant does.
        from potato.user_state_management import get_user_state_manager
        usm = get_user_state_manager()
        fresh = usm.get_or_create_user("phase_probe_person")
        assert (usm.get_user_state("coder_1").get_phase()
                == fresh.get_phase())

    def test_rater_accuracy_scores_against_decisions(self, server):
        import requests
        from potato.adjudication import AdjudicationDecision, get_adjudication_manager
        mgr = get_adjudication_manager()
        mgr.build_queue()
        for iid, label in (("p2", "against"), ("p3", "against")):
            mgr.submit_decision(AdjudicationDecision(
                instance_id=iid, adjudicator_id="curator", timestamp="t",
                label_decisions={"sentiment": label}, span_decisions=[],
                source={"sentiment": "adjudicator"}, confidence="high", notes="",
                error_taxonomy=[]))
        assert mgr.decisions["p3"].audit is True
        report = requests.get(f"{server.base_url}/admin/rater-accuracy",
                              headers={"X-API-Key": "panel-key"}).json()
        by_id = {r["id"]: r for r in report["raters"]}
        assert by_id["sonnet_a"]["schemes"]["sentiment"] == {
            "n": 2, "correct": 1, "accuracy": 0.5,
            "confusion": {"against": {"against": 1, "favor": 1}}}
        assert by_id["gemma_a"]["accuracy"] == 0.5   # none on p2, against on p3
        assert by_id["gpt_a"]["accuracy"] == 0.0     # favor on both
        assert by_id["coder_1"]["kind"] == "human"
        assert report["audit"]["n_items"] == 1
        assert report["audit"]["overturned"] == 1

    def test_an_audit_upheld_against_one_dissenter_is_not_overturned(self, server):
        # p3 settled favor 2-1 (gemma_a said against). A ruling of favor
        # upholds the settled answer; outvoting one rater is not an overturn.
        import requests
        from potato.adjudication import AdjudicationDecision, get_adjudication_manager
        mgr = get_adjudication_manager()
        mgr.build_queue()
        mgr.submit_decision(AdjudicationDecision(
            instance_id="p3", adjudicator_id="curator", timestamp="t2",
            label_decisions={"sentiment": "favor"}, span_decisions=[],
            source={"sentiment": "adjudicator"}, confidence="high", notes="",
            error_taxonomy=[]))
        assert mgr.decisions["p3"].audit is True
        report = requests.get(f"{server.base_url}/admin/rater-accuracy",
                              headers={"X-API-Key": "panel-key"}).json()
        assert report["audit"]["n_items"] == 1
        assert report["audit"]["overturned"] == 0
        assert report["audit"]["items_overturned"] == []
        assert report["audit"]["overturn_rate"] == 0.0
