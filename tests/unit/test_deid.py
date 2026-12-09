"""``potato deid`` on the CT phantom: identifying tags gone at every depth,
UIDs replaced consistently (the RTSTRUCT still finds its images), pixels and
geometry untouched, burned-in images refused, and the key kept out."""

import importlib.util
import re
import json
from pathlib import Path

import numpy as np
import pytest

pydicom = pytest.importorskip("pydicom")
nib = pytest.importorskip("nibabel")

from potato.media import deid  # noqa: E402
from potato.media import volumes as vol  # noqa: E402

GENERATOR = Path(__file__).resolve().parents[2] / "examples/image/ct-volume/generate_volume.py"


@pytest.fixture(scope="module")
def raw(tmp_path_factory):
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = tmp_path_factory.mktemp("raw")
    gen.main()
    media = gen.HERE / "media"
    # One more patient whose image says it carries burned-in text, an
    # identifying value in a nested sequence, a private tag, and a stray file.
    ds = pydicom.dcmread(str(media / "phantom_dicom" / "slice_000.dcm"))
    ds.PatientID, ds.PatientName = "OTHER-77", "Other^Person"
    ds.BurnedInAnnotation = "YES"
    (media / "other").mkdir()
    ds.save_as(str(media / "other" / "x.dcm"))
    first = media / "phantom_dicom" / "slice_001.dcm"
    ds = pydicom.dcmread(str(first))
    from pydicom.dataset import Dataset
    from pydicom.sequence import Sequence
    old = Dataset()
    old.PatientName = "Old^Name"
    ds.OriginalAttributesSequence = Sequence([old])
    ds.add_new(0x00090010, "LO", "ACME private")
    ds.AdmissionID, ds.RequestingService = "ADM-555", "Cardiology Ward 9"
    ds.save_as(str(first))
    # Dates, names and free text a keyword list misses (the reviewer's probe),
    # planted in the RTSTRUCT the example ships.
    rt = pydicom.dcmread(str(media / "phantom_rtstruct.dcm"))
    rt.InstanceCreationDate, rt.StructureSetDate = "20240103", "20240102"
    rt.ReviewDate, rt.ReviewerName = "20240105", "Rev^Iew"
    rt.TimezoneOffsetFromUTC = "-0500"
    rt.StructureSetLabel = "JDoe RT"
    rt.StationAETitle, rt.ManufacturerModelName = "JANEPC", "Jane Doe model"
    approval = Dataset()
    approval.ReviewDate, approval.ReviewerName = "20240108", "Nested^Reviewer"
    rt.add_new(0x300E0001, "SQ", Sequence([approval]))      # an unlisted sequence
    rt.save_as(str(media / "phantom_rtstruct.dcm"))
    (media / "notes.txt").write_text("Phantom^Synthetic seen on 2026-01-01")
    image = nib.load(str(media / "phantom.nii.gz"))
    header = image.header.copy()
    header["descrip"] = b"Phantom Synthetic MRN 0001"
    nib.save(nib.Nifti1Image(image.dataobj, image.affine, header), str(media / "phantom.nii.gz"))
    return media


@pytest.fixture(scope="module")
def result(raw, tmp_path_factory):
    out = tmp_path_factory.mktemp("clean") / "out"
    key = out.parent / "key.csv"
    report = deid.deidentify_tree(str(raw), str(out), salt="s3cret", key=str(key))
    return out, report, key


def _all_bytes(out):
    return b"".join(p.read_bytes() for p in out.rglob("*") if p.is_file())


def test_names_ids_dates_and_private_tags_are_gone(result):
    out, report, _ = result
    blob = _all_bytes(out)
    for text in (b"Phantom^Synthetic", b"PHANTOM-0001", b"Potato Example Hospital", b"19700101",
                 b"20260101", b"Old^Name", b"ACME private", b"MRN 0001", b"ADM-555",
                 b"Cardiology Ward 9"):
        assert text not in blob, text
    ds = pydicom.dcmread(str(next(out.rglob("*.dcm"))))
    # Pseudonyms go in sorted order of patient ID: OTHER-77 (refused) is sub-001.
    assert ds.PatientName == "sub-002" and ds.PatientIdentityRemoved == "YES"
    assert "OriginalAttributesSequence" not in ds
    assert "DeidentificationMethodCodeSequence" not in ds     # no claim to the whole profile


def test_original_names_are_not_kept_in_paths(result):
    out, _, _ = result
    paths = [str(p.relative_to(out)) for p in out.rglob("*.dcm")]
    assert all(p.startswith("sub-002/") for p in paths)
    assert not any("phantom" in p or "slice_" in p or "rtstruct" in p for p in paths)


def test_the_volume_reads_back_the_same(result, raw):
    out, _, _ = result
    series = max((d for d in out.glob("sub-002/*") if d.is_dir()),
                 key=lambda d: len(list(d.glob("*.dcm"))))
    before = vol.read_volume(str(raw / "phantom_dicom"))
    after = vol.read_volume(str(series))
    assert np.array_equal(before.data, after.data) and np.allclose(before.affine, after.affine)


def test_uids_are_replaced_and_references_still_resolve(result, raw):
    out, _, _ = result
    from potato.media.volume_masks import rtstruct_masks
    series = max((d for d in out.glob("sub-002/*") if d.is_dir()),
                 key=lambda d: len(list(d.glob("*.dcm"))))
    rt = next(p for p in out.rglob("*.dcm")
              if pydicom.dcmread(str(p), stop_before_pixels=True).Modality == "RTSTRUCT")
    original = pydicom.dcmread(str(raw / "phantom_dicom" / "slice_000.dcm"))
    images = {pydicom.dcmread(str(p)).SOPInstanceUID for p in series.glob("*.dcm")}
    assert original.SOPInstanceUID not in images
    refs = {str(item.ReferencedSOPInstanceUID)
            for roi in pydicom.dcmread(str(rt)).ROIContourSequence
            for c in roi.ContourSequence for item in c.ContourImageSequence}
    assert refs <= images
    masks = rtstruct_masks(str(rt), vol.read_volume(str(series)))
    assert masks["Lesion"].sum() > 0


