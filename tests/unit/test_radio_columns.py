"""radio display_config.num_columns: the options in a grid, as multiselect has.

A 16-label radio (haptic material classes) could only be one column or one
long wrapping row.
"""

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.radio import generate_radio_layout
from potato.server_utils.schemas.registry import schema_registry

LABELS = [f"material {i}" for i in range(16)]


def _scheme(**extra):
    return dict({"annotation_type": "radio", "name": "material", "description": "Material",
                 "labels": LABELS}, **extra)


def test_columns_set_the_grid():
    html, _ = generate_radio_layout(_scheme(display_config={"num_columns": 4}))
    assert 'class="shadcn-radio-options columns" style="--radio-columns: 4"' in html
    assert all(f'value="{label}"' in html for label in LABELS)


@pytest.mark.parametrize("extra", [{}, {"display_config": {"num_columns": 1}},
                                   {"display_config": {}}])
def test_one_column_is_the_plain_list(extra):
    html, _ = generate_radio_layout(_scheme(**extra))
    assert "--radio-columns" not in html and "columns" not in html.split("shadcn-radio-options")[1][:12]


def test_display_config_is_declared_for_radio():
    assert "display_config" in schema_registry.get("radio").optional_fields


@pytest.mark.parametrize("display, ok", [
    ({"num_columns": 4}, True), ({"num_columns": 1}, True), ({}, True),
    ({"num_columns": 0}, False), ({"num_columns": 13}, False), ({"num_columns": "4"}, False),
    ({"num_columns": True}, False), ("4", False),
])
def test_config_checks(display, ok):
    scheme = _scheme(display_config=display)
    if ok:
        validate_single_annotation_scheme(scheme, "annotation_schemes[0]")
    else:
        with pytest.raises(ConfigValidationError):
            validate_single_annotation_scheme(scheme, "annotation_schemes[0]")


def test_horizontal_and_columns_together_are_refused():
    with pytest.raises(ConfigValidationError, match="set one of them"):
        validate_single_annotation_scheme(
            _scheme(horizontal=True, display_config={"num_columns": 4}), "annotation_schemes[0]")
