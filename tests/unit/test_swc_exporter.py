"""SWC export of skeletons traced in volume_annotation."""

import json
import os

import pytest

from potato.export.base import ExportContext
from potato.export.swc_exporter import SwcExporter, skeleton_to_swc
from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

SCHEME = {"annotation_type": "volume_annotation", "name": "trace", "description": "d",
          "labels": [{"name": "soma"}, {"name": "dendrite"}, {"name": "spine", "swc_type": 7}],
          "tools": ["navigate", "skeleton"]}
TYPES = {"soma": 1, "dendrite": 3, "spine": 7}


def _rows(text):
    return [line.split() for line in text.splitlines() if line and not line.startswith("#")]


def test_parents_come_before_children_and_coordinates_are_scaled():
    skeleton = {"spacing": [0.5, 0.5, 2.0], "nodes": [
        {"id": "c", "label": "dendrite", "position": [4, 4, 3], "radius": 1, "parent": "b"},
        {"id": "a", "label": "soma", "position": [0, 0, 0], "radius": 4, "parent": None},
        {"id": "b", "label": "dendrite", "position": [2, 2, 1], "radius": 1, "parent": "a"},
        {"id": "d", "label": "spine", "position": [2, 3, 1], "radius": 1, "parent": "b"},
    ]}
    text, count = skeleton_to_swc(skeleton, TYPES)
    rows = _rows(text)
    assert count == 4
    assert rows[0] == ["1", "1", "0.0000", "0.0000", "0.0000", "4.0000", "-1"]
    numbers = {}
    for n, t, x, y, z, r, p in rows:
        assert int(p) < int(n)                       # every parent first
        numbers[(float(x), float(y), float(z))] = int(n)
    assert (2.0, 2.0, 6.0) in numbers                # c: (4, 4, 3) * spacing
    assert {r[1] for r in rows} == {"1", "3", "7"}


def test_a_missing_parent_or_a_cycle_becomes_a_root():
    skeleton = {"nodes": [
        {"id": "x", "label": "dendrite", "position": [1, 1, 1], "parent": "gone"},
        {"id": "p", "label": "dendrite", "position": [2, 2, 2], "parent": "q"},
        {"id": "q", "label": "dendrite", "position": [3, 3, 3], "parent": "p"},
    ]}
    text, count = skeleton_to_swc(skeleton, TYPES)
    rows = _rows(text)
    assert count == 3
    assert sum(1 for r in rows if r[6] == "-1") == 2
    assert all(int(r[6]) < int(r[0]) for r in rows)


def test_the_exporter_writes_one_file_per_annotator_and_item():
    tmp = os.path.abspath(create_test_directory("swc_export"))
    try:
        value = json.dumps({"masks": {}, "shapes": [], "skeleton": {"spacing": [1, 1, 1], "nodes": [
            {"id": "a", "label": "soma", "position": [1, 2, 3], "radius": 2, "parent": None}]}})
        context = ExportContext(config={}, schemas=[SCHEME], output_dir=tmp,
                                items={"n1": {"volume": "vol.nii.gz"}},
                                annotations=[{"instance_id": "n1", "user_id": "ann",
                                              "labels": {"trace": {"_data": value}}}])
        assert SwcExporter().can_export(context)[0]
        result = SwcExporter().export(context, tmp)
        [path] = result.files_written
        assert path.endswith(os.path.join("ann", "n1__trace.swc"))
        with open(path) as f:
            text = f.read()
        assert "# Source volume: vol.nii.gz" in text
        assert _rows(text) == [["1", "1", "1.0000", "2.0000", "3.0000", "2.0000", "-1"]]
    finally:
        cleanup_test_directory(tmp)


def test_no_skeleton_tool_means_no_swc_export():
    scheme = dict(SCHEME, tools=["navigate", "brush"])
    context = ExportContext(config={}, schemas=[scheme], output_dir=".", items={}, annotations=[])
    assert not SwcExporter().can_export(context)[0]


def test_swc_type_is_checked():
    validate_single_annotation_scheme(dict(SCHEME), "annotation_schemes[0]")
    bad = dict(SCHEME, labels=[{"name": "soma", "swc_type": "one"}])
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(bad, "annotation_schemes[0]")


def test_bad_nodes_are_left_out_and_reported_not_fatal():
    problems = []
    skeleton = {"spacing": [1, 1, 1], "nodes": [
        {"id": "a", "label": "soma", "position": [0, 0, 0], "radius": "big", "parent": None},
        {"id": "b", "label": "dendrite", "position": ["x", 0, 0], "parent": "a"},
        {"id": "c", "label": "dendrite", "position": [1, 1, None], "parent": "a"},
        {"id": "d", "label": "dendrite", "position": [float("nan"), 1, 1], "parent": "a"},
        {"id": "e", "label": "dendrite", "position": [2, 2, 2], "radius": 0, "parent": "a"},
        {"id": "e", "label": "dendrite", "position": [3, 3, 3], "parent": "a"},
        {"id": "f", "label": "dendrite", "position": [4, 4, 4], "radius": -2, "parent": "a"},
        {"id": "g", "label": "dendrite", "position": [1e300, 4, 4], "parent": "a"},
    ]}
    text, count = skeleton_to_swc(skeleton, TYPES, problems=problems)
    rows = _rows(text)
    assert count == 3
    assert [r[5] for r in rows] == ["1.0000", "0.0000", "1.0000"]   # big -> 1, 0 kept, -2 -> 1
    assert len(problems) == 7
    assert "far outside" in problems[-1]


def test_users_whose_names_clean_alike_get_separate_files():
    tmp = os.path.abspath(create_test_directory("swc_export_names"))
    try:
        value = json.dumps({"skeleton": {"nodes": [
            {"id": "a", "label": "soma", "position": [1, 2, 3], "parent": None}]}})
        context = ExportContext(config={}, schemas=[SCHEME], output_dir=tmp, items={},
                                annotations=[{"instance_id": "n1", "user_id": user,
                                              "labels": {"trace": {"_data": value}}}
                                             for user in ("a b", "a_b")])
        result = SwcExporter().export(context, tmp)
        assert len(set(result.files_written)) == 2
    finally:
        cleanup_test_directory(tmp)


def test_swc_type_is_a_known_label_key(caplog):
    """validate --strict failed on every warning, and the documented key
    drew one: LABEL_FIELDS omitted it."""
    from potato.server_utils.config_module import _check_label_keys
    _check_label_keys(dict(SCHEME), "volume_annotation", "annotation_schemes[0]")
    assert caplog.text == ""
    _check_label_keys(dict(SCHEME, labels=[{"name": "soma", "swc_typ": 1}]),
                      "volume_annotation", "annotation_schemes[0]")
    assert "swc_typ" in caplog.text           # a misspelling still warns
