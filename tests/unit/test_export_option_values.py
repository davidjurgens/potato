"""
`python -m potato.export --option key=value` handed every value to the
exporter as a string, and a non-empty string is true, so
`--option panoptic=false` switched COCO panoptic output on.
"""

import pytest

from potato.export.cli import option_value


@pytest.mark.parametrize("text,value", [
    ("true", True), ("True", True), ("TRUE", True),
    ("false", False), ("FALSE", False),
    ("yes", "yes"), ("no", "no"), ("off", "off"),
    ("1001", "1001"), ("0.9", "0.9"), ("pixels", "pixels"), ("", ""),
])
def test_only_true_and_false_are_typed(text, value):
    got = option_value(text)
    assert got == value and type(got) is type(value)


def test_false_turns_a_boolean_option_off():
    assert not option_value("false")


def test_a_numeric_annotator_still_selects_that_users_rows():
    """`annotator=1001` names a participant. Typed as an int it matched no
    record in the exporters' `str(user_id) != annotator` filter, and the
    export came out empty."""
    from types import SimpleNamespace
    from potato.export.camera_trap_exporter import records_by_item
    context = SimpleNamespace(annotations=[
        {"instance_id": "i1", "user_id": "1001"},
        {"instance_id": "i1", "user_id": "2002"},
    ])
    review = SimpleNamespace(answered=lambda record: True)
    grouped = records_by_item(context, review, option_value("1001"))
    assert [r["user_id"] for r in grouped["i1"]] == ["1001"]
