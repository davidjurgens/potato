"""
RTSTRUCT export (volume_masks.to_rtstruct, export format ``dicom_rtstruct``),
read back by Potato's own RTSTRUCT importer (volume_masks.rtstruct_masks).

Tolerance. Each slice's mask is written as closed contours through the
centres of its edge voxels, one per region and one per hole, and the
importer fills a contour's interior and outline by voxel centre with the
even-odd rule. Masks made of smooth painted regions (spheres, rings with
holes, blurred random blobs) come back exactly, and the tests assert
equality for them. A mask of single-voxel noise, whose regions touch only
at corners, can trace contours that cross themselves; for those the tests
assert a Dice of at least 0.9.
"""

import json
import os
import shutil
from pathlib import Path

import numpy as np
import pytest

pydicom = pytest.importorskip("pydicom")
pytest.importorskip("nibabel")

from potato.export.base import ExportContext  # noqa: E402
from potato.export.volume_exporter import DicomRtstructExporter  # noqa: E402
from potato.media import volume_masks as vm  # noqa: E402
from potato.media import volumes as vol  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

ROWS, COLS, SLICES = 40, 48, 12


def write_series(folder: Path, orientation=(1, 0, 0, 0, 1, 0), spacing=(0.7, 0.9), gap=2.0):
    """A synthetic series; ``orientation`` is ImageOrientationPatient."""
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid
    folder.mkdir(parents=True, exist_ok=True)
    study, series, frame = generate_uid(), generate_uid(), generate_uid()
    row_dir, col_dir = np.array(orientation[:3], float), np.array(orientation[3:], float)
    normal = np.cross(row_dir, col_dir)
    rng = np.random.default_rng(11)
    for k in range(SLICES):
        meta = FileMetaDataset()
        meta.MediaStorageSOPClassUID = CTImageStorage
        meta.MediaStorageSOPInstanceUID = generate_uid()
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds = Dataset()
        ds.file_meta = meta
        ds.SOPClassUID, ds.SOPInstanceUID = CTImageStorage, meta.MediaStorageSOPInstanceUID
        ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.FrameOfReferenceUID = study, series, frame
        ds.PatientName, ds.PatientID = "TEST^RTSTRUCT", "FAKE-RT"
        ds.PatientBirthDate, ds.PatientSex = "", "O"
        ds.StudyDate, ds.StudyTime, ds.StudyID, ds.AccessionNumber = "20000101", "120000", "1", ""
        ds.ReferringPhysicianName = ""
        ds.Modality, ds.SeriesNumber, ds.InstanceNumber = "CT", 1, k + 1
        position = np.array([-12.0, 8.5, -20.0]) + normal * gap * k
        ds.ImagePositionPatient = [f"{v:.4f}" for v in position]
        ds.ImageOrientationPatient = [str(v) for v in orientation]
        ds.PixelSpacing = [str(spacing[0]), str(spacing[1])]
        ds.SliceThickness = str(gap)
        ds.Rows, ds.Columns = ROWS, COLS
        ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
        ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 1
        ds.RescaleIntercept, ds.RescaleSlope = 0, 1
        ds.PixelData = rng.integers(-100, 100, (ROWS, COLS)).astype(np.int16).tobytes()
        ds.save_as(folder / f"slice_{k:02d}.dcm", enforce_file_format=True)
    return folder


@pytest.fixture(scope="module")
def root():
    path = Path(create_test_directory("rtstruct_export_roundtrip"))
    shutil.rmtree(path / "media", ignore_errors=True)
    return path


@pytest.fixture(scope="module")
def axial(root):
    return vol.read_volume(str(write_series(root / "media" / "axial")))


@pytest.fixture(scope="module")
def sagittal(root):
    # Rows run anterior to posterior... columns head to foot: a sagittal stack.
    return vol.read_volume(str(write_series(root / "media" / "sagittal",
                                            orientation=(0, 1, 0, 0, 0, -1))))


def shapes(volume):
    ni, nj, nk = volume.shape
    i, j, k = np.mgrid[0:ni, 0:nj, 0:nk].astype(float)
    sphere = ((i - ni / 2) / 8) ** 2 + ((j - nj / 2) / 7) ** 2 + ((k - nk / 2) / 3) ** 2 <= 1
    r = np.hypot(i - ni * 0.3, j - nj * 0.4)
    # A ring with an island in its hole, on a few slices.
    ring = (((r < 9) & (r > 4)) | (r < 1.5)) & (k >= 2) & (k <= 4)
    return {"Lesion": sphere, "Ring": ring}


def roundtrip(volume, masks, folder: Path, name="rt.dcm"):
    ds = vm.to_rtstruct(list(masks), masks, volume, annotator="ada",
                        label_colors={"Lesion": "#ff0000"})
    path = folder / name
    ds.save_as(str(path))
    return pydicom.dcmread(str(path)), vm.rtstruct_masks(str(path), volume)


