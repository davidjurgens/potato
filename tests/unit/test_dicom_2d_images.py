"""2D DICOM images (radiographs, mammograms) through the image transcoder.

image_annotation shows a .dcm through /media/proxy/<path>, which decodes it
with pydicom: modality values, MONOCHROME1 inverted, the file's own window
as the default, burned-in annotations refused, and no header in the output.
"""

import numpy as np
import pytest

pydicom = pytest.importorskip("pydicom")
PIL = pytest.importorskip("PIL")

from potato.media import images  # noqa: E402


def write_dicom(path, pixels, *, photometric="MONOCHROME2", window=None, burned=None,
                slope=1.0, intercept=0.0):
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.1"      # CR
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = Dataset()
    ds.file_meta = meta
    ds.SOPClassUID, ds.SOPInstanceUID = meta.MediaStorageSOPClassUID, meta.MediaStorageSOPInstanceUID
    ds.Modality, ds.PatientName = "CR", "Doe^Jane"
    frames = pixels.shape[0] if pixels.ndim == 3 else 1
    ds.Rows, ds.Columns = pixels.shape[-2:]
    if frames > 1:
        ds.NumberOfFrames = frames
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, photometric
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 12, 11, 0
    ds.RescaleSlope, ds.RescaleIntercept = slope, intercept
    if window:
        ds.WindowCenter, ds.WindowWidth = window
    if burned:
        ds.BurnedInAnnotation = burned
    ds.PixelData = pixels.astype(np.uint16).tobytes()
    ds.save_as(str(path), enforce_file_format=True)
    return path


def gradient(rows=40, cols=60):
    return np.tile(np.linspace(0, 4000, cols), (rows, 1))


def rendered(tmp_path, source, **kw):
    out = tmp_path / "out.webp"
    meta = images.transcode_image(str(source), str(out), **kw)
    from PIL import Image
    return np.asarray(Image.open(out).convert("L")).astype(int), meta, out


def test_dcm_is_transcoded():
    assert images.needs_transcode("chest.dcm")


def test_the_files_window_is_the_default(tmp_path):
    source = write_dicom(tmp_path / "a.dcm", gradient(), window=(1000, 1000))
    pixels, meta, _ = rendered(tmp_path, source)
    assert meta["window"]["min"] == 500 and meta["window"]["max"] == 1500
    # Left of 500 is black, right of 1500 white: the file's window, not a stretch.
    assert pixels[:, :5].max() == 0 and pixels[:, -5:].min() == 255


def test_monochrome1_is_inverted(tmp_path):
    plain, _, _ = rendered(tmp_path, write_dicom(tmp_path / "m2.dcm", gradient()))
    inverted, _, _ = rendered(tmp_path, write_dicom(tmp_path / "m1.dcm", gradient(),
                                                    photometric="MONOCHROME1"))
    assert plain[:, 0].mean() < 50 and inverted[:, 0].mean() > 200


def test_rescale_gives_modality_values(tmp_path):
    source = write_dicom(tmp_path / "r.dcm", gradient(), slope=2.0, intercept=-1000)
    info = images.describe_image(str(source))
    assert info["value_min"] == pytest.approx(-1000) and info["value_max"] == pytest.approx(7000)


def test_burned_in_annotation_is_refused(tmp_path):
    source = write_dicom(tmp_path / "b.dcm", gradient(), burned="YES")
    with pytest.raises(images.ImageTranscodeError, match="BurnedInAnnotation"):
        images.transcode_image(str(source), str(tmp_path / "b.webp"))


def test_a_frame_of_a_multi_frame_file(tmp_path):
    stack = np.stack([gradient() * 0, gradient() * 0 + 3000])
    source = write_dicom(tmp_path / "mf.dcm", stack, window=(1500, 3000))
    assert images.describe_image(str(source))["pages"] == 2
    first, _, _ = rendered(tmp_path, source, page=0)
    second, _, _ = rendered(tmp_path, source, page=1)
    assert first.mean() < second.mean()
    with pytest.raises(images.ImageTranscodeError, match="no frame 2"):
        images.transcode_image(str(source), str(tmp_path / "x.webp"), page=2)


def test_no_header_reaches_the_output(tmp_path):
    _, _, out = rendered(tmp_path, write_dicom(tmp_path / "h.dcm", gradient()))
    assert b"Doe" not in out.read_bytes()