def test_burned_in_refused_strays_skipped_and_nifti_cleaned(result):
    out, report, _ = result
    assert report["refused_burned_in"] == ["other/x.dcm"]
    # The example's follow-up item adds a registration, a surface and a
    # tractogram: not DICOM or NIfTI, so not copied either.
    assert report["skipped"] == sorted(["notes.txt", "followup_to_baseline.txt",
                                        "lesion_surface.surf.gii", "vessels.tck"])
    assert not (out / "notes.txt").exists()
    assert sorted(report["nifti_paths_kept"]) == ["phantom.nii.gz", "phantom_followup.nii.gz",
                                                  "phantom_labels.mgz"]
    assert nib.load(str(out / "phantom.nii.gz")).header["descrip"].tobytes().strip(b"\0") == b""
    assert report["patients"] == 2


def test_the_key_maps_pseudonyms_and_must_stay_outside(result, raw, tmp_path):
    _out, _report, key = result
    assert key.read_text().splitlines() == ["pseudonym,original_patient_id",
                                            "sub-001,OTHER-77", "sub-002,PHANTOM-0001"]
    with pytest.raises(deid.DeidError, match="outside the output"):
        deid.deidentify_tree(str(raw), str(tmp_path / "o"), key=str(tmp_path / "o" / "k.csv"))


def test_the_same_salt_gives_the_same_uids(raw, tmp_path):
    a = deid.deidentify_tree(str(raw), str(tmp_path / "a"), salt="x")
    b = deid.deidentify_tree(str(raw), str(tmp_path / "b"), salt="x")
    assert a["written"] == b["written"]
    first = lambda d: sorted(str(p.relative_to(d)) for p in d.rglob("*.dcm"))
    assert first(tmp_path / "a") == first(tmp_path / "b")


def test_cli(raw, tmp_path, capsys):
    code = deid.main([str(raw), str(tmp_path / "c"), "--report", str(tmp_path / "r.json")])
    assert code == 0 and json.loads((tmp_path / "r.json").read_text())["written"] > 0
    assert "Look at the pixels" not in capsys.readouterr().out    # CT only


def test_every_date_and_name_goes_and_free_text_is_reported(result):
    out, report, _ = result
    blob = _all_bytes(out)
    for text in (b"20240103", b"20240102", b"20240105", b"20240108", b"Rev^Iew",
                 b"Nested^Reviewer", b"-0500"):
        assert text not in blob, text
    rt = next(p for p in out.rglob("*.dcm")
              if pydicom.dcmread(str(p), stop_before_pixels=True).Modality == "RTSTRUCT")
    for element in pydicom.dcmread(str(rt)).iterall():
        assert element.VR != "PN" or element.keyword == "PatientName"
        if element.VR in ("DA", "DT", "TM"):
            assert not element.value, element
    found = {(c["keyword"], c["value"]) for c in report["check_text"]}
    assert ("StructureSetLabel", "JDoe RT") in found
    assert ("StationAETitle", "JANEPC") in found
    assert ("ManufacturerModelName", "Jane Doe model") in found
    assert any(k.endswith("ROIName") and v == "Lesion" for k, v in found)   # kept, and listed


# --- Text in the pixels (--ocr) ----------------------------------------------

import hashlib  # noqa: E402
import shlex  # noqa: E402
import shutil  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from types import SimpleNamespace  # noqa: E402

from pydicom.uid import generate_uid  # noqa: E402

PLANTED = "John Smith"


def _with_pixels(template, arr, photometric="MONOCHROME2", modality="US", frames=1, **attrs):
    """A copy of ``template`` holding ``arr`` (uncompressed), with new UIDs."""
    ds = pydicom.dcmread(str(template))
    arr = np.ascontiguousarray(arr)
    rgb = photometric == "RGB"
    ds.Rows, ds.Columns = (arr.shape[-3:-1] if rgb else arr.shape[-2:])
    ds.SamplesPerPixel = 3 if rgb else 1
    if rgb:
        ds.PlanarConfiguration = 0
    ds.PhotometricInterpretation = photometric
    bits = arr.dtype.itemsize * 8
    ds.BitsAllocated, ds.BitsStored, ds.HighBit = bits, bits, bits - 1
    ds.PixelRepresentation = 1 if arr.dtype.kind == "i" else 0
    for name in ("RescaleIntercept", "RescaleSlope", "WindowCenter", "WindowWidth",
                 "NumberOfFrames"):
        if name in ds:
            del ds[name]
    if frames > 1:
        ds.NumberOfFrames = frames
    ds.PixelData = arr.tobytes()
    ds["PixelData"].VR = "OB" if bits == 8 else "OW"
    ds.Modality = modality
    ds.SOPInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
    for name, value in attrs.items():
        setattr(ds, name, value)
    return ds


def _us_frame(marked, text=None, size=(120, 200)):
    """An 8-bit ultrasound frame. ``marked`` puts a white block in the top-left
    corner, which the fake engine reads as identifying text."""
    from PIL import Image, ImageDraw
    image = Image.new("L", (size[1], size[0]), 30)
    if text:
        ImageDraw.Draw(image).text((20, 50), text, fill=255)
    arr = np.asarray(image).copy()
    if marked:
        arr[:4, :4] = 255
    return arr


class FakeEngine:
    """Stands in for Presidio's ImageAnalyzerEngine: ``analyze(image)``."""

    def __init__(self, raises=None):
        self.seen, self.raises = [], raises

    def analyze(self, image):
        self.seen.append(image.copy())
        if self.raises:
            raise self.raises
        corner = image.getpixel((0, 0))
        if (corner if isinstance(corner, int) else corner[0]) == 255:
            # Presidio's results carry no text, but one that did must not leak.
            return [SimpleNamespace(entity_type="PERSON", score=0.85, left=21, top=42, width=99,
                                    height=30, start=0, end=len(PLANTED), text=PLANTED)]
        return []


