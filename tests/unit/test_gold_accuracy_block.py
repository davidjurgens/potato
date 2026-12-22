"""gold_standards.accuracy.on_below_threshold: block.

Gold accuracy under `min_threshold` used to list the annotator in the admin
dashboard and do nothing else. Attention checks could stop an annotator; gold
standards could not, so a crowdsourced study had to find and reject low-accuracy
workers by hand. `on_below_threshold: block` stops them the way an attention
block does, and `flag` (the default) keeps the old behaviour.
"""

import json
import os

import pytest

from potato.quality_control import QualityControlManager
from potato.server_utils.config_module import ConfigValidationError
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

GOLD = [{"id": f"g{i}", "text": f"item {i}", "gold_label": {"stance": "Sincere"}}
        for i in range(1, 6)]
WRONG = {"stance": "Sarcastic"}
RIGHT = {"stance": "Sincere"}


@pytest.fixture
def study_dir():
    d = create_test_directory("gold_accuracy_block")
    with open(os.path.join(d, "gold.json"), "w", encoding="utf-8") as fh:
        json.dump(GOLD, fh)
    yield d
    cleanup_test_directory(d)


def make_config(study_dir, attention=False, **accuracy):
    accuracy = {"min_threshold": 0.7, "evaluation_count": 3, **accuracy}
    config = {
        "output_annotation_dir": os.path.join(study_dir, "annotation_output"),
        "gold_standards": {"enabled": True, "items_file": "gold.json",
                           "mode": "mixed", "frequency": 2, "accuracy": accuracy},
    }
    if attention:
        with open(os.path.join(study_dir, "attn.json"), "w", encoding="utf-8") as fh:
            json.dump([{"id": "a1", "text": "pick Sincere",
                        "expected_answer": RIGHT}], fh)
        config["attention_checks"] = {"enabled": True, "items_file": "attn.json",
                                      "frequency": 3}
    return config


def answer(qc, user, answers):
    """Grade `answers` (one per gold item, in order); return the last result."""
    result = None
    for item, response in zip(GOLD, answers):
        result = qc.validate_gold_response(user, item["id"], response)
    return result


class TestFlagIsTheDefault:
    def test_below_threshold_is_listed_and_not_blocked(self, study_dir):
        qc = QualityControlManager(make_config(study_dir), study_dir)
        result = answer(qc, "pat", [WRONG, WRONG, WRONG])
        assert "pat" in qc.users_below_accuracy_threshold()
        assert not result.get("blocked")
        assert qc.is_user_blocked("pat") is False


