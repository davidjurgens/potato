"""span_units: config checks and the units handed to the page per item."""

import json

import pytest
from bs4 import BeautifulSoup

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.span_units import config_problem, item_units, mark_span_units

SCHEME = {"annotation_type": "span", "name": "props", "description": "d", "labels": ["salient"]}


@pytest.mark.parametrize("value", ["words", {"field": "clauses"}])
def test_good_values_validate(value):
    validate_single_annotation_scheme(dict(SCHEME, span_units=value), "annotation_schemes[0]")


@pytest.mark.parametrize("value", ["sentences", {"field": ""}, {"field": "c", "mode": "x"}, ["a"], 3])
def test_bad_values_are_refused(value):
    assert config_problem(value)
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(dict(SCHEME, span_units=value), "annotation_schemes[0]")


@pytest.mark.parametrize("raw, expected", [
    ([[0, 3], [4, 9]], [[0, 3], [4, 9]]),
    ([{"start": 0, "end": 3}], [[0, 3]]),
    (["The cat", "sat"], ["The cat", "sat"]),
    (json.dumps([[0, 3]]), [[0, 3]]),
])
def test_item_units_reads_the_field(raw, expected):
    assert item_units(dict(SCHEME, span_units={"field": "u"}), {"u": raw}) == expected


@pytest.mark.parametrize("raw", [None, [], [[3, 3]], [[0, 3], "cat"], [[-1, 2]], [[True, 2]], "nope"])
def test_unusable_units_give_none(raw):
    assert item_units(dict(SCHEME, span_units={"field": "u"}), {"u": raw}) is None


def test_the_form_gets_the_items_units_and_loses_stale_ones():
    config = {"annotation_schemes": [dict(SCHEME, span_units={"field": "u"})]}
    soup = BeautifulSoup('<form data-schema-name="props" data-span-units="[[0,1]]"></form>', "html.parser")
    mark_span_units(soup, config, {"u": [[0, 3]]})
    assert json.loads(soup.form["data-span-units"]) == [[0, 3]]
    mark_span_units(soup, config, {})
    assert not soup.form.has_attr("data-span-units")


def test_words_mode_needs_no_field():
    config = {"annotation_schemes": [dict(SCHEME, span_units="words")]}
    soup = BeautifulSoup('<form data-schema-name="props"></form>', "html.parser")
    mark_span_units(soup, config, {})
    assert soup.form["data-span-units"] == '"words"'


ITEM = {"id": "u1", "text": "The cat sat. The dog ran.", "units": [[0, 12], [13, 25]],
        "clauses": ["The cat sat.", "The dog ran."]}
CONFIG = {"item_properties": {"id_key": "id", "text_key": "text"},
          "annotation_schemes": [dict(SCHEME, span_units={"field": "units"})]}


@pytest.mark.parametrize("start, end, ok", [
    (0, 12, True), (0, 25, True), (13, 25, True),
    (4, 7, False), (0, 13, False),          # not on unit boundaries
    (5, 2, False), (-1, 3, False),          # reversed, negative
])
def test_saved_spans_must_fit_offset_units(start, end, ok):
    from potato.server_utils.span_units import save_problem
    entry = {"schema": "props", "name": "salient", "start": start, "end": end, "value": "salient"}
    assert (save_problem(CONFIG, ITEM, [entry]) is None) is ok


def test_a_deletion_and_string_units_are_not_checked():
    from potato.server_utils.span_units import save_problem
    entry = {"schema": "props", "name": "salient", "start": 4, "end": 7, "value": None}
    assert save_problem(CONFIG, ITEM, [entry]) is None
    config = dict(CONFIG, annotation_schemes=[dict(SCHEME, span_units={"field": "clauses"})])
    entry["value"] = "salient"
    assert save_problem(config, ITEM, [entry]) is None


def test_units_that_do_not_fit_the_text_are_logged(caplog):
    from potato.server_utils.span_units import resolved_units
    scheme = dict(SCHEME, span_units={"field": "units"})
    assert resolved_units(scheme, dict(ITEM, units=[[0, 99]]), CONFIG, warn=True) is None
    assert "ends past" in caplog.text
    scheme = dict(SCHEME, span_units={"field": "clauses"})
    assert resolved_units(scheme, dict(ITEM, clauses=["nope"]), CONFIG, warn=True) is None
    assert "not in the item's text" in caplog.text
