"""type: shape attributes -- a shape names its parent shape (image_annotation only)."""

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.iaa.attribute_agreement import attribute_agreement
from potato.server_utils.schemas.object_attributes import AttributeConfigError, normalize_attributes

LABELS = ["question", "step"]
PARENT = {"name": "parent", "type": "shape", "labels": ["step"], "parent_labels": ["question"],
          "contained": True, "ordered": True, "required": True}


def test_a_shape_attribute_normalizes_on_an_image_scheme():
    [definition] = normalize_attributes([PARENT], LABELS, "s", shape_refs=True)
    assert definition == {"name": "parent", "type": "shape", "required": True,
                          "parent_labels": ["question"], "contained": True, "ordered": True,
                          "labels": ["step"]}


def test_it_is_refused_where_objects_are_not_image_shapes():
    with pytest.raises(AttributeConfigError, match="image_annotation"):
        normalize_attributes([PARENT], LABELS, "s")


@pytest.mark.parametrize("change", [
    {"parent_labels": ["answer"]},
    {"parent_labels": []},
    {"contained": "yes"},
    {"default": "x"},
    {"show_if": {"attribute": "x", "equals": 1}},
])
def test_bad_shape_settings_are_refused(change):
    with pytest.raises(AttributeConfigError):
        normalize_attributes([dict(PARENT, **change)], LABELS, "s", shape_refs=True)


def test_shape_keys_on_another_type_are_refused():
    with pytest.raises(AttributeConfigError, match="only apply to a shape"):
        normalize_attributes([{"name": "n", "type": "number", "contained": True}], LABELS, "s",
                             shape_refs=True)


def test_config_validation_by_scheme_type():
    image = {"annotation_type": "image_annotation", "name": "layout", "description": "d",
             "tools": ["bbox"], "labels": LABELS, "attributes": [PARENT]}
    validate_single_annotation_scheme(image, "annotation_schemes[0]")
    span = {"annotation_type": "span", "name": "s", "description": "d", "labels": LABELS,
            "attributes": [PARENT]}
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(span, "annotation_schemes[0]")


def test_agreement_does_not_score_a_parent_reference():
    report = attribute_agreement({}, normalize_attributes([PARENT], LABELS, "s", shape_refs=True), 0.5)
    assert report["parent"]["level"] == "not scored"


def test_an_attribute_named_like_the_order_key_is_refused():
    with pytest.raises(AttributeConfigError, match="parent_order"):
        normalize_attributes([PARENT, {"name": "parent_order", "type": "number"}], LABELS, "s",
                             shape_refs=True)
