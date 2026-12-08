"""
Label maps for volume_annotation: label values, label tables (FreeSurfer LUT,
BIDS dseg.tsv), MGZ volumes, label-map prefill, and exports that keep values.

Uses the synthetic CT phantom from examples/image/ct-volume, whose label map
(phantom_labels.mgz) holds lesion 3, bone 7 and body 9.
"""

import importlib.util
import json
import os
from pathlib import Path

import numpy as np
import pytest

nib = pytest.importorskip("nibabel")
pytest.importorskip("pydicom")

from potato.media import label_luts as luts  # noqa: E402
from potato.media import volume_masks as vm  # noqa: E402
from potato.media import volumes as vol  # noqa: E402
from potato.server_utils.schemas import volume_annotation as va  # noqa: E402

GENERATOR = Path(__file__).resolve().parents[2] / "examples/image/ct-volume/generate_volume.py"


@pytest.fixture(scope="module")
def gen(tmp_path_factory):
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.HERE = tmp_path_factory.mktemp("phantom")
    module.main()
    return module


@pytest.fixture(scope="module")
def nifti(gen):
    return vol.read_volume(str(gen.HERE / "media" / "phantom.nii.gz"))


@pytest.fixture(scope="module")
def labels_mgz(gen):
    return vol.read_volume(str(gen.HERE / "media" / "phantom_labels.mgz"))


def _source_labels(gen):
    """The generator's label map, canonical, straight from nibabel."""
    image = nib.load(str(gen.HERE / "media" / "phantom_labels.mgz"))
    return np.asanyarray(nib.as_closest_canonical(image).dataobj).astype(np.int64)


class TestLabelValues:
    def test_without_values_label_n_is_n(self):
        assert va.label_values({"labels": ["A", "B", "C"]}) == {"A": 1, "B": 2, "C": 3}

    def test_a_label_without_a_value_takes_the_smallest_unused(self):
        values = va.label_values({"labels": [{"name": "A", "value": 2}, "B", "C"]})
        assert values == {"A": 2, "B": 1, "C": 3}

    @pytest.mark.parametrize("labels, fragment", [
        ([{"name": "A", "value": 5}, {"name": "B", "value": 5}], "unique"),
        ([{"name": "A", "value": 0}], "0 is background"),
        ([{"name": "A", "value": 70000}], "1 to 65535"),
        ([{"name": "A", "value": True}], "whole number"),
    ])
    def test_bad_values_are_refused(self, labels, fragment):
        with pytest.raises(ValueError, match=fragment):
            va._labels(labels)

    def test_a_parcellation_sized_list_is_allowed(self):
        labels = [{"name": f"r{n}", "value": 1000 + n} for n in range(300)]
        assert len(va._labels(labels)) == 300


class TestLabelTables:
    def test_freesurfer_lut(self, tmp_path):
        path = tmp_path / "FreeSurferColorLUT.txt"
        path.write_text("# comment\n0   Unknown  0 0 0 0\n17  Left-Hippocampus  220 216 20 0\n"
                        "1035 ctx-lh-insula 255 192 32 0  # trailing comment\n")
        assert luts.read_label_lut(str(path)) == [
            {"value": 17, "name": "Left-Hippocampus", "color": "#dcd814"},
            {"value": 1035, "name": "ctx-lh-insula", "color": "#ffc020"}]

    def test_bids_dseg(self, tmp_path):
        path = tmp_path / "dseg.tsv"
        path.write_text("index\tname\tabbreviation\tcolor\n0\tBackground\tBG\t#000000\n"
                        "1\tGray Matter\tGM\t#808080\n2\tWhite Matter\tWM\t\n")
        assert luts.read_label_lut(str(path)) == [
            {"value": 1, "name": "Gray Matter", "color": "#808080"},
            {"value": 2, "name": "White Matter", "color": None}]

    @pytest.mark.parametrize("text, fragment", [
        ("1 A 1 2 3 0\n1 B 1 2 3 0\n", "appears twice"),
        ("1 A 1 2 3 0\n2 A 1 2 3 0\n", "appears twice"),
        ("x A 1 2 3 0\n", "whole numbers"),
        ("0 Unknown 0 0 0 0\n", "holds no labels"),
        ("70000 Big 1 2 3 0\n", "outside"),
    ])
    def test_bad_tables_are_refused(self, tmp_path, text, fragment):
        path = tmp_path / "lut.txt"
        path.write_text(text)
        with pytest.raises(luts.LabelTableError, match=fragment):
            luts.read_label_lut(str(path))

    def test_the_schemes_own_labels_come_first_and_take_the_tables_values(self):
        table = [{"value": 3, "name": "Lesion", "color": "#111111"},
                 {"value": 7, "name": "Bone", "color": None},
                 {"value": 9, "name": "Body", "color": "#222222"}]
        merged = luts.merge_labels([{"name": "Bone", "color": "#abcdef"}], table, only=[3, 7])
        assert merged == [{"name": "Bone", "color": "#abcdef", "value": 7},
                          {"name": "Lesion", "value": 3, "color": "#111111"}]
        # Merging again over the merged list changes nothing (validate, then serve).
        assert luts.merge_labels(merged, table, only=[3, 7]) == merged
        with pytest.raises(luts.LabelTableError, match=r"\[12\]"):
            luts.merge_labels([], table, only=[3, 12])

    def test_the_example_config_expands_its_table(self):
        from potato.server_utils.config_module import normalize_config_before_validation
        import yaml
        path = "examples/image/ct-volume/config.yaml"
        config = yaml.safe_load(open(path))
        config = normalize_config_before_validation(config, os.path.dirname(os.path.abspath(path)))
        scheme = config["annotation_schemes"][0]
        assert va.label_values(scheme) == {"Lesion": 3, "Bone": 7}

    def test_a_table_outside_the_project_is_refused(self, tmp_path):
        from potato.server_utils.config_module import (ConfigSecurityError,
                                                       ConfigValidationError,
                                                       normalize_config_before_validation)
        outside = tmp_path / "lut.txt"
        outside.write_text("1 A 1 2 3 0\n")
        project = tmp_path / "project"
        project.mkdir()
        config = {"task_dir": ".", "annotation_schemes": [{
            "annotation_type": "volume_annotation", "name": "v", "description": "d",
            "labels": ["A"], "label_lut": "../lut.txt"}]}
        with pytest.raises((ConfigSecurityError, ConfigValidationError)):
            normalize_config_before_validation(config, str(project))


