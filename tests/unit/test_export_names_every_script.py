"""Every annotator and item keeps its own exported file, in any script.

Seven exporters cleaned user and item ids with a rule that kept only A-Z, a-z
and 0-9. Every Arabic, Russian or Chinese id came out as the same word
("item"), so annotators shared one file and the last one written was all that
was left, while the export listed every file and reported success.
"""

import csv
import json
import os

import numpy as np
import pytest

from potato.export.base import ExportContext
from potato.export.registry import export_registry

NAMES = {
    "latin": (["ann1", "ann2", "ann3"], ["rec1", "rec2"]),
    "arabic": (["علي", "زينب", "حسن"], ["تسجيل", "مقابلة"]),
    "russian": (["Иван", "Ольга", "Пётр"], ["запись", "беседа"]),
    "chinese": (["王伟", "李娜", "张敏"], ["录音", "访谈"]),
    # One letter apart, or apart only in a character that is replaced.
    "accents": (["Jürgen", "Jörgen", "Jrgen"], ["naïve", "nave"]),
    "separators": (["a b", "a_b", "a+b"], ["night/01", "night_01"]),
}


def _context(tmp_path, scheme, items, users, answer):
    """``answer(mark)`` is one record's fields; every record's mark differs."""
    annotations = [dict({"user_id": u, "instance_id": i, "labels": {}}, **answer(f"mark-{n}-"))
                   for n, (u, i) in enumerate((u, i) for u in users for i in items)]
    return ExportContext(config={"task_dir": str(tmp_path), "media_directory": "."},
                         annotations=annotations, items=items, schemas=[scheme],
                         output_dir=str(tmp_path))


def _stored(name, value):
    return {"labels": {name: {name: json.dumps(value)}}}


def _signals(tmp_path, users, ids):
    scheme = {"annotation_type": "interval_label", "name": "stage", "description": "d",
              "signal_field": "sig", "labels": ["W"]}
    return _context(tmp_path, scheme, {i: {"id": i} for i in ids}, users, lambda mark: _stored(
        "stage", {"intervals": [{"start": 0, "end": 1, "label": mark, "channel": None}],
                  "events": []}))


def _boxes(tmp_path, users, ids):
    scheme = {"annotation_type": "spectrogram_annotation", "name": "calls", "description": "d",
              "labels": ["call"]}
    return _context(tmp_path, scheme, {i: {"id": i, "recording": f"{i}.wav"} for i in ids}, users,
                    lambda mark: {"labels": {"calls": {"_data": json.dumps(
                        [{"start_s": 0, "end_s": 1, "low_hz": 100, "high_hz": 200,
                          "label": mark}])}}})


