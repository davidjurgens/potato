"""
DICOM SEG as a starting mask (volume_masks.seg_masks / match_segments).

The source is the synthetic CT phantom from examples/image/ct-volume,
regenerated into a test directory. A SEG is written from known masks by
Potato's own SEG export (highdicom), then read back onto the series: every
segment must come back voxel for voxel, matched to the scheme's labels, and
a SEG that does not sit on the item's series must be refused with the reason.
"""

import importlib.util
import io
import shutil
from pathlib import Path

import numpy as np
import pytest

pydicom = pytest.importorskip("pydicom")
hd = pytest.importorskip("highdicom")
pytest.importorskip("nibabel")

from potato.media import volume_masks as vm  # noqa: E402
from potato.media import volumes as vol  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

GENERATOR = Path(__file__).resolve().parents[2] / "examples/image/ct-volume/generate_volume.py"


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("generate_volume_seg_import", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.HERE = Path(create_test_directory("dicom_seg_import"))
    shutil.rmtree(module.HERE / "media", ignore_errors=True)
    module.main()
    return module


@pytest.fixture(scope="module")
def dicom(gen):
    return vol.read_volume(str(gen.HERE / "media" / "phantom_dicom"))


@pytest.fixture(scope="module")
def truth(dicom):
    lesion = np.zeros(dicom.shape, bool)
    lesion[30:42, 20:31, 18:27] = True
    ring = np.zeros(dicom.shape, bool)
    ii, jj = np.mgrid[0:dicom.shape[0], 0:dicom.shape[1]]
    r = np.hypot(ii - 60, jj - 45)
    ring[:, :, 10:14] = ((r < 14) & (r > 6))[:, :, None]
    return {"Lesion": lesion, "Bone": ring}


def write_seg(volume, masks, path, labels=None):
    seg = vm.to_dicom_seg(labels or list(masks), masks, volume, annotator="ada")
    seg.save_as(str(path))
    return path


class TestReadBack:
    def test_segments_come_back_voxel_for_voxel(self, gen, dicom, truth):
        path = write_seg(dicom, truth, gen.HERE / "seg.dcm")
        segments = vm.seg_masks(str(path), dicom)
        assert [(s["number"], s["label"]) for s in segments] == [(1, "Lesion"), (2, "Bone")]
        for segment in segments:
            assert segment["mask"].shape == dicom.shape
            assert np.array_equal(segment["mask"], truth[segment["label"]])

    def test_a_multi_frame_source_lines_up_with_its_frames(self, gen, dicom, truth):
        datasets = [pydicom.dcmread(f)
                    for f in sorted((gen.HERE / "media" / "phantom_dicom").glob("*.dcm"))]
        image = hd.legacy.LegacyConvertedEnhancedCTImage(
            legacy_datasets=datasets, series_instance_uid=hd.UID(), series_number=7,
            sop_instance_uid=hd.UID(), instance_number=1)
        folder = gen.HERE / "enhanced"
        folder.mkdir(exist_ok=True)
        image.save_as(str(folder / "frames.dcm"))
        enhanced = vol.read_volume(str(folder))
        assert enhanced.dicom_frames != sorted(enhanced.dicom_frames)   # file order differs
        path = write_seg(enhanced, truth, gen.HERE / "seg_enhanced.dcm")
        for segment in vm.seg_masks(str(path), enhanced):
            assert np.array_equal(segment["mask"], truth[segment["label"]])


class TestMatching:
    def test_by_name_case_insensitive_then_unmatched(self, gen, dicom, truth):
        path = write_seg(dicom, truth, gen.HERE / "seg_match.dcm")
        segments = vm.seg_masks(str(path), dicom)
        found, unmatched = vm.match_segments(segments, ["lesion", "Liver"],
                                             {"lesion": 1, "Liver": 2})
        assert set(found) == {"lesion"}
        assert np.array_equal(found["lesion"], truth["Lesion"])
        # "Bone" names no label: not matched by its number either.
        assert unmatched == ["2: Bone"]

    def test_a_generic_segment_label_is_matched_by_number(self, dicom, truth):
        segments = [{"number": 3, "label": "Segment 3", "mask": truth["Lesion"]},
                    {"number": 7, "label": "", "mask": truth["Bone"]},
                    {"number": 9, "label": "9", "mask": truth["Bone"]}]
        found, unmatched = vm.match_segments(segments, ["Tumour", "Edema"],
                                             {"Tumour": 3, "Edema": 7})
        assert set(found) == {"Tumour", "Edema"}
        assert unmatched == ["9: 9"]


class TestRefusals:
    def test_a_seg_on_another_series_is_refused(self, gen, dicom, truth):
        path = write_seg(dicom, truth, gen.HERE / "seg_other.dcm")
        ds = pydicom.dcmread(str(path))
        ds.ReferencedSeriesSequence[0].SeriesInstanceUID = "1.2.3.4.5"
        ds.save_as(str(path))
        with pytest.raises(ValueError, match="references 1.2.3.4.5, not this item's series"):
            vm.seg_masks(str(path), dicom)

    def test_a_seg_on_another_frame_of_reference_is_refused(self, gen, dicom, truth):
        path = write_seg(dicom, truth, gen.HERE / "seg_frame.dcm")
        ds = pydicom.dcmread(str(path))
        ds.FrameOfReferenceUID = "1.2.3.4.6"
        ds.save_as(str(path))
        with pytest.raises(ValueError, match="frame of reference"):
            vm.seg_masks(str(path), dicom)

    def test_a_seg_with_other_rows_and_columns_is_refused(self, gen, dicom, truth):
        path = write_seg(dicom, truth, gen.HERE / "seg_grid.dcm")
        ds = pydicom.dcmread(str(path))
        ds.Rows = int(ds.Rows) + 1
        ds.save_as(str(path))
        with pytest.raises(ValueError, match="not on this series' grid"):
            vm.seg_masks(str(path), dicom)

    def test_a_seg_on_a_nifti_volume_is_refused(self, gen, dicom, truth):
        path = write_seg(dicom, truth, gen.HERE / "seg_nifti.dcm")
        nifti = vol.read_volume(str(gen.HERE / "media" / "phantom.nii.gz"))
        with pytest.raises(ValueError, match="not a DICOM series"):
            vm.seg_masks(str(path), nifti)

    def test_a_file_that_is_not_a_seg_is_refused(self, gen, dicom):
        with pytest.raises(ValueError, match="not a DICOM Segmentation"):
            vm.seg_masks(str(gen.HERE / "media" / "phantom_rtstruct.dcm"), dicom)


def test_a_seg_round_trips_through_bytes(dicom, truth):
    """The SEG export's bytes read back by a fresh pydicom read (no cached
    highdicom object)."""
    seg = vm.to_dicom_seg(["Lesion"], {"Lesion": truth["Lesion"]}, dicom)
    buffer = io.BytesIO()
    seg.save_as(buffer)
    folder = Path(create_test_directory("dicom_seg_import_bytes"))
    path = folder / "seg.dcm"
    path.write_bytes(buffer.getvalue())
    (segment,) = vm.seg_masks(str(path), dicom)
    assert np.array_equal(segment["mask"], truth["Lesion"])
