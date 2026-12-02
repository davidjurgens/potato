"""
error_span: earlier errors load as prelabels, and error_types is optional.

MQM re-annotation has raters correct an earlier annotation, which needs the
earlier errors on the page; Contrastive ESA marks spans by severity alone,
which the scheme refused because error_types was required.
"""

import json

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.prelabel_values import PRELABEL_TYPES, prelabel_values
from potato.server_utils.schemas.error_span import generate_error_span_layout

TYPED = {
    "annotation_type": "error_span", "name": "mqm", "description": "Mark errors",
    "error_types": [{"name": "Accuracy", "subtypes": ["Mistranslation", "Omission"]},
                    {"name": "Fluency"}],
}
UNTYPED = {"annotation_type": "error_span", "name": "esa", "description": "Mark errors"}
ITEM = {"id": "1", "text": "Le chat dort.", "mt": "The cat sleep on the mat."}
CONFIG = {"item_properties": {"id_key": "id", "text_key": "text"}}


def _errors(value):
    return json.loads(value)["errors"]


class TestUntyped:
    def test_the_validator_accepts_a_scheme_without_error_types(self):
        validate_single_annotation_scheme(dict(UNTYPED), "annotation_schemes[0]")

    def test_the_validator_still_refuses_a_malformed_type(self):
        with pytest.raises(ConfigValidationError):
            validate_single_annotation_scheme(
                dict(UNTYPED, error_types=["Accuracy"]), "annotation_schemes[0]")

    def test_the_popup_has_no_type_select_without_types(self):
        html, _ = generate_error_span_layout(dict(UNTYPED))
        assert "<select" not in html
        assert 'name="error-span-severity-esa"' in html

    def test_the_popup_keeps_the_type_select_with_types(self):
        html, _ = generate_error_span_layout(dict(TYPED))
        assert '<select id="mqm-popup-type"' in html

    def test_an_untyped_prior_error_is_stored_with_an_empty_type(self):
        value = prelabel_values(dict(UNTYPED, source_field="mt"),
                                [{"start": 8, "end": 13, "severity": "Major", "type": "Fluency"}],
                                ITEM, CONFIG)
        assert _errors(value["esa"]) == [{
            "start": 8, "end": 13, "text": "sleep", "type": "", "subtype": "",
            "severity": "Major", "prior": True}]


class TestPriorErrors:
    def test_error_span_is_a_prelabel_type(self):
        assert "error_span" in PRELABEL_TYPES

    def test_errors_are_placed_in_the_source_field_and_scored(self):
        value = prelabel_values(dict(TYPED, source_field="mt"), {"errors": [
            {"start": 8, "end": 13, "type": "Fluency", "severity": "Minor"},
            {"text": "on the mat", "type": "Accuracy::Mistranslation", "severity": "Major"},
        ]}, ITEM, CONFIG)
        stored = json.loads(value["mqm"])
        assert stored["score"] == 100 - 1 - 5
        assert [(e["text"], e["type"], e["subtype"], e["severity"]) for e in stored["errors"]] == [
            ("sleep", "Fluency", "", "Minor"),
            ("on the mat", "Accuracy", "Mistranslation", "Major")]
        assert all(e["prior"] is True for e in stored["errors"])

    def test_without_a_source_field_the_text_key_is_used(self):
        value = prelabel_values(dict(TYPED), [{"text": "chat", "type": "Fluency",
                                               "severity": "Minor"}], ITEM, CONFIG)
        assert _errors(value["mqm"])[0]["start"] == 3

    @pytest.mark.parametrize("error", [
        {"start": 8, "end": 13, "type": "Style", "severity": "Minor"},            # unknown type
        {"start": 8, "end": 13, "type": "Accuracy", "severity": "Minor"},         # needs a subtype
        {"start": 8, "end": 13, "type": "Accuracy::Addition", "severity": "Minor"},
        {"start": 8, "end": 13, "type": "Fluency", "severity": "Severe"},         # unknown severity
        {"start": 8, "end": 99, "type": "Fluency", "severity": "Minor"},          # past the end
        {"start": 9, "end": 9, "type": "Fluency", "severity": "Minor"},           # empty
        {"text": "dog", "type": "Fluency", "severity": "Minor"},                  # not in the text
        {"start": True, "end": 4, "type": "Fluency", "severity": "Minor"},
    ])
    def test_an_error_that_does_not_fit_is_left_out(self, error):
        assert prelabel_values(dict(TYPED, source_field="mt"), [error], ITEM, CONFIG) is None

    def test_of_two_overlapping_errors_the_more_severe_is_kept(self, caplog):
        value = prelabel_values(dict(TYPED, source_field="mt"), [
            {"start": 4, "end": 13, "type": "Fluency", "severity": "Minor"},
            {"start": 8, "end": 20, "type": "Fluency", "severity": "Major"},
            {"start": 21, "end": 24, "type": "Fluency", "severity": "Minor"},
        ], ITEM, CONFIG)
        assert [e["text"] for e in _errors(value["mqm"])] == ["sleep on the", "mat"]
        assert "'cat sleep' (Minor) overlaps" in caplog.text

    def test_offsets_are_converted_to_the_widgets_utf16_units(self):
        item = {"id": "2", "text": "\U0001F600 cat sleep"}
        value = prelabel_values(dict(TYPED), [{"start": 6, "end": 11, "type": "Fluency",
                                               "severity": "Minor"}], item, CONFIG)
        err = _errors(value["mqm"])[0]
        assert err["text"] == "sleep"
        # The emoji is one code point and two UTF-16 units.
        assert (err["start"], err["end"]) == (7, 12)
        assert item["text"].encode("utf-16-le")[2 * err["start"]:2 * err["end"]].decode(
            "utf-16-le") == "sleep"

    def test_a_json_string_payload_is_read(self):
        payload = json.dumps({"errors": [{"text": "cat", "type": "Fluency", "severity": "Minor"}],
                              "score": 99})
        value = prelabel_values(dict(TYPED, source_field="mt"), payload, ITEM, CONFIG)
        assert _errors(value["mqm"])[0]["text"] == "cat"


@pytest.mark.parametrize("change", [
    {"severities": []},
    {"severities": [{"name": "Minor"}]},
    {"error_types": [{"name": "Accuracy", "subtypes": "oops"}]},
    {"error_types": [{"name": "Accuracy"}, {"name": "Accuracy"}]},
    {"error_types": [{"name": "A::B"}]},
])
def test_malformed_types_and_severities_are_refused(change):
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(dict(TYPED, **change), "annotation_schemes[0]")