class TestRoundTrip:
    def test_axial_masks_come_back_exactly(self, root, axial):
        masks = shapes(axial)
        ds, back = roundtrip(axial, masks, root)
        assert set(back) == {"Lesion", "Ring"}
        for label, mask in masks.items():
            assert np.array_equal(back[label], mask), label

    def test_a_sagittal_series_contours_on_its_own_planes(self, root, sagittal):
        masks = shapes(sagittal)
        ds, back = roundtrip(sagittal, masks, root, "rt_sagittal.dcm")
        for label, mask in masks.items():
            assert np.array_equal(back[label], mask), label

    def test_blurred_random_blobs_come_back_exactly(self, root, axial):
        from scipy.ndimage import gaussian_filter
        rng = np.random.default_rng(4)
        field = gaussian_filter(rng.random(axial.shape), (2.5, 2.5, 0.8))
        blobs = field > np.quantile(field, 0.6)
        ds, back = roundtrip(axial, {"Blobs": blobs}, root, "rt_blobs.dcm")
        assert np.array_equal(back["Blobs"], blobs)

    def test_single_voxel_noise_keeps_a_high_dice(self, root, axial):
        rng = np.random.default_rng(9)
        noise = rng.random(axial.shape) > 0.55
        ds, back = roundtrip(axial, {"Noise": noise}, root, "rt_noise.dcm")
        assert vm.dice(back["Noise"], noise) >= 0.9

    def test_single_voxels_and_pairs_survive(self, root, axial):
        mask = np.zeros(axial.shape, bool)
        mask[5, 5, 3] = True
        mask[10, 10:12, 6] = True
        ds, back = roundtrip(axial, {"Dots": mask}, root, "rt_dots.dcm")
        assert np.array_equal(back["Dots"], mask)
        for contour in ds.ROIContourSequence[0].ContourSequence:
            assert int(contour.NumberOfContourPoints) >= 3


class TestStructure:
    def test_contours_reference_the_slices_they_lie_on(self, root, axial):
        masks = shapes(axial)
        ds, _back = roundtrip(axial, masks, root, "rt_refs.dcm")
        sources = {pydicom.dcmread(f).SOPInstanceUID: pydicom.dcmread(f)
                   for f in axial.dicom_files}
        assert ds.Modality == "RTSTRUCT"
        assert ds.SOPClassUID == vm.RTSTRUCT_SOP_CLASS
        first = next(iter(sources.values()))
        assert ds.StudyInstanceUID == first.StudyInstanceUID
        assert ds.PatientID == "FAKE-RT"
        assert ds.StructureSetDescription == "Annotator: ada"
        frame_ref = ds.ReferencedFrameOfReferenceSequence[0]
        assert frame_ref.FrameOfReferenceUID == first.FrameOfReferenceUID
        series_ref = frame_ref.RTReferencedStudySequence[0].RTReferencedSeriesSequence[0]
        assert series_ref.SeriesInstanceUID == first.SeriesInstanceUID
        assert {i.ReferencedSOPInstanceUID for i in series_ref.ContourImageSequence} \
            == set(sources)
        assert [r.ROIName for r in ds.StructureSetROISequence] == ["Lesion", "Ring"]
        assert list(ds.ROIContourSequence[0].ROIDisplayColor) == [255, 0, 0]
        for roi in ds.ROIContourSequence:
            for contour in roi.ContourSequence:
                uid = contour.ContourImageSequence[0].ReferencedSOPInstanceUID
                z = float(sources[uid].ImagePositionPatient[2])
                points = np.array(contour.ContourData, float).reshape(-1, 3)
                assert np.allclose(points[:, 2], z, atol=1e-3)
                assert contour.ContourGeometricType == "CLOSED_PLANAR"
                assert int(contour.NumberOfContourPoints) == len(points)

    def test_a_nifti_volume_is_refused(self, root, axial):
        import nibabel as nib
        path = root / "media" / "v.nii.gz"
        nib.save(nib.Nifti1Image(np.zeros((4, 4, 4), np.int16), np.eye(4)), str(path))
        with pytest.raises(ValueError, match="needs a DICOM source"):
            vm.to_rtstruct(["A"], {"A": np.ones((4, 4, 4), bool)}, vol.read_volume(str(path)))

    def test_no_voxels_is_refused(self, axial):
        with pytest.raises(ValueError, match="no label has any voxels"):
            vm.to_rtstruct(["A"], {"A": np.zeros(axial.shape, bool)}, axial)


def test_the_exporter_writes_one_file_per_annotator_and_item(root, axial):
    masks = shapes(axial)
    stored = {"shape": list(axial.shape),
              "masks": {name: vm.masks_from_volume(mask) for name, mask in masks.items()}}
    scheme = {"annotation_type": "volume_annotation", "name": "contours",
              "description": "Contour", "source_field": "volume",
              "labels": [{"name": "Lesion", "color": "#00ff00"}, {"name": "Ring"},
                         {"name": "Empty"}]}
    records = [{"instance_id": "case 1", "user_id": "ada",
                "labels": {"contours": {"_data": json.dumps(stored)}}},
               {"instance_id": "case 2", "user_id": "ada",
                "labels": {"contours": {"_data": json.dumps(stored)}}}]
    context = ExportContext(config={"task_dir": str(root), "media_directory": "media"},
                            annotations=records,
                            items={"case 1": {"id": "case 1", "volume": "axial"},
                                   "case 2": {"id": "case 2", "volume": "v.nii.gz"}},
                            schemas=[scheme], output_dir=str(root))
    out = root / "out"
    shutil.rmtree(out, ignore_errors=True)
    result = DicomRtstructExporter().export(context, str(out))
    assert result.success
    (path,) = result.files_written
    assert path.endswith(os.path.join("ada", "case_1_c60f415d__contours__rtstruct.dcm"))
    assert any("not DICOM series" in w and "case 2" in w for w in result.warnings)
    ds = pydicom.dcmread(path)
    assert list(ds.ROIContourSequence[0].ROIDisplayColor) == [0, 255, 0]
    back = vm.rtstruct_masks(path, axial)
    assert np.array_equal(back["Lesion"], masks["Lesion"])
    assert np.array_equal(back["Ring"], masks["Ring"])
