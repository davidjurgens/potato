"""display_logic on an instance_display field: an item field shown only once
annotations meet a rule (a per-item comprehension question after reading)."""

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_instance_display_config
from potato.server_utils.instance_display import InstanceDisplayRenderer

RULE = {"show_when": [{"schema": "reading", "operator": "not_empty"}]}


def _config(field_extra):
    return {
        "annotation_schemes": [{"annotation_type": "cursor_reveal", "name": "reading",
                                "description": "Read", "finish_button": True}],
        "instance_display": {"fields": [
            {"key": "question", "type": "text", "label": "Question", **field_extra}]},
    }


def test_the_gated_field_starts_hidden():
    html = InstanceDisplayRenderer(_config({"display_logic": RULE})).render(
        {"id": "r1", "question": "Was the vote held?"})
    start = html.index("display-field-gated")
    wrapper = html[html.rfind("<div", 0, start):html.index(">", start) + 1]
    assert "display-logic-hidden" in wrapper
    assert 'data-schema-name="display_field:question"' in wrapper
    assert 'data-display-logic-target="true"' in wrapper
    assert html.index("Was the vote held?</div>") > start


def test_an_ungated_field_is_not_wrapped():
    html = InstanceDisplayRenderer(_config({})).render({"id": "r1", "question": "Q"})
    assert "display-field-gated" not in html


def test_a_valid_rule_passes_validation():
    validate_instance_display_config(_config({"display_logic": RULE}))


@pytest.mark.parametrize("rule, message", [
    ({"show_when": [{"schema": "nope", "operator": "not_empty"}]}, "not an annotation scheme"),
    ({"show_when": []}, "show_when"),
    ("yes", "display_logic"),
])
def test_bad_rules_fail_at_boot(rule, message):
    with pytest.raises(ConfigValidationError, match=message):
        validate_instance_display_config(_config({"display_logic": rule}))


def test_a_scheme_named_like_the_gated_field_is_refused():
    config = _config({"display_logic": RULE})
    config["annotation_schemes"].append({"annotation_type": "radio", "name": "display_field:question",
                                         "description": "d", "labels": ["a", "b"]})
    with pytest.raises(ConfigValidationError, match="rename the scheme"):
        validate_instance_display_config(config)
