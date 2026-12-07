"""evaluators.pii_redaction and trace_ingestion.pii_redaction are checked at load.

A misspelled category masks nothing and says nothing, so it is an error.
"""

import pytest

from potato.server_utils.config_module import (
    ConfigValidationError, validate_pii_redaction_config, validate_unknown_keys,
)


@pytest.mark.parametrize("parent", ["evaluators", "trace_ingestion"])
def test_known_categories_pass(parent):
    validate_pii_redaction_config(
        {parent: {"pii_redaction": {"enabled": True, "categories": ["email", "phone"]}}})


@pytest.mark.parametrize("parent", ["evaluators", "trace_ingestion"])
def test_a_misspelled_category_is_an_error(parent):
    with pytest.raises(ConfigValidationError, match=r"unknown \['emails'\]"):
        validate_pii_redaction_config(
            {parent: {"pii_redaction": {"enabled": True, "categories": ["emails"]}}})


def test_enabled_must_be_a_boolean():
    with pytest.raises(ConfigValidationError, match="enabled must be true or false"):
        validate_pii_redaction_config({"evaluators": {"pii_redaction": {"enabled": "yes"}}})


def test_the_block_must_be_a_mapping():
    with pytest.raises(ConfigValidationError, match="must be a mapping"):
        validate_pii_redaction_config({"trace_ingestion": {"pii_redaction": True}})


def test_the_keys_are_known(caplog):
    config = {"evaluators": {"pii_redaction": {"enabled": True, "categories": ["email"]}},
              "trace_ingestion": {"enabled": True,
                                  "pii_redaction": {"enabled": True, "categories": ["email"]}}}
    with caplog.at_level("WARNING"):
        validate_unknown_keys(config)
    assert "pii_redaction" not in caplog.text and "evaluators" not in caplog.text


def test_ids_that_link_a_trace_are_kept_and_others_are_masked():
    from potato.labeling_engine.governance.redact import redact_value
    trace = {
        "id": "4111111111111111",
        "run_tree": [{"id": "5555555555554444", "parent_id": "4111111111111111"}],
        "conversation": [{"id": "4111111111111111", "run_id": "5555555555554444",
                          "text": "mail jane.doe@example.com"}],
        "user": {"id": "jane.doe@example.com"},
        "attributes": {"enduser.id": "555-123-4567", "span_id": "4111111111111111"},
    }
    masked, counts = redact_value(trace)
    assert masked["id"] == trace["id"]
    assert masked["run_tree"] == trace["run_tree"]
    assert masked["conversation"][0]["id"] == "4111111111111111"
    assert masked["conversation"][0]["run_id"] == "5555555555554444"
    assert masked["attributes"]["span_id"] == "4111111111111111"
    assert masked["conversation"][0]["text"] == "mail [EMAIL]"
    assert masked["user"]["id"] == "[EMAIL]"
    assert masked["attributes"]["enduser.id"] == "[PHONE]"
    assert counts == {"email": 2, "phone": 1}