def _slides(tmp_path, users, ids):
    scheme = {"annotation_type": "image_annotation", "name": "regions", "description": "d",
              "tools": ["bbox"], "labels": ["call"]}
    items = {i: {"id": i, "image": f"{i}.svs", "image_width": 100, "image_height": 100} for i in ids}
    return _context(tmp_path, scheme, items, users, lambda mark: {"image_annotations": {"regions": [
        {"type": "bbox", "label": mark,
         "coordinates": {"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}}]}})


def _texts(tmp_path, users, ids):
    scheme = {"annotation_type": "interlinear_gloss", "name": "gloss", "description": "d"}
    return _context(tmp_path, scheme, {i: {"id": i} for i in ids}, users, lambda mark: _stored(
        "gloss", {"words": [{"word": "a", "morphemes": "a", "gloss": "A"}],
                  "translation": mark}))


@pytest.mark.parametrize("names", NAMES)
@pytest.mark.parametrize("fmt, build", [
    ("bids_events", _signals), ("edf_annotations", _signals), ("wfdb_atr", _signals),
    ("raven", _boxes), ("audacity_labels", _boxes),
    ("qupath_geojson", _slides), ("asap_xml", _slides),
    ("flextext", _texts), ("toolbox", _texts),
])
def test_every_answer_is_in_the_export(tmp_path, fmt, build, names):
    users, ids = NAMES[names]
    context = build(tmp_path, users, ids)
    exporter = export_registry.get(fmt)
    ok, why = exporter.can_export(context)
    if not ok:
        pytest.skip(why)
    result = exporter.export(context, str(tmp_path / "out"), {"fs": 250})
    assert result.success, result.errors
    paths = result.files_written
    assert len(set(paths)) == len(paths)
    written = b""
    for path in paths:
        with open(path, "rb") as f:
            written += f.read()
    missing = [r["user_id"] + " / " + r["instance_id"] for n, r in enumerate(context.annotations)
               if f"mark-{n}-".encode() not in written]
    assert not missing, f"overwritten by another annotator or item: {missing}"


@pytest.mark.parametrize("names", NAMES)
def test_every_annotators_volume_masks_are_in_the_export(tmp_path, names):
    nib = pytest.importorskip("nibabel")
    pytest.importorskip("pydicom")
    from potato.media.volume_masks import masks_from_volume
    users, ids = NAMES[names]
    shape = (4, 4, 4)
    nib.save(nib.Nifti1Image(np.zeros(shape, np.int16), np.eye(4)), str(tmp_path / "v.nii.gz"))
    scheme = {"annotation_type": "volume_annotation", "name": "mask", "description": "d",
              "source_field": "volume", "labels": ["Lesion"]}

    def answer(mark):
        # Record n paints n + 1 voxels.
        voxels = np.zeros(shape, bool)
        voxels.ravel()[:int(mark.split("-")[1]) + 1] = True
        return {"labels": {"mask": {"_data": json.dumps(
            {"shape": list(shape), "masks": {"Lesion": masks_from_volume(voxels)}})}}}

    context = _context(tmp_path, scheme, {i: {"id": i, "volume": "v.nii.gz"} for i in ids},
                       users, answer)
    result = export_registry.export("volume_nifti", context, str(tmp_path / "out"))
    assert result.success, result.errors
    masks = {p for p in result.files_written if p.endswith(".nii.gz")}
    sizes = sorted(int((np.asarray(nib.load(p).dataobj) > 0).sum()) for p in masks)
    assert sizes == [n + 1 for n in range(len(users) * len(ids))]


@pytest.mark.parametrize("names", NAMES)
@pytest.mark.parametrize("zarr_format", [2, 3])
def test_every_annotators_label_array_is_in_the_microscopy_export(tmp_path, names, zarr_format):
    zarr = pytest.importorskip("zarr")
    from tests.unit.test_microscopy import GEN
    users, ids = NAMES[names]
    GEN.write_zarr(str(tmp_path / "a.ome.zarr"), size=32, z_slices=1, chunk=32,
                   zarr_format=zarr_format, levels=1)
    # Every record gives cell 1 a class of its own, stored as the class number.
    count = len(users) * len(ids)
    scheme = {"annotation_type": "microscopy", "name": "cells", "description": "d",
              "image_key": "image", "tools": [], "cell_labels": [f"mark-{n}-" for n in range(count)]}
    context = _context(tmp_path, scheme, {i: {"id": i, "image": "a.ome.zarr"} for i in ids}, users,
                       lambda mark: _stored("cells", {
                           "image": {"width": 32, "height": 32}, "rois": [], "label_image": "cells",
                           "cells": [{"label_id": 1, "class": mark, "z": 0, "t": 0}]}))
    result = export_registry.export("microscopy", context, str(tmp_path / "out"))
    assert result.success, result.errors
    stores = {p for p in result.files_written if p.endswith(".ome.zarr")}
    assert len(stores) == len(ids), result.warnings
    classes = []
    for store in stores:
        labels = zarr.open_group(store=store, mode="r")["labels"]
        listed = (labels.attrs.get("ome") or labels.attrs)["labels"]
        classes += [int(np.asarray(labels[name]["0"][...]).max()) for name in listed]
    assert sorted(classes) == [n + 1 for n in range(count)]


@pytest.mark.parametrize("names", NAMES)
def test_every_items_matrices_are_in_the_cultural_domain_export(tmp_path, names):
    users, ids = NAMES[names]
    scheme = {"annotation_type": "card_sort", "name": "piles", "description": "d", "mode": "open",
              "items_field": "cards"}
    items = {i: {"id": i, "cards": [f"{n}a", f"{n}b"]} for n, i in enumerate(ids)}

    def answer(mark):
        n = int(mark.split("-")[1]) % len(ids)
        return _stored("piles", {"one": [f"{n}a"], "two": [f"{n}b"]})

    context = _context(tmp_path, scheme, items, users, answer)
    result = export_registry.export("cultural_domain", context, str(tmp_path / "out"))
    assert result.success, result.errors
    headers = []
    for path in result.files_written:
        if os.path.basename(path).startswith("pilesort_cooccurrence_"):
            with open(path, newline="", encoding="utf-8") as f:
                headers.append(next(csv.reader(f))[1:])
    assert sorted(headers) == [[f"{n}a", f"{n}b"] for n in range(len(ids))]


def test_plain_names_and_email_usernames_stay_readable(tmp_path):
    context = _signals(tmp_path, ["ann1", "a.b@lab.org", "علي"], ["rec1"])
    out = tmp_path / "out"
    result = export_registry.export("bids_events", context, str(out))
    assert {os.path.relpath(p, out) for p in result.files_written} == {
        "events.json", os.path.join("ann1", "rec1_events.tsv"),
        os.path.join("a.b@lab.org", "rec1_events.tsv"), os.path.join("علي", "rec1_events.tsv")}