class TestMgz:
    def test_mgz_has_the_geometry_of_the_nifti_it_was_converted_from(self, nifti, tmp_path, gen):
        image = nib.load(str(gen.HERE / "media" / "phantom.nii.gz"))
        mgz = tmp_path / "phantom.mgz"
        nib.save(nib.MGHImage(np.asanyarray(image.dataobj).astype(np.float32), image.affine), mgz)
        from_mgz = vol.read_volume(str(mgz))
        assert from_mgz.shape == nifti.shape
        assert np.allclose(from_mgz.affine, nifti.affine)
        assert np.array_equal(from_mgz.data, nifti.data)

    def test_mgz_is_a_raw_medical_file(self, gen):
        assert vol.is_raw_medical_file(str(gen.HERE / "media" / "phantom_labels.mgz"))


class TestPrefill:
    VALUES = {"Lesion": 3, "Bone": 7}

    def test_masks_equal_the_label_map_voxel_for_voxel(self, nifti, labels_mgz, gen):
        masks, unmatched = vm.labelmap_masks(labels_mgz, nifti, self.VALUES)
        source = _source_labels(gen)
        assert set(masks) == {"Lesion", "Bone"}
        assert np.array_equal(masks["Lesion"], source == 3)
        assert np.array_equal(masks["Bone"], source == 7)
        assert unmatched == [9]
        # Through the stored RLE form and back.
        stored = {"masks": {name: vm.masks_from_volume(mask) for name, mask in masks.items()}}
        assert np.array_equal(vm.label_volume(stored, nifti.shape, "Lesion"), source == 3)

    def test_a_label_map_on_another_grid_is_refused_with_the_fix(self, nifti, tmp_path):
        small = tmp_path / "small.nii.gz"
        nib.save(nib.Nifti1Image(np.zeros((10, 10, 10), np.int16), np.eye(4)), small)
        with pytest.raises(ValueError, match="Resample the label map"):
            vm.labelmap_masks(vol.read_volume(str(small)), nifti, self.VALUES)

    def test_same_shape_but_shifted_is_refused(self, nifti, labels_mgz):
        shifted = vol.Volume(data=labels_mgz.data, affine=labels_mgz.affine.copy(),
                             spacing=labels_mgz.spacing, kind="nifti")
        shifted.affine[0, 3] += 2.0
        with pytest.raises(ValueError, match="2 mm apart"):
            vm.labelmap_masks(shifted, nifti, self.VALUES)