class TestBlock:
    def test_blocks_once_evaluation_count_is_reached(self, study_dir):
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        first_two = answer(qc, "pat", [WRONG, WRONG])
        assert not first_two.get("blocked"), "blocked before evaluation_count items"
        assert qc.is_user_blocked("pat") is False

        third = qc.validate_gold_response("pat", "g3", WRONG)
        assert third["blocked"] is True
        assert third["newly_blocked"] is True
        assert third["reason"] == "gold_accuracy"
        assert qc.is_user_blocked("pat") is True

    def test_an_accurate_annotator_is_not_blocked(self, study_dir):
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        # 3/3, then 3/4 = 0.75, then 4/5 = 0.8: never under 0.7 once counted
        result = answer(qc, "ann", [RIGHT, RIGHT, RIGHT, WRONG, RIGHT])
        assert not result.get("blocked")
        assert qc.is_user_blocked("ann") is False

    def test_only_the_crossing_reports_newly_blocked(self, study_dir):
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        answer(qc, "pat", [WRONG, WRONG, WRONG])
        again = qc.validate_gold_response("pat", "g4", WRONG)
        assert again["blocked"] is True
        assert again["newly_blocked"] is False

    def test_silent_study_reveals_no_answer(self, study_dir):
        """A silent study's block message must not grade the item."""
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        result = answer(qc, "pat", [WRONG, WRONG, WRONG])
        assert "correct" not in result
        assert "gold_label" not in result
        assert "Sincere" not in json.dumps(result)

    def test_custom_message(self, study_dir):
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block",
                        block_message="Thanks, that is all."), study_dir)
        assert answer(qc, "pat", [WRONG] * 3)["message"] == "Thanks, that is all."

    def test_works_without_attention_checks(self, study_dir):
        """is_user_blocked returned False whenever attention checks were off."""
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        assert qc.qc_config.attention_checks_enabled is False
        answer(qc, "pat", [WRONG] * 3)
        assert qc.is_user_blocked("pat") is True

    def test_survives_a_restart(self, study_dir):
        config = make_config(study_dir, on_below_threshold="block")
        answer(QualityControlManager(config, study_dir), "pat", [WRONG] * 3)
        assert QualityControlManager(config, study_dir).is_user_blocked("pat") is True

    def test_switching_back_to_flag_keeps_an_existing_block(self, study_dir):
        """The block ended the task and gave the items to others. Lifting it
        reopened nothing and only turned a crowd worker's failure code into
        the success code."""
        answer(QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir),
            "pat", [WRONG] * 3)
        flagged = QualityControlManager(make_config(study_dir), study_dir)
        assert flagged.is_user_blocked("pat") is True
        # ...and flag mode blocks nobody new.
        answer(flagged, "sam", [WRONG] * 3)
        assert flagged.is_user_blocked("sam") is False

    def test_turning_attention_checks_off_keeps_an_attention_block(self, study_dir):
        blocking = QualityControlManager(
            make_config(study_dir, attention=True), study_dir)
        blocking.qc_config.attention_block_threshold = 1
        blocking.validate_attention_response("pat", "a1", WRONG)
        assert blocking.is_user_blocked("pat") is True
        assert QualityControlManager(make_config(study_dir), study_dir).is_user_blocked("pat") is True

    def test_an_empty_message_falls_back_to_the_default(self, study_dir):
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block", block_message="  "), study_dir)
        answer(qc, "pat", [WRONG] * 3)
        assert qc.block_message("pat").startswith("Your answers on the quality-check items")

    def test_turning_attention_checks_off_keeps_a_gold_block(self, study_dir):
        """The two kinds of block are lifted by their own switch only."""
        answer(QualityControlManager(
            make_config(study_dir, attention=True, on_below_threshold="block"),
            study_dir), "pat", [WRONG] * 3)
        no_attention = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        assert no_attention.is_user_blocked("pat") is True

    def test_block_message_names_the_check_that_blocked(self, study_dir):
        """Pages after the block showed the attention-check message to an
        annotator a gold block had stopped, on a study with no attention
        checks."""
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block",
                        block_message="Gold says no."), study_dir)
        answer(qc, "pat", [WRONG] * 3)
        assert qc.block_message("pat") == "Gold says no."
        assert qc.block_message("someone_else") == qc.qc_config.attention_block_message

    def test_metrics_list_the_blocked(self, study_dir):
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        answer(qc, "pat", [WRONG] * 3)
        gold = qc.get_quality_metrics()["gold_standards"]
        assert gold["on_below_threshold"] == "block"
        assert gold["blocked_users"] == ["pat"]


class TestConfigValidation:
    def _validate(self, accuracy):
        from potato.server_utils.config_module import validate_quality_control_config
        validate_quality_control_config({"gold_standards": {
            "enabled": True, "items_file": "gold.json", "accuracy": accuracy}})

    def test_rejects_an_unknown_action(self):
        with pytest.raises(ConfigValidationError, match="on_below_threshold"):
            self._validate({"on_below_threshold": "ban"})

    @pytest.mark.parametrize("bad", [3, "", "   "])
    def test_rejects_a_message_that_says_nothing(self, bad):
        with pytest.raises(ConfigValidationError, match="block_message"):
            self._validate({"on_below_threshold": "block", "block_message": bad})

    @pytest.mark.parametrize("action", ["flag", "block"])
    def test_accepts_both_actions(self, action):
        self._validate({"on_below_threshold": action})


def test_webhook_payload_carries_no_answers():
    from potato.webhooks.events import (ALL_EVENTS, QUALITY_GOLD_ACCURACY_BLOCKED,
                                        build_gold_accuracy_blocked_payload)
    assert QUALITY_GOLD_ACCURACY_BLOCKED in ALL_EVENTS
    payload = build_gold_accuracy_blocked_payload(
        user_id="pat", instance_id="g3", accuracy=0.0, evaluated=3,
        threshold=0.7, message="m")
    assert payload["event"] == "quality.gold_accuracy_blocked"
    assert set(payload["data"]) == {"user_id", "instance_id", "accuracy",
                                    "evaluated", "threshold", "message", "blocked"}


