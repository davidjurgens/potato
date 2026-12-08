"""Boundary and detection agreement for volume masks, against cases whose
answers can be worked out by hand."""

import json

import numpy as np
import pytest

pytest.importorskip("scipy")

from potato.media.volume_masks import masks_from_volume  # noqa: E402
from potato.media.volume_metrics import detection_f1, surface_metrics  # noqa: E402

SHAPE = (40, 40, 40)


def cube(x0, y0=10, z0=10, size=10):
    m = np.zeros(SHAPE, bool)
    m[x0:x0 + size, y0:y0 + size, z0:z0 + size] = True
    return m


def test_identical_masks_agree_exactly():
    out = surface_metrics(cube(10), cube(10), (1, 1, 1))
    assert out["hd95_mm"] == 0 and out["assd_mm"] == 0 and out["nsd"] == 1
    assert out["volume_difference_mm3"] == 0


def test_a_shift_of_two_voxels_is_two_millimetres():
    out = surface_metrics(cube(10), cube(12), (1, 1, 1))
    assert out["hd95_mm"] == pytest.approx(2.0)
    assert 0 < out["assd_mm"] < 2
    assert out["nsd"] == 1.0                                    # all within 2 mm
    assert surface_metrics(cube(10), cube(12), (1, 1, 1), tolerance_mm=0.5)["nsd"] < 1


def test_spacing_turns_voxels_into_millimetres():
    """The same two-voxel shift along an axis whose voxels are 3 mm is 6 mm."""
    a, b = cube(10), cube(10)
    a = np.moveaxis(a, 0, 2)
    b = np.moveaxis(cube(12), 0, 2)                             # shifted along k
    out = surface_metrics(a, b, (1, 1, 3))
    assert out["hd95_mm"] == pytest.approx(6.0)
    assert out["volume_difference_mm3"] == 0


def test_volume_difference_is_relative_to_the_mean():
    out = surface_metrics(cube(10, size=10), cube(10, size=5), (1, 1, 1))
    assert out["volume_difference_mm3"] == 875
    assert out["volume_difference_relative"] == pytest.approx(875 / 562.5, abs=1e-4)


def test_empty_masks():
    empty = np.zeros(SHAPE, bool)
    assert surface_metrics(empty, empty, (1, 1, 1)) is None
    one = surface_metrics(cube(10), empty, (1, 1, 1))
    assert one["one_side_empty"] and one["hd95_mm"] is None and one["nsd"] == 0
    assert detection_f1(empty, empty) is None


def test_detection_counts_components():
    a = cube(2, size=5) | cube(30, size=5)                      # two lesions
    b = cube(3, size=5)                                         # finds one of them
    out = detection_f1(a, b)
    assert (out["components_a"], out["matched_a"]) == (2, 1)
    assert (out["components_b"], out["matched_b"]) == (1, 1)
    assert out["f1"] == pytest.approx(2 * 1 * 0.5 / 1.5, abs=1e-4)


def test_the_volume_report_carries_the_new_measures():
    from potato.server_utils.iaa.volume_agreement import volume_report
    scheme = {"name": "seg", "labels": ["Lesion"], "nsd_tolerance_mm": 1.0}

    def answer(mask, spacing=(1.0, 1.0, 2.0)):
        return json.dumps({"shape": list(SHAPE), "spacing": list(spacing),
                           "masks": {"Lesion": masks_from_volume(mask)}})

    rows = {"i1": {"a": answer(cube(10)), "b": answer(cube(12))}}
    report = volume_report(rows, scheme)
    assert report["hd95_mm_by_label"]["Lesion"] == pytest.approx(2.0)
    assert report["nsd_tolerance"] == 1.0 and report["nsd_by_label"]["Lesion"] < 1
    assert report["detection_f1_by_label"]["Lesion"] == 1.0
    assert "note" not in report

    rows = {"i1": {u: json.dumps({"shape": list(SHAPE), "masks": {
        "Lesion": masks_from_volume(cube(10))}}) for u in ("a", "b")}}
    report = volume_report(rows, scheme)
    assert "hd95_voxels_by_label" in report and "in voxels" in report["note"]


def test_staple_appears_as_rows_the_admin_table_can_show():
    from potato.server_utils.iaa.volume_agreement import volume_report
    from potato.server_utils.iaa.presentation import flatten
    rows = {"i1": {u: json.dumps({"shape": list(SHAPE), "spacing": [1, 1, 1],
                                  "masks": {"Lesion": masks_from_volume(cube(x))}})
                   for u, x in (("a", 10), ("b", 10), ("c", 12))}}
    report = volume_report(rows, {"name": "seg", "labels": ["Lesion"]})
    names = [row["name"] for row in flatten(report)]
    assert "staple_by_annotator.Lesion / c" in names
    assert "hd95_mm_by_label.Lesion" in names