class TestExportValues:
    def test_labelmap_writes_values_and_widens_to_uint16(self):
        annotation = {"masks": {"A": vm.masks_from_volume(np.ones((2, 2, 1), bool))}}
        assert vm.labelmap(annotation, (2, 2, 1), ["A"]).dtype == np.uint8
        small = vm.labelmap(annotation, (2, 2, 1), ["A"], {"A": 200})
        big = vm.labelmap(annotation, (2, 2, 1), ["A"], {"A": 1035})
        assert small.dtype == np.uint8 and int(small.max()) == 200
        assert big.dtype == np.uint16 and int(big.max()) == 1035

    def test_nifti_round_trip_keeps_values_in_source_order(self, nifti, labels_mgz, gen, tmp_path):
        # Read with the map's own numbers, written with others.
        masks, _ = vm.labelmap_masks(labels_mgz, nifti, {"Lesion": 3, "Bone": 7})
        assert masks["Lesion"].any()
        annotation = {"masks": {n: vm.masks_from_volume(m) for n, m in masks.items()}}
        ijk = vm.labelmap(annotation, nifti.shape, ["Lesion", "Bone"], {"Lesion": 1035, "Bone": 7})
        path = tmp_path / "out.nii.gz"
        path.write_bytes(vm.to_nifti_bytes(ijk, nifti))
        written = nib.load(str(path))
        source = nib.load(str(gen.HERE / "media" / "phantom.nii.gz"))
        assert np.allclose(written.affine, source.affine)
        data = np.asanyarray(written.dataobj)
        assert data.dtype == np.uint16
        truth = np.asanyarray(nib.load(str(gen.HERE / "media" / "phantom_labels.mgz")).dataobj)
        assert np.array_equal(data == 1035, truth == 3)
        assert np.array_equal(data == 7, truth == 7)


class TestWindows:
    def test_non_ct_volumes_get_percentile_windows(self, nifti):
        names = [w["name"] for w in vol.windows(nifti)]
        assert names == ["Auto", "Narrow (5-95%)", "Wide (0.5-99.5%)"]
        narrow = vol.windows(nifti)[1]
        lo, hi = np.percentile(nifti.data, [5, 95])
        assert narrow["center"] == pytest.approx((lo + hi) / 2)

    def test_ct_keeps_its_fixed_windows_only(self, gen):
        ct = vol.read_volume(str(gen.HERE / "media" / "phantom_dicom"))
        names = [w["name"] for w in vol.windows(ct)]
        assert "Lung" in names and not any("%" in n for n in names)


class TestBidsExport:
    def _context(self, gen, tmp_path, records, scheme_extra=None, items=None):
        from potato.export.base import ExportContext
        scheme = {"annotation_type": "volume_annotation", "name": "seg",
                  "description": "d", "labels": [{"name": "Lesion", "value": 3}, "Bone"],
                  "source_field": "volume", **(scheme_extra or {})}
        config = {"task_dir": str(gen.HERE), "media_directory": str(gen.HERE / "media"),
                  "annotation_schemes": [scheme]}
        items = items or {"i1": {"id": "i1", "volume": "phantom.nii.gz", "subject": "01",
                                 "session": "pre"}}
        return ExportContext(config=config, annotations=records, items=items,
                             schemas=[scheme], output_dir=str(tmp_path))

    def _record(self, nifti, user="ann_1", item="i1"):
        lesion = np.zeros(nifti.shape, bool)
        lesion[40:44, 30:34, 20:22] = True
        return {"user_id": user, "instance_id": item,
                "labels": {"seg": {"masks": {"Lesion": vm.masks_from_volume(lesion)},
                                   "shape": list(nifti.shape)}}}

    def test_layout_table_and_sidecar(self, gen, nifti, tmp_path):
        from potato.export.volume_exporter import BidsDsegExporter
        context = self._context(gen, tmp_path, [self._record(nifti)],
                                {"bids_subject_field": "subject",
                                 "bids_session_field": "session"})
        result = BidsDsegExporter().export(context, str(tmp_path / "out"))
        assert result.success and [w for w in result.warnings
                                   if "remove it before sharing" not in w] == []
        folder = tmp_path / "out" / "sub-01" / "ses-pre" / "anat"
        stem = "sub-01_ses-pre_desc-rater1"
        assert (folder / f"{stem}_dseg.nii.gz").exists()
        assert (folder / f"{stem}_dseg.tsv").read_text().splitlines() == [
            "index\tname\tcolor", "3\tLesion\t#e6553a", "1\tBone\t#3a8ee6"]
        sidecar = json.loads((folder / f"{stem}_dseg.json").read_text())
        assert sidecar["Manual"] is True and sidecar["Sources"] == ["phantom.nii.gz"]
        description = json.loads((tmp_path / "out" / "dataset_description.json").read_text())
        assert description["DatasetType"] == "derivative"
        data = np.asanyarray(nib.load(str(folder / f"{stem}_dseg.nii.gz")).dataobj)
        assert set(np.unique(data)) == {0, 3}

    def test_user_ids_stay_out_of_the_file_names(self, gen, nifti, tmp_path):
        from potato.export.volume_exporter import BidsDsegExporter
        records = [self._record(nifti, "jane.doe@umich.edu"), self._record(nifti, "bob@x.org")]
        context = self._context(gen, tmp_path, records)
        result = BidsDsegExporter().export(context, str(tmp_path / "out"))
        paths = [str(p.relative_to(tmp_path / "out")) for p in (tmp_path / "out").rglob("*")]
        assert not any("jane" in p or "umich" in p or "bob" in p for p in paths)
        contents = b"".join(p.read_bytes() for p in (tmp_path / "out").rglob("*")
                            if p.is_file() and p.name != "raters.tsv")
        assert b"jane" not in contents and b"bob@" not in contents    # nor inside any file
        assert "sub-01/ses-pre/anat/sub-01_ses-pre_desc-rater2_dseg.nii.gz" not in paths
        assert "sub-i1/anat/sub-i1_desc-rater2_dseg.nii.gz" in paths     # jane sorts after bob
        assert (tmp_path / "out" / "raters.tsv").read_text().splitlines() == [
            "rater\tuser_id", "rater1\tbob@x.org", "rater2\tjane.doe@umich.edu"]
        assert any("remove it before sharing" in w for w in result.warnings)

    def test_without_fields_the_item_is_the_subject_and_clashes_are_renamed(self, gen, nifti,
                                                                            tmp_path):
        from potato.export.volume_exporter import BidsDsegExporter
        items = {"i_1": {"id": "i_1", "volume": "phantom.nii.gz"},
                 "i1": {"id": "i1", "volume": "phantom.nii.gz"}}
        records = [self._record(nifti, "a.b", "i_1"), self._record(nifti, "ab", "i_1"),
                   self._record(nifti, "ab", "i1")]
        context = self._context(gen, tmp_path, records, {"bids_desc": "user_id"}, items=items)
        result = BidsDsegExporter().export(context, str(tmp_path / "out"))
        anat = tmp_path / "out" / "sub-i1" / "anat"
        names = sorted(p.name for p in anat.glob("*_dseg.nii.gz"))
        assert names == ["sub-i1_desc-ab2_dseg.nii.gz", "sub-i1_desc-ab3_dseg.nii.gz",
                         "sub-i1_desc-ab_dseg.nii.gz"]
        assert len(result.warnings) == 2


