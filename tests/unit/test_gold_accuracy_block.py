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