def test_mcp_tells_a_blocked_machine_it_is_done(study_dir, monkeypatch):
    """get_next_item had no block check, and a refused submit told the
    machine to call get_next_item again."""
    from types import SimpleNamespace

    import potato.quality_control as qcm
    from potato.mcp_server import live_handlers as lh

    qc = QualityControlManager(
        make_config(study_dir, on_below_threshold="block",
                    block_message="Gold says no."), study_dir)
    answer(qc, "machine_1", [WRONG] * 3)
    monkeypatch.setattr(qcm, "get_quality_control_manager", lambda: qc)
    assert lh._qc_block_message("machine_1") == "Gold says no."
    assert lh._qc_block_message("machine_2") is None

    monkeypatch.setattr(lh, "ensure_machine", lambda principal: object())
    monkeypatch.setattr(lh, "_where", lambda state: {})
    out = lh.get_next_item(SimpleNamespace(machine_id="machine_1"), {})
    assert out["item"] is None and out["done"] is True and out["blocked"] is True
    assert "Gold says no." in out["next"] and "get_next_item" not in out["next"]


class TestUnblock:
    """An admin can lift a block. Before, nothing could: a wrong gold label
    permanently stopped everyone who answered that item correctly."""

    def test_unblock_lifts_a_gold_block_and_survives_a_restart(self, study_dir):
        config = make_config(study_dir, on_below_threshold="block")
        qc = QualityControlManager(config, study_dir)
        answer(qc, "pat", [WRONG] * 3)
        assert qc.unblock("pat")["lifted"] == ["gold_standards"]
        assert qc.is_user_blocked("pat") is False
        assert QualityControlManager(config, study_dir).is_user_blocked("pat") is False

    def test_the_next_gold_item_does_not_reblock_at_once(self, study_dir):
        """Accuracy over all results is still 0/4; the block decision starts
        again from the unblock and needs evaluation_count new results."""
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        answer(qc, "pat", [WRONG] * 3)
        qc.unblock("pat")
        result = qc.validate_gold_response("pat", "g4", WRONG)
        assert not result.get("blocked")
        assert qc.is_user_blocked("pat") is False
        # ...but three more wrong answers block again.
        qc.validate_gold_response("pat", "g5", WRONG)
        qc.gold_items.append({"id": "g6"})
        qc.gold_labels["g6"] = RIGHT
        assert qc.validate_gold_response("pat", "g6", WRONG)["blocked"] is True

    def test_the_history_is_kept(self, study_dir):
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        answer(qc, "pat", [WRONG] * 3)
        qc.unblock("pat")
        assert qc.get_gold_accuracy("pat")["total"] == 3
        assert "pat" in qc.users_below_accuracy_threshold()

    def test_unblock_lifts_an_attention_block(self, study_dir):
        config = make_config(study_dir, attention=True)
        qc = QualityControlManager(config, study_dir)
        qc.qc_config.attention_block_threshold = 2
        qc.validate_attention_response("pat", "a1", WRONG)
        qc.attention_results["pat"].append(qc.attention_results["pat"][0])  # a second failure
        qc.blocked_users.add("pat")
        assert qc.is_user_blocked("pat") is True
        assert qc.unblock("pat")["lifted"] == ["attention_checks"]
        assert qc.is_user_blocked("pat") is False

    def test_unblocking_someone_not_blocked_lifts_nothing(self, study_dir):
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block"), study_dir)
        assert qc.unblock("nobody")["lifted"] == []