def test_a_label_table_alone_gives_the_labels(tmp_path):
    """`labels` may be left out when `label_lut` supplies them (documented)."""
    from potato.server_utils.config_module import load_and_validate_config
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "dseg.tsv").write_text("index\tname\n4\tCSF\n")
    (tmp_path / "data" / "items.json").write_text('[{"id": "a", "volume": "x.nii.gz", "text": "a"}]')
    (tmp_path / "config.yaml").write_text(
        "annotation_task_name: t\ntask_dir: .\noutput_annotation_dir: out/\n"
        "data_files: [data/items.json]\nitem_properties: {id_key: id, text_key: text}\n"
        "user_config: {allow_all_users: true}\nannotation_schemes:\n"
        "  - {annotation_type: volume_annotation, name: seg, description: d,"
        " label_lut: data/dseg.tsv}\n")
    config = load_and_validate_config(str(tmp_path / "config.yaml"), str(tmp_path))
    assert va.label_values(config["annotation_schemes"][0]) == {"CSF": 4}


def test_a_volume_over_the_voxel_cap_is_refused_before_it_is_read(tmp_path, monkeypatch, gen):
    monkeypatch.setattr(vol, "MAX_VOXELS", 1000)
    with pytest.raises(vol.VolumeError, match="more than 1,000"):
        vol.read_volume(str(gen.HERE / "media" / "phantom.nii.gz"))
    with pytest.raises(vol.VolumeError, match="more than 1,000"):
        vol.read_volume(str(gen.HERE / "media" / "phantom_dicom"))


@pytest.mark.parametrize("options, fragment", [
    ({"labelmap_field": "aseg"}, "labelmap_field needs labels"),
    ({"labels": [{"name": "A", "value": 0}]}, "0 is background"),
    ({"sequences": [{"name": "T1"}]}, "needs a name and a field"),
])
def test_a_bad_volume_display_is_reported_by_validation(options, fragment):
    from potato.server_utils.config_module import ConfigValidationError, validate_instance_display_config
    with pytest.raises(ConfigValidationError, match=fragment):
        validate_instance_display_config({"instance_display": {"fields": [
            {"key": "scan", "type": "volume", "display_options": options}]}})
