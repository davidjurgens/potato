"""Small fixes from the website doc audit (items 27-29, 35-37)."""

import pytest

from potato.server_utils.config_module import (
    ConfigValidationError, validate_active_learning_config)


def _training(tmp_path, criteria):
    (tmp_path / "t.json").write_text("[]")
    from potato.server_utils.config_module import validate_training_config
    validate_training_config({"training": {"enabled": True, "data_file": "t.json",
                                           "passing_criteria": criteria}},
                             str(tmp_path), str(tmp_path))


@pytest.mark.parametrize("value", ["3", True, 1.5, -2, None])
@pytest.mark.parametrize("key", ["max_mistakes", "max_mistakes_per_question"])
def test_a_mistake_limit_must_be_a_whole_number(tmp_path, key, value):
    """A string max_mistakes made every training page 500 (item 29)."""
    with pytest.raises(ConfigValidationError, match=key):
        _training(tmp_path, {key: value})


@pytest.mark.parametrize("value", [-1, 1, 5])
def test_valid_mistake_limits_pass(tmp_path, value):
    _training(tmp_path, {"max_mistakes": value, "max_mistakes_per_question": value})


def test_consistency_samples_is_a_known_positive_integer(caplog):
    """Forwarded to the LLM cold start but undeclared (item 35)."""
    import logging
    from potato.server_utils.config_module import validate_unknown_keys
    with caplog.at_level(logging.WARNING):
        validate_unknown_keys({"active_learning": {"consistency_samples": 5}})
    assert not [r for r in caplog.records if "nrecognized" in r.getMessage()]
    with pytest.raises(ConfigValidationError, match="consistency_samples"):
        validate_active_learning_config({"active_learning": {"enabled": True,
                                                             "consistency_samples": 0}})


def test_zero_means_no_mistake_limit(tmp_path):
    """0 is treated as no limit (should_fail_* test > 0), so it is accepted."""
    _training(tmp_path, {"max_mistakes": 0, "max_mistakes_per_question": 0})