@pytest.fixture(scope="module")
def pixel_raw(raw, tmp_path_factory):
    root = tmp_path_factory.mktemp("pixels") / "raw"
    template = raw / "phantom_dicom" / "slice_002.dcm"
    for name, frames, marked in (("text", 1, True), ("clean", 1, False)):
        (root / "us").mkdir(parents=True, exist_ok=True)
        _with_pixels(template, _us_frame(marked, PLANTED)).save_as(str(root / "us" / f"{name}.dcm"))
    cine = np.stack([_us_frame(False), _us_frame(True), _us_frame(True)])
    (root / "cine").mkdir()
    _with_pixels(template, cine, frames=3).save_as(str(root / "cine" / "loop.dcm"))
    (root / "ct").mkdir()
    shutil.copy(template, root / "ct" / "slice.dcm")
    shutil.copy(raw / "phantom_rtstruct.dcm", root / "ct" / "rt.dcm")
    return root


@pytest.fixture(scope="module")
def ocr_result(pixel_raw, tmp_path_factory):
    engine = FakeEngine()
    out = tmp_path_factory.mktemp("ocr") / "out"
    report = deid.deidentify_tree(str(pixel_raw), str(out), salt="s", ocr_engine=engine)
    return out, report, engine


def test_ocr_refuses_an_image_with_text_and_reports_types_and_boxes_only(ocr_result):
    out, report, _engine = ocr_result
    refused = {r["file"]: r["findings"] for r in report["refused_text_in_pixels"]}
    assert sorted(refused) == ["cine/loop.dcm", "us/text.dcm"]
    # A 120x200 frame is read three times larger; the box is put back in the
    # image's own pixels.
    assert refused["us/text.dcm"] == [{"frame": 0, "entity_type": "PERSON", "score": 0.85,
                                       "box": {"left": 7, "top": 14, "width": 33, "height": 10}}]
    assert PLANTED not in json.dumps(report)
    # Neither refused image is in the output; the clean one, the CT and the
    # RTSTRUCT (no pixels) are.
    assert report["written"] == 3 and len(list(out.rglob("*.dcm"))) == 3
    written = [pydicom.dcmread(str(p)) for p in out.rglob("*.dcm")]
    assert sorted(ds.Modality for ds in written) == ["CT", "RTSTRUCT", "US"]
    assert report["refused_ocr_failed"] == []


def test_ocr_stops_at_the_first_frame_with_text(ocr_result):
    _out, report, _engine = ocr_result
    (cine,) = [r for r in report["refused_text_in_pixels"] if r["file"] == "cine/loop.dcm"]
    assert {f["frame"] for f in cine["findings"]} == {1}
    # us/text 1 + us/clean 1 + cine 2 (frame 2 not read) + CT 1; the RTSTRUCT has no pixels.
    assert report["ocr"]["images_read"] == 4 and report["ocr"]["frames_read"] == 5


def test_ocr_finding_nothing_still_lists_check_pixels(ocr_result):
    out, report, _engine = ocr_result
    assert report["ocr"]["ran"] is True and "not proof" in report["ocr"]["note"]
    (us,) = report["check_pixels"]
    assert pydicom.dcmread(str(out / us)).Modality == "US"


def test_ocr_reads_the_windowed_and_full_range_views_in_8_bit(ocr_result):
    _out, _report, engine = ocr_result
    assert {image.mode for image in engine.seen} == {"L"}
    # The CT slice has a window (40/400), so two views; 64-pixel phantom
    # slices are enlarged three times.
    ct_views = [image for image in engine.seen if image.size[0] < 360]
    assert len(ct_views) == 2


@pytest.mark.parametrize("stored, dtype, intercept", [
    ([24, 1064, 2024], np.uint16, -1024),      # unsigned, through the rescale
    ([-1000, 40, 1000], np.int16, 0),           # signed
])
def test_pixels_become_8_bit_through_the_rescale_and_window(raw, stored, dtype, intercept):
    template = raw / "phantom_dicom" / "slice_002.dcm"
    ds = _with_pixels(template, np.array([stored], dtype=dtype), modality="CT",
                      RescaleIntercept=str(intercept), RescaleSlope="1",
                      WindowCenter="40", WindowWidth="400")
    windowed, full = deid._frame_views(ds, ds.pixel_array)
    assert windowed.dtype == np.uint8 and windowed.tolist() == [[0, 128, 255]]
    assert full.tolist() == [[0, 133, 255]]
    ds.PhotometricInterpretation = "MONOCHROME1"
    windowed, _ = deid._frame_views(ds, ds.pixel_array)
    assert windowed.tolist() == [[255, 127, 0]]


def test_every_frame_and_colour_is_read(raw):
    template = raw / "phantom_dicom" / "slice_002.dcm"
    cine = _with_pixels(template, np.zeros((4, 10, 20), np.uint8), frames=4)
    views = list(deid._pixel_views(cine))
    assert [frame for frame, _image, _scale in views] == [0, 1, 2, 3]
    assert {(image.mode, image.size, scale) for _f, image, scale in views} == {("L", (60, 30), 3.0)}
    rgb = _with_pixels(template, np.zeros((10, 2000, 3), np.uint8), photometric="RGB")
    ((_, image, scale),) = list(deid._pixel_views(rgb))
    assert image.mode == "RGB" and scale == 1.0


