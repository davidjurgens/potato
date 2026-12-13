"""A block reached by moving past an attention check without answering it
sent no quality.attention_check_failed webhook; only a wrong answer did."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def test_a_skip_that_blocks_sends_the_webhook():
    from potato import routes
    qc = MagicMock()
    qc.record_skipped_attention_check.return_value = {"blocked": True, "message": "skipped"}
    emitter = MagicMock()
    state = SimpleNamespace(instance_id_to_trial={})
    with patch("potato.quality_control.get_quality_control_manager", return_value=qc), \
            patch.object(routes, "_reclaim_blocked_user_assignments") as reclaim, \
            patch("potato.webhooks.get_webhook_emitter", return_value=emitter):
        routes._grade_leaving_attention_check("ann", state, "check_1")
    reclaim.assert_called_once()
    event, payload = emitter.emit.call_args.args
    assert event == "quality.attention_check_failed"
    assert payload["data"]["user_id"] == "ann" and payload["data"]["instance_id"] == "check_1"
    assert payload["data"]["blocked"] is True


def test_a_skip_that_does_not_block_sends_nothing():
    from potato import routes
    qc = MagicMock()
    qc.record_skipped_attention_check.return_value = {"blocked": False}
    emitter = MagicMock()
    with patch("potato.quality_control.get_quality_control_manager", return_value=qc), \
            patch("potato.webhooks.get_webhook_emitter", return_value=emitter):
        routes._grade_leaving_attention_check("ann", SimpleNamespace(instance_id_to_trial={}),
                                              "check_1")
    emitter.emit.assert_not_called()
