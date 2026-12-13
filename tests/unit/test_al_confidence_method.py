"""active_learning.confidence_method at the top level was declared and
validated but read by nothing: only llm.confidence_method reached the LLM
cold start. And a misspelt llm.confidence_method passed validation and
fell back to verbalized silently."""

import pytest

from potato.active_learning_manager import parse_active_learning_config

SCHEMES = [{"name": "s", "annotation_type": "radio", "labels": ["a", "b"]}]


def _parse(al):
    return parse_active_learning_config({"active_learning": {"enabled": True, **al},
                                         "annotation_schemes": SCHEMES})


def test_the_top_level_method_reaches_the_llm():
    al = _parse({"confidence_method": "logprobs", "llm": {"enabled": True}})
    assert al.llm_config["confidence_method"] == "logprobs"


def test_the_nested_method_wins():
    al = _parse({"confidence_method": "logprobs",
                 "llm": {"enabled": True, "confidence_method": "consistency"}})
    assert al.llm_config["confidence_method"] == "consistency"


def test_a_misspelt_nested_method_is_refused():
    from potato.server_utils.config_module import (
        ConfigValidationError, validate_active_learning_config)
    with pytest.raises(ConfigValidationError, match="confidence_method"):
        validate_active_learning_config({"active_learning": {
            "enabled": True, "llm": {"enabled": True, "confidence_method": "logprob"}}})
