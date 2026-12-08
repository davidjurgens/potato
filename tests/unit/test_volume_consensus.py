"""Consensus starting masks for volume adjudication."""

import numpy as np
import pytest

from potato.media.volume_consensus import consensus_masks
from potato.media.volume_masks import masks_from_volume

SHAPE = (20, 20, 10)


def cube(x0, size=6):
    m = np.zeros(SHAPE, bool)
    m[x0:x0 + size, 5:11, 2:8] = True
    return m


def answer(mask):
    return {"masks": {"Lesion": masks_from_volume(mask)}}


def test_majority_keeps_what_more_than_half_painted():
    readers = [answer(cube(2)), answer(cube(3)), answer(cube(10))]
    out = consensus_masks(readers, SHAPE, ["Lesion", "Bone"], "majority")
    assert set(out) == {"Lesion"}
    assert np.array_equal(out["Lesion"], cube(2) & cube(3))


def test_staple_discounts_an_outlier():
    """Two readers agree, a third painted a far region: STAPLE keeps the
    agreed cube and drops the outlier's voxels."""
    readers = [answer(cube(2)), answer(cube(2)), answer(cube(12))]
    out = consensus_masks(readers, SHAPE, ["Lesion"], "staple")
    assert out["Lesion"][3, 7, 4] and not out["Lesion"][14, 7, 4]


def test_unknown_method_and_no_readers():
    with pytest.raises(ValueError):
        consensus_masks([answer(cube(2))], SHAPE, ["Lesion"], "mean")
    assert consensus_masks([], SHAPE, ["Lesion"]) == {}


def test_an_impossible_shape_is_refused_before_allocating():
    from potato.media.volume_masks import check_shape, label_volume
    with pytest.raises(ValueError, match="outside what a volume can be"):
        check_shape([4000, 4000, 4000])
    with pytest.raises(ValueError):
        label_volume({"masks": {}}, [4000, 4000, 4000], "Lesion")
    with pytest.raises(ValueError):
        check_shape([10, 0, 5])


def test_staple_overlaps_go_to_the_higher_posterior(monkeypatch):
    """Readers whose labels never overlap: a voxel both labels' STAPLE runs
    pass keeps the label with the higher posterior."""
    from potato.media import volume_consensus as vc
    region = cube(2)
    a_post = np.where(region, 0.9, 0.0)
    b_post = np.where(region, 0.6, 0.0)
    calls = iter([(region.copy(), a_post), (region.copy(), b_post)])
    monkeypatch.setattr(vc, "_staple", lambda stack, union: next(calls))
    readers = [{"masks": {"A": masks_from_volume(region)}},
               {"masks": {"B": masks_from_volume(region)}},
               {"masks": {"A": masks_from_volume(region)}}]
    out = vc.consensus_masks(readers, SHAPE, ["A", "B"], "staple")
    assert set(out) == {"A"}

    # Readers who overlapped on purpose keep the overlap.
    calls = iter([(region.copy(), a_post), (region.copy(), b_post)])
    both = {"masks": {"A": masks_from_volume(region), "B": masks_from_volume(region)}}
    out = vc.consensus_masks([both, both, both], SHAPE, ["A", "B"], "staple")
    assert set(out) == {"A", "B"}
