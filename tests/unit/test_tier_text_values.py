"""tiered_annotation tiers with value_type: text."""

import pytest

from potato.server_utils.schemas import tiered_annotation as ta


def _tiers(**tier):
    return ta._process_tiers([dict({"name": "gloss"}, **tier)])


def test_a_text_tier_without_labels_gets_one_named_after_it():
    [tier] = _tiers(value_type="text", suggestions=["HOUSE", 3])
    assert tier["value_type"] == "text"
    assert [label["name"] for label in tier["labels"]] == ["gloss"]
    assert tier["suggestions"] == ["HOUSE", "3"]
    assert tier["suggestions_only"] is False


def test_a_label_tier_is_unchanged():
    [tier] = _tiers(labels=["A", "B"])
    assert tier["value_type"] == "label"
    assert [label["name"] for label in tier["labels"]] == ["A", "B"]


@pytest.mark.parametrize("tier", [
    {"value_type": "number"},
    {"suggestions": ["a"]},                                    # needs value_type: text
    {"value_type": "text", "suggestions": "abc"},
    {"value_type": "text", "suggestions_only": True},          # nothing to choose from
    {"value_type": "text", "suggestions": ["a"], "suggestions_only": "yes"},
])
def test_bad_settings_are_refused(tier):
    with pytest.raises(ValueError):
        _tiers(**tier)


def test_potato_validate_reports_a_bad_value_type():
    from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
    scheme = {"annotation_type": "tiered_annotation", "name": "t", "description": "d",
              "source_field": "audio", "tiers": [{"name": "gloss", "value_type": "number"}]}
    with pytest.raises(ConfigValidationError, match="value_type"):
        validate_single_annotation_scheme(scheme, "annotation_schemes[0]")


@pytest.mark.parametrize("value, ok", [
    ("HOUSE", True), ("CAT", False), (12345, False), (["a"], False), ("x\x01y", False),
    ("a" * 10001, False),
])
def test_saved_values_are_checked(value, ok):
    import json
    scheme = {"tiers": [{"name": "gloss", "value_type": "text", "suggestions": ["HOUSE"],
                         "suggestions_only": ok or value != "HOUSE"},
                        {"name": "free", "value_type": "text"}]}
    tier = "gloss" if isinstance(value, str) and value in ("HOUSE", "CAT") else "free"
    blob = json.dumps({"annotations": {tier: [{"id": "a", "value": value}]}})
    assert (ta.answer_problem(scheme, blob) is None) is ok


def test_exports_survive_odd_values():
    from potato.export.tier_text import annotation_text
    assert annotation_text({"value": 12345}, {"value_type": "text"}) == "12345"
    assert annotation_text({"value": "x\x01y"}, {}) == "xy"
    assert annotation_text({"label": "gloss", "value": ""}, {"value_type": "text"}) == ""
    assert annotation_text({"label": "H*"}, {}) == "H*"


class TestSymbolicAssociation:
    SCHEME = {"tiers": [{"name": "gloss"},
                        {"name": "ham", "tier_type": "dependent", "parent_tier": "gloss",
                         "constraint_type": "symbolic_association", "value_type": "text"}]}
    PARENT = {"id": "g1", "start_time": 500, "end_time": 1200, "label": "gloss"}

    def _check(self, children):
        import json
        return ta.answer_problem(self.SCHEME, json.dumps(
            {"annotations": {"gloss": [self.PARENT], "ham": children}}))

    def test_one_child_on_the_parents_span_is_stored(self):
        assert self._check([{"id": "h1", "parent_id": "g1", "start_time": 500, "end_time": 1200}]) is None

    def test_a_second_child_is_refused(self):
        child = {"parent_id": "g1", "start_time": 500, "end_time": 1200}
        assert "allows one" in self._check([dict(child, id="h1"), dict(child, id="h2")])

    def test_a_child_off_the_parents_span_is_refused(self):
        assert "time span" in self._check([{"id": "h1", "parent_id": "g1", "start_time": 600, "end_time": 700}])

    def test_a_child_without_its_parent_is_refused(self):
        assert self._check([{"id": "h1", "parent_id": "nope", "start_time": 500, "end_time": 1200}])
