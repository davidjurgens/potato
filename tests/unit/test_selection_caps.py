"""
`max_selections` on multiselect and hierarchical_multiselect: the config
check, the markup the page reads, the save check behind /updateinstance, and
the MCP answer shape.
"""

from unittest.mock import patch

import pytest

from potato.mcp_server import answer_shapes
from potato.server_utils import selection_caps as SC
from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.registry import schema_registry

MULTI = {"annotation_type": "multiselect", "name": "topics", "description": "Topics",
         "labels": ["sports", "politics", "science", "arts"], "max_selections": 2}
HIER = {"annotation_type": "hierarchical_multiselect", "name": "codes", "description": "Codes",
        "taxonomy": {"Place": ["Paris, France", "Rome"], "Thing": ["Cup"]}, "max_selections": 2}


@pytest.fixture
def schemes():
    """The schemes the save check resolves names against."""
    with patch("potato.server_utils.schema_exclusivity._config",
               return_value={"annotation_schemes": [MULTI, HIER]}):
        yield


# ------------------------------------------------------------------ config --

@pytest.mark.parametrize("cap, message", [
    (0, "at least 1"),
    (-1, "at least 1"),
    (1.5, "whole number"),
    ("2", "whole number"),
    (True, "whole number"),
])
@pytest.mark.parametrize("base", [MULTI, HIER])
def test_a_cap_that_is_not_a_whole_number_of_at_least_one_is_refused(base, cap, message):
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme({**base, "max_selections": cap}, "annotation_schemes[0]")


@pytest.mark.parametrize("base", [MULTI, HIER])
def test_good_caps_pass(base):
    validate_single_annotation_scheme(dict(base), "annotation_schemes[0]")
    validate_single_annotation_scheme({**base, "max_selections": None}, "annotation_schemes[0]")


def test_a_cap_at_or_above_the_label_count_warns(caplog):
    validate_single_annotation_scheme({**MULTI, "max_selections": 4}, "annotation_schemes[0]")
    assert "never applies" in caplog.text


def test_max_selections_is_a_declared_multiselect_key():
    assert "max_selections" in schema_registry.get("multiselect").optional_fields


# ------------------------------------------------------------------ markup --

def test_the_form_carries_the_cap_and_a_hint():
    html, _ = schema_registry.generate(dict(MULTI))
    assert 'data-max-selections="2"' in html
    assert "Choose up to 2." in html


def test_no_cap_no_attribute():
    html, _ = schema_registry.generate({k: v for k, v in MULTI.items() if k != "max_selections"})
    assert "data-max-selections" not in html
    assert "shadcn-multiselect-cap" not in html


# ------------------------------------------------------------- save check --

def test_a_complete_set_over_the_cap_is_refused(schemes):
    message = SC.refusal_for_complete_sets(
        {"topics": {"sports": "sports", "politics": "politics", "science": "science"}})
    assert message and "at most 2" in message and "has 3" in message


def test_a_complete_set_at_the_cap_passes(schemes):
    assert SC.refusal_for_complete_sets({"topics": {"sports": "sports", "politics": "politics"}}) is None


def test_the_other_text_box_and_emptied_labels_are_not_selections(schemes):
    assert SC.refusal_for_complete_sets({"topics": {
        "sports": "sports", "politics": "politics", "science": "",
        "free_response": "chess"}}) is None


def test_the_legacy_one_label_save_counts_what_is_stored(schemes):
    stored = {"sports": "sports", "politics": "politics"}
    assert "at most 2" in SC.refusal_for_increment("topics", [("arts", "arts")], stored)
    # Unticking one and ticking another in the same request is within the cap.
    assert SC.refusal_for_increment("topics", [("sports", ""), ("arts", "arts")], stored) is None
    assert SC.refusal_for_increment("topics", [("sports", False)], stored) is None


def test_hierarchical_counts_its_joined_value_by_taxonomy_label(schemes):
    # "Paris, France" is one label, not two.
    assert SC.refusal_for_complete_sets(
        {"codes": {"selected_labels": "Paris, France,Rome"}}) is None
    assert "at most 2" in SC.refusal_for_complete_sets(
        {"codes": {"selected_labels": "Paris, France,Rome,Cup"}})


def test_an_uncapped_or_unknown_scheme_is_never_refused(schemes):
    assert SC.refusal_for_complete_sets({"nope": {str(i): "x" for i in range(9)}}) is None


def test_phase_page_bare_keys_name_no_scheme():
    """A consent page posts {"age_consent": "Yes"}; it must not reach the check."""
    assert SC.group_by_schema({"age_consent": "Yes"}) == {}


def test_split_known_matches_the_page():
    assert SC.split_known("Paris, France,Rome", ["Paris, France", "Rome"]) == ["Paris, France", "Rome"]
    assert SC.split_known("a, b", []) == ["a", "b"]


# --------------------------------------------------------------------- MCP --

def test_mcp_refuses_more_labels_than_the_cap():
    with pytest.raises(answer_shapes.AnswerError, match="at most 2"):
        answer_shapes.answer_to_payload(MULTI, ["sports", "politics", "arts"])


def test_mcp_counts_a_repeated_label_once():
    payload = answer_shapes.answer_to_payload(MULTI, ["sports", "sports", "arts"])
    assert payload == {"topics:::sports": "sports", "topics:::arts": "arts"}


def test_mcp_task_spec_reports_the_cap():
    spec = answer_shapes.scheme_spec(MULTI)
    assert spec["answer"]["max_selections"] == 2
    assert len(spec["answer"]["example"]) <= 2
    one = answer_shapes.scheme_spec({**MULTI, "max_selections": 1})
    assert one["answer"]["example"] == ["sports"]