def test_an_engine_error_refuses_the_image_without_its_message(pixel_raw, tmp_path):
    engine = FakeEngine(raises=ValueError(f"could not parse {PLANTED}"))
    report = deid.deidentify_tree(str(pixel_raw), str(tmp_path / "o"), ocr_engine=engine)
    failed = {r["file"]: r["error"] for r in report["refused_ocr_failed"]}
    assert sorted(failed) == ["cine/loop.dcm", "ct/slice.dcm", "us/clean.dcm", "us/text.dcm"]
    assert failed["us/clean.dcm"] == "OCR engine raised ValueError"
    assert PLANTED not in json.dumps(report)
    assert [pydicom.dcmread(str(p)).Modality for p in (tmp_path / "o").rglob("*.dcm")] \
        == ["RTSTRUCT"]


def test_pixels_that_do_not_decode_are_refused(pixel_raw, tmp_path):
    source = tmp_path / "src"
    (source / "us").mkdir(parents=True)
    ds = pydicom.dcmread(str(pixel_raw / "us" / "clean.dcm"))
    ds.PixelData = ds.PixelData[:100]          # truncated
    ds.save_as(str(source / "us" / "short.dcm"))
    report = deid.deidentify_tree(str(source), str(tmp_path / "o"), ocr_engine=FakeEngine())
    (failed,) = report["refused_ocr_failed"]
    assert failed["file"] == "us/short.dcm" and failed["error"].startswith("pixels not decoded")
    assert report["written"] == 0 and not list((tmp_path / "o").rglob("*.dcm"))


def test_without_ocr_the_pixels_are_not_read(pixel_raw, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "presidio_image_redactor", None)
    report = deid.deidentify_tree(str(pixel_raw), str(tmp_path / "o"))
    assert report["ocr"] == {"ran": False} and "refused_text_in_pixels" not in report
    assert report["written"] == 5


def test_ocr_without_presidio_fails_before_writing(pixel_raw, tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "presidio_image_redactor", None)   # import fails
    with pytest.raises(deid.DeidError, match=r"potato-annotation\[deid-ocr\]"):
        deid.deidentify_tree(str(pixel_raw), str(tmp_path / "o"), ocr=True)
    assert not (tmp_path / "o").exists()
    assert deid.main([str(pixel_raw), str(tmp_path / "o"), "--ocr"]) == 2
    assert "tesseract" in capsys.readouterr().err and not (tmp_path / "o").exists()


def test_ocr_without_tesseract_fails_before_writing(pixel_raw, tmp_path, monkeypatch):
    presidio = types.ModuleType("presidio_image_redactor")
    presidio.ImageAnalyzerEngine = FakeEngine
    tesseract = types.ModuleType("pytesseract")

    def missing():
        raise EnvironmentError("tesseract is not installed or it's not in your PATH")
    tesseract.get_tesseract_version = missing
    monkeypatch.setitem(sys.modules, "presidio_image_redactor", presidio)
    monkeypatch.setitem(sys.modules, "pytesseract", tesseract)
    with pytest.raises(deid.DeidError, match="Tesseract not found"):
        deid.deidentify_tree(str(pixel_raw), str(tmp_path / "o"), ocr=True)
    assert not (tmp_path / "o").exists()


def _presidio_ready():
    try:
        import pytesseract
        import presidio_image_redactor  # noqa: F401  (presence check)
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _presidio_ready(),
                    reason="presidio-image-redactor and Tesseract not installed")
def test_presidio_finds_a_name_in_the_pixels(raw, tmp_path):
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new("L", (900, 300), 0)
    try:
        font = ImageFont.load_default(size=40)
    except TypeError:
        font = ImageFont.load_default()
    ImageDraw.Draw(image).text((30, 100), "Patient: John Smith", fill=255, font=font)
    source = tmp_path / "src"
    source.mkdir()
    _with_pixels(raw / "phantom_dicom" / "slice_002.dcm", np.asarray(image)).save_as(
        str(source / "us.dcm"))
    report = deid.deidentify_tree(str(source), str(tmp_path / "o"), ocr=True)
    (refused,) = report["refused_text_in_pixels"]
    assert "PERSON" in {f["entity_type"] for f in refused["findings"]}
    assert "John" not in json.dumps(report) and report["written"] == 0


# --- Defacing (--deface) -----------------------------------------------------

FAKE_DEFACER = r'''
import json, sys, time
mode, src, dst, log = sys.argv[1:5]
with open(log, "a") as handle:
    handle.write(json.dumps([mode, src, dst]) + "\n")
if mode == "fail":
    sys.stderr.write("x" * 1000 + "flirt: cannot open image\n")
    sys.exit(3)
if mode == "silent":
    sys.exit(0)
if mode == "sleep":
    time.sleep(60)
if mode == "garbage":
    open(dst, "wb").write(b"not an image")
    sys.exit(0)
import nibabel as nib, numpy as np
image = nib.load(src)
data = np.asanyarray(image.dataobj).copy()
data[..., data.shape[-1] // 2:] = 0          # the face
if src.endswith(".mgz"):
    nib.save(nib.MGHImage(data, image.affine), dst)
else:
    header = image.header.copy()
    header["descrip"] = b"defaced by fake"
    nib.save(type(image)(data, image.affine, header), dst)
'''


@pytest.fixture(scope="module")
def deface_raw(raw, tmp_path_factory):
    root = tmp_path_factory.mktemp("deface") / "raw"
    (root / "sub" / "anat").mkdir(parents=True)
    shutil.copy(raw / "phantom.nii.gz", root / "sub" / "anat" / "T1w.nii.gz")
    shutil.copy(raw / "phantom_labels.mgz", root / "sub" / "anat" / "aseg.mgz")
    for modality in ("MR", "CT", "US"):
        (root / modality.lower()).mkdir()
        ds = pydicom.dcmread(str(raw / "phantom_dicom" / "slice_002.dcm"))
        ds.Modality, ds.SeriesInstanceUID = modality, generate_uid()
        ds.save_as(str(root / modality.lower() / "0001.dcm"))
    return root


