"""``potato deid`` on the CT phantom: identifying tags gone at every depth,
UIDs replaced consistently (the RTSTRUCT still finds its images), pixels and
geometry untouched, burned-in images refused, and the key kept out."""

import importlib.util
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
    assert report["skipped"] == ["notes.txt"] and not (out / "notes.txt").exists()
    assert sorted(report["nifti_paths_kept"]) == ["phantom.nii.gz", "phantom_labels.mgz"]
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
