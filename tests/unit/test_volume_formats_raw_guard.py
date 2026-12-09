"""
Raw medical files /media/ must not serve as-is (volumes.is_raw_medical_file),
and what ``potato deid`` does with the volume formats it does not scrub.

Headers of NRRD, MetaImage, Analyze and MINC volumes and of EDF/BDF, WFDB,
BrainVision, EEGLAB and HL7 aECG recordings can carry patient names and
dates. The volume and signal routes read them server-side and pass on only
voxels and samples; the raw files stay on the server.
"""

import os
from pathlib import Path

import numpy as np
import pytest

from potato.media import volumes as vol
from tests.helpers.test_utils import create_test_directory


@pytest.fixture(scope="module")
def folder():
    return Path(create_test_directory("volume_formats_raw_guard"))


def _write(folder, name, data=b"x" * 400):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


class TestRecognised:
    @pytest.mark.parametrize("name", [
        "a.nrrd", "a.NHDR", "a.mha", "a.mhd", "a.hdr", "a.hdr.gz", "a.mnc",
        "a.edf", "a.EDF", "a.bdf", "a.gdf", "a.hea", "a.vhdr", "a.vmrk", "a.eeg", "a.set",
        "a.fdt", "a.nii", "a.nii.gz", "a.mgz"])
    def test_by_suffix(self, folder, name):
        assert vol.is_raw_medical_file(_write(folder / "suffix", name))

    @pytest.mark.parametrize("n,data,header", [(1, ".img", ".hdr"), (2, ".img", ".HDR"),
                                               (3, ".dat", ".hea"), (4, ".atr", ".hea")])
    def test_a_data_file_beside_its_header(self, folder, n, data, header):
        sub = folder / f"pair{n}"
        path = _write(sub, "rec" + data)
        assert not vol.is_raw_medical_file(path)          # alone: just bytes
        _write(sub, "rec" + header)
        assert vol.is_raw_medical_file(path)

    def test_edf_bdf_and_nrrd_by_their_magic_without_a_suffix(self, folder):
        edf = b"0       " + b"Doe^Jane".ljust(80) + b"Startdate".ljust(80) \
            + b"01.01.01" + b"00.00.00" + b"512".ljust(8) + b" " * 300
        bdf = b"\xffBIOSEMI" + edf[8:]
        assert vol.is_raw_medical_file(_write(folder / "magic", "recording", edf))
        assert vol.is_raw_medical_file(_write(folder / "magic", "recording2", bdf))
        assert vol.is_raw_medical_file(_write(folder / "magic", "volume", b"NRRD0004\ntype: short\n"))

    def test_hl7_aecg_xml_by_its_root(self, folder):
        aecg = (b'<?xml version="1.0"?>\n<AnnotatedECG xmlns="urn:hl7-org:v3">'
                b"<id root='1'/></AnnotatedECG>")
        assert vol.is_raw_medical_file(_write(folder / "xml", "ecg.xml", aecg))

    @pytest.mark.parametrize("name,data", [
        ("notes.txt", b"0       not an edf header"), ("page.xml", b"<TEI>AnnotatedECG? no</TEI>"[:5]),
        ("image.png", b"\x89PNG" + b"\0" * 400), ("frames.dat", b"\0" * 400),
        ("a.img", b"\0" * 400), ("scene.xml", b"<?xml version='1.0'?><scene/>")])
    def test_ordinary_files_are_not(self, folder, name, data):
        assert not vol.is_raw_medical_file(_write(folder / "plain", name, data))


class TestDeid:
    @pytest.fixture(scope="class")
    def run(self, folder):
        nib = pytest.importorskip("nibabel")
        pytest.importorskip("pydicom")
        from potato.media import deid
        src = folder / "deid_in"
        out = folder / "deid_out"
        import shutil
        shutil.rmtree(out, ignore_errors=True)
        src.mkdir(parents=True, exist_ok=True)
        secret = b"Doe^Jane"
        (src / "scan.nrrd").write_bytes(b"NRRD0004\ntype: uchar\ndimension: 3\nsizes: 2 2 2\n"
                                        b"encoding: raw\npatient:=" + secret + b"\n\n" + b"\0" * 8)
        (src / "scan.nhdr").write_bytes(b"NRRD0004\n# " + secret + b"\ndata file: scan.raw\n")
        (src / "scan.raw").write_bytes(b"\0" * 8)
        (src / "ct.mha").write_bytes(b"ObjectType = Image\nPatientName = " + secret
                                     + b"\nElementDataFile = LOCAL\n" + b"\0" * 8)
        (src / "ct.mhd").write_bytes(b"ObjectType = Image\nPatientName = " + secret
                                     + b"\nElementDataFile = ct.zraw\n")
        image = nib.Spm2AnalyzeImage(np.zeros((2, 2, 2), np.int16), np.eye(4))
        image.header["descrip"] = secret
        nib.save(image, str(src / "old.hdr"))
        (src / "brain.mnc").write_bytes(b"CDF\x01" + secret + b"\0" * 64)
        nib.save(nib.Nifti1Image(np.zeros((2, 2, 2), np.int16), np.eye(4)),
                 str(src / "fine.nii.gz"))
        report = deid.deidentify_tree(str(src), str(out), salt="s")
        return src, out, report, secret

    def test_header_bearing_volume_formats_are_refused_with_the_reason(self, run):
        _src, out, report, _secret = run
        refused = {entry["file"]: entry["reason"] for entry in report["refused_volume_format"]}
        assert set(refused) == {"scan.nrrd", "scan.nhdr", "ct.mha", "ct.mhd", "old.hdr",
                                "old.img", "brain.mnc"}
        assert all("convert it to NIfTI" in reason for reason in refused.values())
        # SPM's .mat beside the Analyze pair holds only an affine.
        assert report["skipped"] == ["old.mat", "scan.raw"]
        assert report["nifti_paths_kept"] == ["fine.nii.gz"]

    def test_nothing_of_theirs_is_written(self, run):
        _src, out, _report, secret = run
        written = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
        assert written == ["fine.nii.gz"]
        for path in out.rglob("*"):
            if path.is_file():
                assert secret not in path.read_bytes()


def test_an_aecg_whose_root_comes_after_a_long_comment_is_refused(folder):
    """potato-skill: only 4 KB of an .xml was read, so a 5 KB comment before
    the AnnotatedECG root let the file, with the subject's name, through."""
    body = (b'<?xml version="1.0"?>\n<!-- ' + b"x" * 6000 + b' -->\n'
            b'<AnnotatedECG xmlns="urn:hl7-org:v3"><subject>Jane Roe</subject></AnnotatedECG>')
    path = _write(folder, "long_comment.xml", body)
    assert vol.is_raw_medical_file(str(path))
    prefixed = _write(folder, "prefixed.xml", b'<hl7:AnnotatedECG xmlns:hl7="urn:hl7-org:v3"/>')
    assert vol.is_raw_medical_file(str(prefixed))
    other = _write(folder, "other.xml", b"<config><AnnotatedECGish/></config>")
    assert not vol.is_raw_medical_file(str(other))


def test_gzipped_minc_is_refused(folder):
    assert vol.is_raw_medical_file(str(_write(folder, "scan.mnc.gz")))