def _command(tmp_path, mode):
    script, log = tmp_path / "fake_deface.py", tmp_path / "calls.jsonl"
    script.write_text(FAKE_DEFACER)
    return (f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {mode} {{in}} {{out}} "
            f"{shlex.quote(str(log))}"), log


def _digest(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_deface_runs_on_a_scrubbed_copy_and_scrubs_its_output(deface_raw, tmp_path):
    before = _digest(deface_raw)
    command, log = _command(tmp_path, "ok")
    out = tmp_path / "o"
    report = deid.deidentify_tree(str(deface_raw), str(out), deface=command)
    assert sorted(report["defaced"]) == ["sub/anat/T1w.nii.gz", "sub/anat/aseg.mgz"]
    assert report["refused_deface_failed"] == [] and report["deface_not_matched"] == []
    assert report["deface_tool"] == Path(sys.executable).name
    # Never on the source: the command saw a copy elsewhere, and the source
    # tree is byte for byte as it was.
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(calls) == 2
    for _mode, src, dst in calls:
        assert deface_raw not in Path(src).parents and out not in Path(dst).parents
    assert _digest(deface_raw) == before
    image = nib.load(str(out / "sub" / "anat" / "T1w.nii.gz"))
    data = np.asanyarray(image.dataobj)
    assert not data[..., data.shape[-1] // 2:].any() and data.any()
    # Neither the source's descrip nor the defacer's own survives.
    assert image.header["descrip"].tobytes().strip(b"\0") == b""


def test_deface_lists_dicom_mr_and_ct_series_it_cannot_deface(deface_raw, tmp_path):
    command, _log = _command(tmp_path, "ok")
    out = tmp_path / "o"
    report = deid.deidentify_tree(str(deface_raw), str(out), deface=command)
    listed = report["dicom_not_defaced"]
    # MR and CT (a head CT shows the face too); the ultrasound is not listed.
    assert sorted(entry["modality"] for entry in listed) == ["CT", "MR"]
    for entry in listed:
        assert set(entry) == {"series", "modality"}
        (dcm,) = (out / entry["series"]).glob("*.dcm")
        assert pydicom.dcmread(str(dcm)).Modality == entry["modality"]
    assert "dicom_not_defaced" not in deid.deidentify_tree(str(deface_raw), str(tmp_path / "p"))


def test_deface_match_limits_which_files(deface_raw, tmp_path):
    command, _log = _command(tmp_path, "ok")
    out = tmp_path / "o"
    report = deid.deidentify_tree(str(deface_raw), str(out), deface=command,
                                  deface_match=r"T1w\.nii")
    assert report["defaced"] == ["sub/anat/T1w.nii.gz"]
    assert report["deface_not_matched"] == ["sub/anat/aseg.mgz"]
    original = np.asanyarray(nib.load(str(deface_raw / "sub" / "anat" / "aseg.mgz")).dataobj)
    kept = np.asanyarray(nib.load(str(out / "sub" / "anat" / "aseg.mgz")).dataobj)
    assert np.array_equal(original, kept)


@pytest.mark.parametrize("mode, reason", [
    ("fail", "the command failed"),
    ("silent", "the command wrote no output"),
    ("garbage", "the output is not a readable image"),
])
def test_a_failed_deface_is_not_written(deface_raw, tmp_path, mode, reason):
    command, _log = _command(tmp_path, mode)
    out = tmp_path / "o"
    report = deid.deidentify_tree(str(deface_raw), str(out), deface=command,
                                  deface_match=r"\.nii\.gz$")
    (failed,) = report["refused_deface_failed"]
    assert failed["file"] == "sub/anat/T1w.nii.gz" and failed["reason"].startswith(reason)
    assert not (out / "sub" / "anat" / "T1w.nii.gz").exists()
    assert report["nifti_paths_kept"] == ["sub/anat/aseg.mgz"] and report["defaced"] == []
    if mode == "fail":
        assert failed["exit_code"] == 3
        assert failed["stderr_tail"].endswith("flirt: cannot open image")
        assert len(failed["stderr_tail"]) <= 400


def test_a_deface_that_hangs_is_killed_and_not_written(deface_raw, tmp_path):
    import time
    command, _log = _command(tmp_path, "sleep")
    out = tmp_path / "o"
    started = time.monotonic()
    report = deid.deidentify_tree(str(deface_raw), str(out), deface=command,
                                  deface_match=r"\.mgz$", deface_timeout=1)
    assert time.monotonic() - started < 30
    (failed,) = report["refused_deface_failed"]
    assert failed["file"] == "sub/anat/aseg.mgz" and failed["reason"] == "timed out after 1 s"
    assert not (out / "sub" / "anat" / "aseg.mgz").exists()


@pytest.mark.parametrize("deface, match, message", [
    ("{py} {{in}}", None, "must contain {in} and {out}"),
    ("{py} --in={{in}} {{out}}", None, "whole arguments"),
    ("no-such-defacer-xyz {{in}} {{out}}", None, "not found"),
    ("{py} {{in}} {{out}}", "([", "not a regular expression"),
    (None, "nii", "needs --deface"),
])
def test_deface_mistakes_fail_before_writing(deface_raw, tmp_path, deface, match, message):
    command = deface.format(py=shlex.quote(sys.executable)) if deface else None
    with pytest.raises(deid.DeidError, match=re.escape(message)):
        deid.deidentify_tree(str(deface_raw), str(tmp_path / "o"), deface=command,
                             deface_match=match)
    assert not (tmp_path / "o").exists()


def test_cli_deface(deface_raw, tmp_path, capsys):
    command, _log = _command(tmp_path, "ok")
    code = deid.main([str(deface_raw), str(tmp_path / "o"), "--deface", command,
                      "--deface-match", "T1w", "--report", str(tmp_path / "r.json")])
    printed = capsys.readouterr().out
    assert code == 0 and "Defaced 1 NIfTI/MGZ file(s)." in printed
    assert "2 DICOM MR/CT series written but NOT defaced" in printed
    assert json.loads((tmp_path / "r.json").read_text())["defaced"] == ["sub/anat/T1w.nii.gz"]


# --- Free text (--scan-text) and the OpenAI Privacy Filter --------------------

class FakeAnalyzer:
    """Stands in for Presidio's AnalyzerEngine: ``analyze(text=, language=)``."""

    def __init__(self, raises=None):
        self.calls, self.raises = [], raises

    def analyze(self, text, language="en", **_):
        self.calls.append(text)
        if self.raises:
            raise self.raises
        out = []
        if "Jane" in text or "JDoe" in text:
            out.append(SimpleNamespace(entity_type="PERSON", score=0.85, start=0, end=4))
        if "weak" in text:
            out.append(SimpleNamespace(entity_type="PERSON", score=0.3, start=0, end=4))
        if "2024" in text:
            out.append(SimpleNamespace(entity_type="DATE_TIME", score=0.95, start=0, end=4))
        return out


@pytest.fixture(scope="module")
def text_raw(raw, tmp_path_factory):
    root = tmp_path_factory.mktemp("text") / "raw"
    root.mkdir()
    ds = pydicom.dcmread(str(raw / "phantom_dicom" / "slice_003.dcm"))
    # Free text not on the removal lists (SeriesDescription and the like are).
    ds.SoftwareVersions = ["AXIAL T2", "Jane Doe follow-up"]       # multi-valued
    ds.SequenceName = "weak hint"
    ds.ContrastBolusAgent = "scanned 2024 spring"
    ds.save_as(str(root / "slice.dcm"))
    shutil.copy(raw / "phantom_rtstruct.dcm", root / "rt.dcm")
    return root


def test_scan_text_empties_flagged_values_and_reports_no_text(text_raw, tmp_path):
    analyzer = FakeAnalyzer()
    out = tmp_path / "out"
    report = deid.deidentify_tree(str(text_raw), str(out), salt="s", text_analyzer=analyzer)
    blob = _all_bytes(out)
    for text in (b"Jane Doe", b"JDoe RT", b"2024 spring"):
        assert text not in blob, text
    assert b"AXIAL T2" in blob and b"weak hint" in blob and b"Lesion" in blob
    removed = {r["keyword"]: r["findings"] for r in report["text_removed"]}
    assert removed["SoftwareVersions"] == [{"entity_type": "PERSON", "score": 0.85}]
    assert removed["StructureSetLabel"][0]["entity_type"] == "PERSON"
    assert removed["ContrastBolusAgent"] == [{"entity_type": "DATE_TIME", "score": 0.95}]
    text = json.dumps(report)
    assert "Jane" not in text and "JDoe" not in text and "spring" not in text
    kept = {(c["keyword"], c["value"]) for c in report["check_text"]}
    assert ("SoftwareVersions", "AXIAL T2") in kept and ("SequenceName", "weak hint") in kept
    series = next(pydicom.dcmread(str(p)) for p in out.rglob("*.dcm")
                  if pydicom.dcmread(str(p), stop_before_pixels=True).Modality != "RTSTRUCT")
    assert series.SoftwareVersions == "AXIAL T2"           # the other value stays
    assert report["text_scan"]["ran"] and report["text_scan"]["min_score"] == 0.5
    # A value repeated across files is analyzed once.
    assert len(analyzer.calls) == len(set(analyzer.calls))


def test_scan_text_min_score_and_keep_dates(text_raw, tmp_path):
    report = deid.deidentify_tree(str(text_raw), str(tmp_path / "o"), salt="s", keep_dates=True,
                                  text_analyzer=FakeAnalyzer(), text_min_score=0.2)
    removed = {r["keyword"] for r in report["text_removed"]}
    assert "SequenceName" in removed             # 0.3 >= 0.2
    assert "ContrastBolusAgent" not in removed   # a date, kept under --keep-dates


def test_a_value_the_analyzer_fails_on_is_removed_without_its_message(text_raw, tmp_path):
    report = deid.deidentify_tree(str(text_raw), str(tmp_path / "o"), salt="s",
                                  text_analyzer=FakeAnalyzer(raises=ValueError("Jane Doe")))
    assert report["check_text"] == []
    assert {f["entity_type"] for r in report["text_removed"] for f in r["findings"]} == {"SCAN_FAILED"}
    assert "Jane" not in json.dumps(report)


def test_without_scan_text_free_text_is_only_listed(text_raw, tmp_path):
    report = deid.deidentify_tree(str(text_raw), str(tmp_path / "o"), salt="s")
    assert report["text_scan"] == {"ran": False} and "text_removed" not in report
    assert b"Jane Doe" in _all_bytes(tmp_path / "o")


def test_privacy_filter_needs_ocr_or_scan_text(text_raw, tmp_path, capsys):
    with pytest.raises(deid.DeidError, match="--ocr and --scan-text"):
        deid.deidentify_tree(str(text_raw), str(tmp_path / "o"), privacy_filter=True)
    assert deid.main([str(text_raw), str(tmp_path / "o2"), "--privacy-filter"]) == 2
    assert not (tmp_path / "o").exists() and not (tmp_path / "o2").exists()


def test_privacy_filter_spans_join_the_pieces_of_one_entity():
    text = "Dr. Alice Johnson, MRN 4471823"
    pieces = [{"entity_group": "private_person", "score": 0.99, "start": 0, "end": 9},
              {"entity_group": "private_person", "score": 1.0, "start": 9, "end": 17},
              {"entity_group": "account_number", "score": 0.7, "start": 18, "end": 29},
              {"entity_group": "account_number", "score": 0.9, "start": 29, "end": 30},
              {"entity_group": "O", "score": 1.0, "start": 0, "end": 3}]
    assert deid.privacy_filter_spans(lambda t: pieces, text) == [
        ("PRIVATE_PERSON", 0, 17, 1.0), ("ACCOUNT_NUMBER", 18, 30, 0.9)]


def test_privacy_filter_spans_skip_empty_text():
    """The real model raised on the empty string OCR gives for an image with no
    text, and every such image was refused as refused_ocr_failed."""
    def pipe(text):
        raise RuntimeError("cannot reshape tensor of 0 elements")
    assert deid.privacy_filter_spans(pipe, "") == []
    assert deid.privacy_filter_spans(pipe, "  \n") == []


def test_the_privacy_filter_runs_inside_presidio(monkeypatch):
    pytest.importorskip("presidio_analyzer")
    try:
        analyzer = deid.pii_analyzer(privacy_filter=True, pipe=lambda t: [
            {"entity_group": "secret", "score": 0.97, "start": 6, "end": 14}] if "hunter2x" in t else [])
    except deid.DeidError as exc:          # spaCy model missing
        pytest.skip(str(exc))
    found = {r.entity_type for r in analyzer.analyze(text="token hunter2x", language="en")}
    assert "SECRET" in found


def _privacy_filter_cached():
    try:
        import presidio_analyzer  # noqa: F401
        import transformers
        from huggingface_hub import try_to_load_from_cache
        major_minor = tuple(int(x) for x in re.findall(r"\d+", transformers.__version__)[:2])
        return major_minor >= (5, 6) and isinstance(
            try_to_load_from_cache(deid.PF_MODEL, "model.safetensors"), str)
    except Exception:
        return False


@pytest.mark.skipif(not _privacy_filter_cached(),
                    reason="the OpenAI Privacy Filter is not installed and downloaded")
def test_the_real_privacy_filter_finds_a_person_in_free_text(raw, tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    ds = pydicom.dcmread(str(raw / "phantom_dicom" / "slice_003.dcm"))
    ds.ContrastBolusAgent = "Reviewed by Alice Johnson, MRN 4471823"
    ds.SequenceName = "AXIAL T2 FLAIR"
    ds.save_as(str(source / "slice.dcm"))
    report = deid.deidentify_tree(str(source), str(tmp_path / "o"), salt="s", scan_text=True,
                                  privacy_filter=True)
    removed = {r["keyword"]: {f["entity_type"] for f in r["findings"]}
               for r in report["text_removed"]}
    assert "PRIVATE_PERSON" in removed["ContrastBolusAgent"]
    assert "SequenceName" not in removed
    assert "Alice" not in json.dumps(report) and b"Alice" not in _all_bytes(tmp_path / "o")


@pytest.mark.skipif(not (_presidio_ready() and _privacy_filter_cached()),
                    reason="Presidio, Tesseract and the OpenAI Privacy Filter are not all installed")
def test_ocr_with_the_privacy_filter_refuses_text_and_writes_blank_images(raw, tmp_path):
    from PIL import Image, ImageDraw, ImageFont
    image = Image.new("L", (900, 300), 0)
    try:
        font = ImageFont.load_default(size=40)
    except TypeError:
        font = ImageFont.load_default()
    ImageDraw.Draw(image).text((30, 100), "Patient: John Smith", fill=255, font=font)
    source = tmp_path / "src"
    source.mkdir()
    template = raw / "phantom_dicom" / "slice_002.dcm"
    _with_pixels(template, np.asarray(image)).save_as(str(source / "text.dcm"))
    _with_pixels(template, np.zeros((300, 900), np.uint8)).save_as(str(source / "blank.dcm"))
    report = deid.deidentify_tree(str(source), str(tmp_path / "o"), ocr=True, privacy_filter=True)
    assert report["refused_ocr_failed"] == []            # the blank image: no text, no crash
    (refused,) = report["refused_text_in_pixels"]
    assert refused["file"] == "text.dcm"
    assert "PRIVATE_PERSON" in {f["entity_type"] for f in refused["findings"]}
    assert report["written"] == 1 and "John" not in json.dumps(report)


@pytest.fixture(scope="module")
def coded_raw(raw, tmp_path_factory):
    """Free text in UC and UR, and a name in a local code's meaning
    (potato-skill's review: none of them was scanned or listed)."""
    from pydicom.dataset import Dataset
    from pydicom.sequence import Sequence
    root = tmp_path_factory.mktemp("coded") / "raw"
    root.mkdir()
    ds = pydicom.dcmread(str(raw / "phantom_dicom" / "slice_003.dcm"))
    ds.PotentialReasonsForProcedure = "referred by Maria Lopez"     # UC
    ds.InstructionText = "plain instructions"                        # LO
    ds.ContactURI = "mailto:Maria.Lopez@example.org"                 # UR
    code = Dataset()
    code.CodeValue, code.CodingSchemeDesignator = "L1", "99LOCAL"
    code.CodeMeaning = "contoured by Maria Lopez"
    other = Dataset()
    other.CodeValue, other.CodingSchemeDesignator, other.CodeMeaning = "T-71000", "SRT", "Kidney"
    ds.ConceptNameCodeSequence = Sequence([code, other])
    ds.SoftwareVersions = ["Wilms tumor", "Jane Doe", "plain"]
    ds.save_as(str(root / "slice.dcm"))
    return root


class NameAnalyzer(FakeAnalyzer):
    def analyze(self, text, language="en", **_):
        out = super().analyze(text, language)
        if "Maria" in text or "Wilms" in text:
            out.append(SimpleNamespace(entity_type="PERSON", score=0.85, start=0, end=4))
        return out


def test_uc_ur_and_code_text_are_scanned(coded_raw, tmp_path):
    out = tmp_path / "out"
    report = deid.deidentify_tree(str(coded_raw), str(out), salt="s", text_analyzer=NameAnalyzer())
    assert b"Maria" not in _all_bytes(out) and "Maria" not in json.dumps(report)
    removed = {r["keyword"] for r in report["text_removed"]}
    assert {"PotentialReasonsForProcedure", "ContactURI",
            "ConceptNameCodeSequence > CodeMeaning"} <= removed
    listed = {c["keyword"] for c in report["check_text"]}
    assert "InstructionText" in listed
    assert not any(k.endswith(("CodeMeaning", "CodeValue")) for k in listed)
    ds = pydicom.dcmread(str(next(out.rglob("*.dcm"))))
    assert [c.CodeMeaning for c in ds.ConceptNameCodeSequence] == ["", "Kidney"]


def test_uc_and_ur_are_listed_without_scan_text(coded_raw, tmp_path):
    report = deid.deidentify_tree(str(coded_raw), str(tmp_path / "o"), salt="s")
    listed = {c["keyword"] for c in report["check_text"]}
    assert {"PotentialReasonsForProcedure", "InstructionText", "ContactURI"} <= listed


def test_allowed_values_stay_and_removed_values_go_to_their_own_file(coded_raw, tmp_path):
    removed_file = tmp_path / "private" / "removed.json"
    report = deid.deidentify_tree(str(coded_raw), str(tmp_path / "o"), salt="s",
                                  text_analyzer=NameAnalyzer(), text_allow=[" Wilms tumor "],
                                  removed_text=str(removed_file))
    ds = pydicom.dcmread(str(next((tmp_path / "o").rglob("*.dcm"))))
    assert list(ds.SoftwareVersions) == ["Wilms tumor", "plain"]
    assert report["text_scan"]["allowed_values"] == 1
    values = json.loads(removed_file.read_text())
    assert {(v["keyword"], v["value"]) for v in values} >= {
        ("SoftwareVersions", "Jane Doe"), ("PotentialReasonsForProcedure", "referred by Maria Lopez")}
    assert all(set(v) == {"file", "keyword", "findings", "value"} for v in values)
    assert "Jane" not in json.dumps(report)


@pytest.mark.parametrize("where", ["output", "input"])
def test_removed_text_must_stay_outside_the_trees(coded_raw, tmp_path, where):
    out = tmp_path / "o"
    target = (out if where == "output" else coded_raw) / "removed.json"
    with pytest.raises(deid.DeidError, match="outside the input and output"):
        deid.deidentify_tree(str(coded_raw), str(out), text_analyzer=NameAnalyzer(),
                             removed_text=str(target))
    assert not target.exists() and not out.exists()


def test_allow_and_removed_text_need_scan_text(coded_raw, tmp_path):
    with pytest.raises(deid.DeidError, match="need --scan-text"):
        deid.deidentify_tree(str(coded_raw), str(tmp_path / "o"), text_allow=["x"])


def test_privacy_filter_is_not_loaded_when_nothing_would_use_it(coded_raw, tmp_path, monkeypatch):
    monkeypatch.setattr(deid, "pii_analyzer", lambda **k: pytest.fail("model loaded"))
    with pytest.raises(deid.DeidError, match="no effect"):
        deid.deidentify_tree(str(coded_raw), str(tmp_path / "o"), privacy_filter=True,
                             ocr_engine=FakeEngine(), text_analyzer=NameAnalyzer())


def test_cli_text_allow_and_removed_text(coded_raw, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(deid, "pii_analyzer", lambda **k: NameAnalyzer())
    allow = tmp_path / "allow.txt"
    allow.write_text("Wilms tumor\n")
    assert deid.main([str(coded_raw), str(tmp_path / "o"), "--scan-text", "--text-allow",
                      str(allow), "--removed-text", str(tmp_path / "removed.json"),
                      "--report", str(tmp_path / "r.json")]) == 0
    assert "Emptied" in capsys.readouterr().out
    assert any(v["value"] == "Jane Doe" for v in json.loads((tmp_path / "removed.json").read_text()))


def test_removed_text_may_not_overwrite_the_key(coded_raw, tmp_path):
    """potato-skill: with both naming one file, the JSON replaced the pseudonym
    table, the only way back to the patients."""
    same = tmp_path / "private" / "k.csv"
    with pytest.raises(deid.DeidError, match="same file"):
        deid.deidentify_tree(str(coded_raw), str(tmp_path / "o"), key=str(same),
                             text_analyzer=NameAnalyzer(), removed_text=str(same))
    assert not same.exists() and not (tmp_path / "o").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_key_and_removed_text_are_private(coded_raw, tmp_path):
    import stat
    private = tmp_path / "private"
    private.mkdir()
    key, removed = private / "k.csv", private / "removed.json"
    key.write_text("old")
    key.chmod(0o644)                     # an existing file is tightened too
    deid.deidentify_tree(str(coded_raw), str(tmp_path / "o"), key=str(key),
                         text_analyzer=NameAnalyzer(), removed_text=str(removed))
    for path in (key, removed):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
    assert key.read_text().startswith("pseudonym,original_patient_id")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_report_is_private_because_it_quotes_kept_text(raw, tmp_path):
    """check_text quotes the free text deid kept, so the report can name a
    patient the scan missed; it is written like the key, owner-only."""
    import stat
    report = tmp_path / "r.json"
    report.write_text("old")
    report.chmod(0o644)
    assert deid.main([str(raw), str(tmp_path / "o"), "--report", str(report)]) == 0
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    assert json.loads(report.read_text())["check_text"]


def test_without_report_the_kept_text_is_not_printed(raw, tmp_path, capsys):
    """CodeQL #570: with no --report the whole report, check_text and all,
    went to stdout, and from there into any log that captures it."""
    assert deid.main([str(raw), str(tmp_path / "o")]) == 0
    out = capsys.readouterr().out
    assert '"check_text"' not in out and "--report" in out
    # Asked for, it is printed.
    assert deid.main([str(raw), str(tmp_path / "o2"), "--report", "-"]) == 0
    printed = capsys.readouterr().out
    report = json.loads(printed[printed.index("{"):])
    assert report["check_text"]
    assert not (tmp_path / "-").exists()