class TestUnblockWindow:
    """After an unblock, only answers given since count toward a new block,
    however the result list is reordered."""

    @pytest.mark.parametrize("g1_again", [RIGHT, WRONG])
    def test_reanswering_a_gold_item_from_before_the_unblock(self, study_dir, g1_again):
        """Re-answering g1 moved its result to the end of the list, so a
        positional window held only g3 and never reached evaluation_count."""
        qc = QualityControlManager(
            make_config(study_dir, on_below_threshold="block",
                        min_threshold=0.9, evaluation_count=2), study_dir)
        answer(qc, "pat", [WRONG, WRONG])
        assert qc.is_user_blocked("pat")
        qc.unblock("pat")
        qc.validate_gold_response("pat", "g1", g1_again)
        result = qc.validate_gold_response("pat", "g3", WRONG)
        assert result.get("blocked") is True     # 0.5 or 0.0 against 0.9

    def test_a_reanswered_attention_check_does_not_shrink_the_count(self, study_dir):
        """Forgiveness was a count subtracted from the raw failures, so a
        forgiven failure re-answered as a pass let five failures through
        where three should block."""
        import os as _os
        items = [{"id": f"a{i}", "text": "pick Sincere", "expected_answer": RIGHT}
                 for i in range(1, 7)]
        with open(_os.path.join(study_dir, "attn.json"), "w", encoding="utf-8") as fh:
            json.dump(items, fh)
        config = make_config(study_dir)
        config["attention_checks"] = {"enabled": True, "items_file": "attn.json",
                                      "frequency": 3,
                                      "failure_handling": {"warn_threshold": 99,
                                                           "block_threshold": 3}}
        qc = QualityControlManager(config, study_dir)
        for item in ("a1", "a2", "a3"):
            qc.validate_attention_response("pat", item, WRONG)
        assert qc.is_user_blocked("pat")
        qc.unblock("pat")
        assert qc.is_user_blocked("pat") is False
        qc.validate_attention_response("pat", "a1", RIGHT)   # a forgiven check again
        qc.validate_attention_response("pat", "a4", WRONG)
        qc.validate_attention_response("pat", "a5", WRONG)
        assert qc.is_user_blocked("pat") is False
        qc.validate_attention_response("pat", "a6", WRONG)   # the third new failure
        assert qc.is_user_blocked("pat") is True

    def test_the_window_survives_a_restart(self, study_dir):
        config = make_config(study_dir, on_below_threshold="block",
                             min_threshold=0.9, evaluation_count=2)
        qc = QualityControlManager(config, study_dir)
        answer(qc, "pat", [WRONG, WRONG])
        qc.unblock("pat")
        again = QualityControlManager(config, study_dir)
        assert again.is_user_blocked("pat") is False
        again.validate_gold_response("pat", "g3", WRONG)
        assert again.validate_gold_response("pat", "g4", WRONG)["blocked"] is True


class TestStoredTimestamps:
    def _edit_results(self, study_dir, fn):
        path = os.path.join(study_dir, "annotation_output", "quality_control_results.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        fn(data)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)

    def test_an_offset_timestamp_compares(self, study_dir):
        """A hand-edited '+00:00' or 'Z' raised TypeError comparing with
        the naive times Potato writes."""
        config = make_config(study_dir, on_below_threshold="block",
                             min_threshold=0.9, evaluation_count=2)
        qc = QualityControlManager(config, study_dir)
        answer(qc, "pat", [WRONG, WRONG])
        qc.unblock("pat")

        def to_utc(data):
            for record in data["gold_results"]["pat"]:
                record["timestamp"] = "2001-01-01T00:00:00Z"
        self._edit_results(study_dir, to_utc)
        again = QualityControlManager(config, study_dir)
        again.validate_gold_response("pat", "g3", WRONG)
        assert again.validate_gold_response("pat", "g4", WRONG)["blocked"] is True

    def test_a_missing_timestamp_is_before_the_unblock(self, study_dir):
        """It was read as "now" on every load, so after a restart the
        pre-unblock wrong answers counted again."""
        config = make_config(study_dir, on_below_threshold="block",
                             min_threshold=0.9, evaluation_count=2)
        qc = QualityControlManager(config, study_dir)
        answer(qc, "pat", [WRONG, WRONG])
        qc.unblock("pat")

        def drop(data):
            for record in data["gold_results"]["pat"]:
                record.pop("timestamp", None)
        self._edit_results(study_dir, drop)
        again = QualityControlManager(config, study_dir)
        assert not again.validate_gold_response("pat", "g3", WRONG).get("blocked")
