"""
Compressed DICOM series (potato/media/volumes.py).

A series is written uncompressed, then recompressed file by file with the
transfer syntaxes a PACS sends: RLE Lossless (pydicom's own encoder), JPEG-LS
Lossless (pyjpegls), and JPEG Lossless Process 14 SV1 and JPEG 2000 Lossless
(GDCM). Each must read as the same volume as the uncompressed series.

A series whose decoder is missing, or whose pixels are damaged, must fail as
a VolumeError naming the transfer syntax (the route turns that into a 415
with the message), never as an unhandled exception (a bare 500).
"""

import shutil
from pathlib import Path

import numpy as np
import pytest

pydicom = pytest.importorskip("pydicom")
pytest.importorskip("nibabel")

from pydicom.uid import (JPEG2000Lossless, JPEGLosslessSV1, JPEGLSLossless,  # noqa: E402
                         RLELossless)

from potato.media import volumes as vol  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

ROWS, COLS, SLICES = 16, 20, 4


def write_series(folder: Path) -> Path:
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid
    folder.mkdir(parents=True, exist_ok=True)
    study, series, frame = generate_uid(), generate_uid(), generate_uid()
    rng = np.random.default_rng(5)
    for k in range(SLICES):
        meta = FileMetaDataset()
        meta.MediaStorageSOPClassUID = CTImageStorage
        meta.MediaStorageSOPInstanceUID = generate_uid()
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds = Dataset()
        ds.file_meta = meta
        ds.SOPClassUID, ds.SOPInstanceUID = CTImageStorage, meta.MediaStorageSOPInstanceUID
        ds.StudyInstanceUID, ds.SeriesInstanceUID, ds.FrameOfReferenceUID = study, series, frame
        ds.Modality = "CT"
        ds.PatientName, ds.PatientID = "Test^Compressed", "C-1"
        ds.PixelSpacing = ["0.7", "0.7"]
        ds.SliceThickness = "2"
        ds.ImageOrientationPatient = ["1", "0", "0", "0", "1", "0"]
        ds.ImagePositionPatient = ["-7", "-5.6", f"{k * 2.0:.1f}"]
        ds.InstanceNumber = k + 1
        ds.Rows, ds.Columns = ROWS, COLS
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated, ds.BitsStored, ds.HighBit = 16, 16, 15
        ds.PixelRepresentation = 0
        ds.RescaleIntercept, ds.RescaleSlope = "-1024", "1"
        ds.PixelData = rng.integers(0, 3000, size=(ROWS, COLS)).astype(np.uint16).tobytes()
        ds.save_as(folder / f"s{k:02d}.dcm", enforce_file_format=True)
    return folder


def _gdcm_recompress(path: Path, syntax) -> None:
    gdcm = pytest.importorskip("gdcm")
    target = {JPEGLosslessSV1: gdcm.TransferSyntax.JPEGLosslessProcess14_1,
              JPEG2000Lossless: gdcm.TransferSyntax.JPEG2000Lossless}[syntax]
    reader = gdcm.ImageReader()
    reader.SetFileName(str(path))
    assert reader.Read()
    change = gdcm.ImageChangeTransferSyntax()
    change.SetTransferSyntax(gdcm.TransferSyntax(target))
    change.SetInput(reader.GetImage())
    assert change.Change()
    writer = gdcm.ImageWriter()
    writer.SetFileName(str(path))
    writer.SetFile(reader.GetFile())
    writer.SetImage(change.GetOutput())
    assert writer.Write()


def recompress(source: Path, target: Path, syntax) -> Path:
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)
    for path in sorted(target.glob("*.dcm")):
        if syntax in (JPEGLosslessSV1, JPEG2000Lossless):
            _gdcm_recompress(path, syntax)
        else:
            ds = pydicom.dcmread(path)
            try:
                ds.compress(syntax)
            except RuntimeError as exc:           # its encoder is not installed
                pytest.skip(f"no encoder for {syntax.name}: {exc}")
            ds.save_as(path)
        assert pydicom.dcmread(path, stop_before_pixels=True).file_meta.TransferSyntaxUID \
            == syntax
    return target


@pytest.fixture(scope="module")
def folder():
    return Path(create_test_directory("volume_formats_dicom_compressed"))


@pytest.fixture(scope="module")
def plain(folder):
    return write_series(folder / "plain")


@pytest.mark.parametrize("syntax", [RLELossless, JPEGLSLossless, JPEGLosslessSV1,
                                    JPEG2000Lossless], ids=lambda uid: uid.keyword)
def test_compressed_series_read_as_the_uncompressed_one(folder, plain, syntax):
    compressed = recompress(plain, folder / syntax.keyword, syntax)
    expected = vol.read_volume(str(plain))
    found = vol.read_volume(str(compressed))
    assert np.array_equal(found.data, expected.data)
    assert np.allclose(found.affine, expected.affine)


def test_a_missing_decoder_names_the_syntax_and_the_install(folder, plain, monkeypatch):
    from pydicom.pixels import get_decoder
    compressed = recompress(plain, folder / "jpegll_nodecoder", JPEGLosslessSV1)
    # As on a clean install: no plugin can decode JPEG Lossless.
    monkeypatch.setattr(get_decoder(JPEGLosslessSV1), "_available", {})
    with pytest.raises(vol.VolumeError) as caught:
        vol.read_volume(str(compressed))
    message = str(caught.value)
    assert "JPEG Lossless" in message and str(JPEGLosslessSV1) in message
    assert "potato-annotation[volumes]" in message
    assert "no installed decoder" in message


def test_damaged_compressed_pixels_are_a_volume_error(folder, plain):
    compressed = recompress(plain, folder / "rle_damaged", RLELossless)
    victim = sorted(compressed.glob("*.dcm"))[1]
    ds = pydicom.dcmread(victim)
    # Keep the encapsulation, wreck the RLE segment inside it.
    from pydicom.encaps import encapsulate, generate_frames
    frame = next(generate_frames(ds.PixelData, number_of_frames=1))
    ds.PixelData = encapsulate([frame[:64] + b"\xff" * 8])
    ds.save_as(victim)
    with pytest.raises(vol.VolumeError) as caught:
        vol.read_volume(str(compressed))
    assert "RLE Lossless" in str(caught.value)
    assert victim.name in str(caught.value)
