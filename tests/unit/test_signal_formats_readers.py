"""Clinical signal readers: BrainVision, EEGLAB (.set/.fdt, v5 and v7.3),
HL7 aECG and DICOM waveforms.

Every fixture is written here from known samples, so each test checks the
values the reader returns against the values that went in, and each
reader's markers/events against the pre-annotations they become.
"""

import os
import uuid

import numpy as np
import pytest

from potato.science.signals import SignalError


@pytest.fixture
def tmp():
    from tests.helpers.test_utils import create_test_directory
    return create_test_directory(f"signal_formats_{uuid.uuid4().hex[:8]}")


FS = 250.0
N = 1000
T = np.arange(N) / FS
FP1 = 80 * np.sin(2 * np.pi * 10 * T)
CZ = 40 * np.cos(2 * np.pi * 3 * T)


# ---------------------------------------------------------------------------
# BrainVision
# ---------------------------------------------------------------------------

def _bv(tmp, name="rec", **kw):
    from potato.science.converters.brainvision import write_brainvision
    path = os.path.join(tmp, f"{name}.vhdr")
    chans = [{"name": "Fp1", "unit": "µV", "resolution": 0.1, "data": FP1},
             {"name": "Cz, ref", "unit": "mV", "resolution": 0.5, "data": CZ}]
    markers = [("Stimulus", "S  1", 251, 1, 0),        # event at 1.0 s
               ("Comment", "eyes, closed", 501, 125, 1),   # interval 2.0-2.5 s on Fp1
               ("Response", "", 751, 1, 2)]            # label falls back to the type
    write_brainvision(path, chans, FS, markers=markers, **kw)
    return path


@pytest.mark.parametrize("binary_format,orientation,tol", [
    ("INT_16", "MULTIPLEXED", 0.3),
    ("INT_32", "VECTORIZED", 0.3),
    ("IEEE_FLOAT_32", "MULTIPLEXED", 1e-3),
    ("UINT_16", "VECTORIZED", None),
])
def test_brainvision_formats_and_orientations(tmp, binary_format, orientation, tol):
    from potato.science.converters.brainvision import read_brainvision, write_brainvision
    if binary_format == "UINT_16":
        path = os.path.join(tmp, "u.vhdr")
        data = np.arange(N, dtype=float) % 400
        write_brainvision(path, [{"name": "A", "resolution": 2.0, "data": data * 2.0}], FS,
                          binary_format="UINT_16", orientation=orientation)
        rec = read_brainvision(path)
        assert np.allclose(rec.read(0, 0, N), data * 2.0)
        return
    rec = read_brainvision(_bv(tmp, binary_format=binary_format, orientation=orientation))
    assert [c.name for c in rec.channels] == ["Fp1", "Cz, ref"]
    assert [c.unit for c in rec.channels] == ["µV", "mV"]
    assert all(c.sampling_rate == FS and c.n_samples == N for c in rec.channels)
    assert rec.duration == pytest.approx(4.0)
    assert np.max(np.abs(rec.read(0, 0, N) - FP1)) < tol
    assert np.max(np.abs(rec.read(1, 0, N) - CZ)) < tol
    # A window in the middle reads the right samples.
    assert np.max(np.abs(rec.read(1, 300, 310) - CZ[300:310])) < tol


def test_brainvision_big_endian(tmp):
    from potato.science.converters.brainvision import read_brainvision
    rec = read_brainvision(_bv(tmp, binary_format="IEEE_FLOAT_32", big_endian=True))
    assert np.max(np.abs(rec.read(0, 0, N) - FP1)) < 1e-3


def test_brainvision_markers_become_preannotations(tmp):
    from potato.science.converters.brainvision import read_brainvision
    rec = read_brainvision(_bv(tmp))
    assert rec.annotations == {
        "intervals": [{"start": 2.0, "end": 2.5, "label": "eyes, closed", "channel": "Fp1",
                       "source": "file"}],
        "events": [{"time": 1.0, "label": "S  1", "channel": None, "source": "file"},
                   {"time": 3.0, "label": "Response", "channel": "Cz, ref", "source": "file"}]}
    # The New Segment marker starts the recording; it is not a label.
    assert rec.start_time == "2024-03-15T08:30:00"


def test_brainvision_refusals(tmp):
    from potato.science.converters.brainvision import read_brainvision
    path = _bv(tmp, name="esc")
    text = open(path, encoding="utf-8").read()
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace("DataFile=esc.eeg", "DataFile=../outside.eeg"))
    with pytest.raises(SignalError, match="outside the header's directory"):
        read_brainvision(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text.replace("DataFormat=BINARY", "DataFormat=ASCII"))
    with pytest.raises(SignalError, match="ASCII"):
        read_brainvision(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write("not a header\n")
    with pytest.raises(SignalError, match="not a BrainVision header"):
        read_brainvision(path)


# ---------------------------------------------------------------------------
# EEGLAB
# ---------------------------------------------------------------------------

def _eeg_struct(trials=1):
    labels = np.zeros((1, 2), dtype=[("labels", "O")])
    labels["labels"][0, 0] = "Fp1"
    labels["labels"][0, 1] = "Cz"
    events = np.zeros((1, 3), dtype=[("type", "O"), ("latency", "O"), ("duration", "O")])
    for i, (typ, lat, dur) in enumerate([("stim", 251.0, 0.0), ("seizure", 501.0, 125.0),
                                         ("boundary", 751.0, 4000.0)]):
        events[0, i] = (typ, lat, dur)
    data = np.vstack([FP1, CZ]).astype(np.float32)
    eeg = {"setname": "PATIENT-SECRET-SET", "subject": "PATIENT-SECRET", "nbchan": 2.0,
           "pnts": float(N // trials), "trials": float(trials), "srate": FS, "xmin": 0.0,
           "chanlocs": labels, "event": events}
    eeg["data"] = data.astype(np.float64)
    return eeg, data


def test_eeglab_v5_inline_and_events(tmp):
    import scipy.io
    from potato.science.converters.eeglab import read_eeglab
    eeg, data = _eeg_struct()
    path = os.path.join(tmp, "inline.set")
    scipy.io.savemat(path, {"EEG": eeg})
    rec = read_eeglab(path)
    assert [c.name for c in rec.channels] == ["Fp1", "Cz"]
    assert [c.unit for c in rec.channels] == ["µV", "µV"]
    assert rec.channels[0].sampling_rate == FS and rec.duration == pytest.approx(4.0)
    assert np.max(np.abs(rec.read(0, 0, N) - FP1)) < 1e-3
    assert np.max(np.abs(rec.read(1, 0, N) - CZ)) < 1e-3
    assert rec.annotations == {
        "intervals": [{"start": 2.0, "end": 2.5, "label": "seizure", "channel": None, "source": "file"}],
        # A boundary's duration counts removed samples: it stays a point event.
        "events": [{"time": 1.0, "label": "stim", "channel": None, "source": "file"},
                   {"time": 3.0, "label": "boundary", "channel": None, "source": "file"}]}


def test_eeglab_v5_fields_at_top_level_with_fdt(tmp):
    import scipy.io
    from potato.science.converters.eeglab import read_eeglab
    eeg, data = _eeg_struct()
    eeg["data"] = "sub01.fdt"
    # .fdt: float32, sample by sample (MATLAB column-major nbchan x pnts).
    data.T.astype("<f4").tofile(os.path.join(tmp, "sub01.fdt"))
    path = os.path.join(tmp, "sub01.set")
    scipy.io.savemat(path, eeg)          # newer EEGLAB: one variable per field
    rec = read_eeglab(path)
    assert rec.channels[1].n_samples == N
    assert np.max(np.abs(rec.read(1, 0, N) - CZ)) < 1e-3
    assert np.max(np.abs(rec.read(0, 500, 520) - FP1[500:520])) < 1e-3


def test_eeglab_epoched_is_shown_epoch_after_epoch(tmp):
    import scipy.io
    from potato.science.converters.eeglab import read_eeglab
    eeg, data = _eeg_struct(trials=4)
    eeg["data"] = data.reshape(2, N // 4, 4, order="F").astype(np.float64)
    path = os.path.join(tmp, "ep.set")
    scipy.io.savemat(path, {"EEG": eeg})
    rec = read_eeglab(path)
    assert rec.channels[0].n_samples == N
    assert np.max(np.abs(rec.read(0, 0, N) - FP1)) < 1e-3
    assert any("4 epochs of 1 s" in w for w in rec.warnings)


def test_eeglab_fdt_outside_the_directory_is_refused(tmp):
    import scipy.io
    from potato.science.converters.eeglab import read_eeglab
    eeg, _data = _eeg_struct()
    eeg["data"] = "../elsewhere.fdt"
    path = os.path.join(tmp, "bad.set")
    scipy.io.savemat(path, {"EEG": eeg})
    with pytest.raises(SignalError, match="outside its directory"):
        read_eeglab(path)


def _write_v73(path, fdt_name=None):
    """A MATLAB v7.3 EEG struct as MATLAB lays it out in HDF5."""
    h5py = pytest.importorskip("h5py")

    def char(group, name, text):
        d = group.create_dataset(name, data=np.array([[ord(c)] for c in text], dtype=np.uint16))
        d.attrs["MATLAB_class"] = np.bytes_("char")
        return d

    def num(group, name, value):
        d = group.create_dataset(name, data=np.array([[value]], dtype=np.float64))
        d.attrs["MATLAB_class"] = np.bytes_("double")
        return d

    with h5py.File(path, "w", userblock_size=512) as f:
        refs = f.create_group("#refs#")
        eeg = f.create_group("EEG")
        eeg.attrs["MATLAB_class"] = np.bytes_("struct")
        num(eeg, "nbchan", 2)
        num(eeg, "pnts", N)
        num(eeg, "trials", 1)
        num(eeg, "srate", FS)
        char(eeg, "subject", "PATIENT-SECRET")
        if fdt_name:
            char(eeg, "data", fdt_name)
        else:
            d = eeg.create_dataset("data", data=np.vstack([FP1, CZ]).T.astype(np.float32))
            d.attrs["MATLAB_class"] = np.bytes_("single")
        ref_dtype = h5py.special_dtype(ref=h5py.Reference)

        def struct_array(name, fields):
            g = eeg.create_group(name)
            g.attrs["MATLAB_class"] = np.bytes_("struct")
            for field, values in fields.items():
                rs = []
                for k, v in enumerate(values):
                    key = f"{name}_{field}_{k}"
                    ds = char(refs, key, v) if isinstance(v, str) else num(refs, key, v)
                    rs.append(ds.ref)
                g.create_dataset(field, data=np.array([[r] for r in rs], dtype=ref_dtype))

        struct_array("chanlocs", {"labels": ["Fp1", "Cz"]})
        struct_array("event", {"type": ["stim", "seizure"], "latency": [251.0, 501.0],
                               "duration": [0.0, 125.0]})


def test_eeglab_v73_hdf5(tmp):
    from potato.science.converters.eeglab import read_eeglab
    path = os.path.join(tmp, "v73.set")
    _write_v73(path)
    rec = read_eeglab(path)
    assert rec.format == "eeglab-v7.3"
    assert [c.name for c in rec.channels] == ["Fp1", "Cz"]
    assert np.max(np.abs(rec.read(0, 0, N) - FP1)) < 1e-3
    assert np.max(np.abs(rec.read(1, 0, N) - CZ)) < 1e-3
    assert rec.annotations["intervals"] == [{"start": 2.0, "end": 2.5, "label": "seizure",
                                             "channel": None, "source": "file"}]
    assert rec.annotations["events"] == [{"time": 1.0, "label": "stim", "channel": None,
                                          "source": "file"}]


def test_eeglab_v73_with_fdt(tmp):
    from potato.science.converters.eeglab import read_eeglab
    np.vstack([FP1, CZ]).T.astype("<f4").tofile(os.path.join(tmp, "v73b.fdt"))
    path = os.path.join(tmp, "v73b.set")
    _write_v73(path, fdt_name="v73b.fdt")
    rec = read_eeglab(path)
    assert np.max(np.abs(rec.read(1, 0, N) - CZ)) < 1e-3


def test_eeglab_v73_without_h5py_names_the_extra(tmp, monkeypatch):
    import builtins
    from potato.science.converters import ConverterUnavailable
    from potato.science.converters.eeglab import read_eeglab
    path = os.path.join(tmp, "v73c.set")
    _write_v73(path)
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "h5py":
            raise ImportError("no h5py")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(ConverterUnavailable, match=r"potato-annotation\[signals\]"):
        read_eeglab(path)


# ---------------------------------------------------------------------------
# HL7 aECG
# ---------------------------------------------------------------------------

AECG_FS = 500.0
LEAD_I = np.round(200 * np.sin(2 * np.pi * 1.2 * np.arange(1000) / AECG_FS)).astype(int)
LEAD_II = np.round(150 * np.cos(2 * np.pi * 1.2 * np.arange(1000) / AECG_FS)).astype(int)


def aecg_xml(extra_root=""):
    digits_i = " ".join(str(x) for x in LEAD_I)
    digits_ii = " ".join(str(x) for x in LEAD_II)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<AnnotatedECG xmlns="urn:hl7-org:v3" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <id root="1.2.3"/>
  <code code="93000" codeSystem="2.16.840.1.113883.6.12"/>
  <effectiveTime><low value="20021122091000.000"/><high value="20021122091002.000"/></effectiveTime>
  {extra_root}
  <componentOf><timepointEvent><componentOf><subjectAssignment><subject><trialSubject>
    <id extension="SUBJ-0042"/>
    <subjectDemographicPerson>
      <name>PATIENT-SECRET Doe</name>
      <administrativeGenderCode code="F"/>
      <birthTime value="19570412"/>
    </subjectDemographicPerson>
  </trialSubject></subject></subjectAssignment></componentOf></timepointEvent></componentOf>
  <component><series>
    <code code="RHYTHM" codeSystem="2.16.840.1.113883.5.4"/>
    <effectiveTime><low value="20021122091000.000"/><high value="20021122091002.000"/></effectiveTime>
    <component><sequenceSet>
      <component><sequence>
        <code code="TIME_ABSOLUTE" codeSystem="2.16.840.1.113883.5.4"/>
        <value xsi:type="GLIST_TS"><head value="20021122091000.000"/>
          <increment value="2" unit="ms"/></value>
      </sequence></component>
      <component><sequence>
        <code code="MDC_ECG_LEAD_I" codeSystem="2.16.840.1.113883.6.24"/>
        <value xsi:type="SLIST_PQ"><origin value="10" unit="uV"/><scale value="2.5" unit="uV"/>
          <digits>{digits_i}</digits></value>
      </sequence></component>
      <component><sequence>
        <code code="MDC_ECG_LEAD_II" codeSystem="2.16.840.1.113883.6.24"/>
        <value xsi:type="SLIST_PQ"><origin value="0" unit="uV"/><scale value="5" unit="uV"/>
          <digits>{digits_ii}</digits></value>
      </sequence></component>
    </sequenceSet></component>
    <subjectOf><annotationSet>
      <component><annotation>
        <code code="MDC_ECG_WAVC" codeSystem="2.16.840.1.113883.6.24"/>
        <value xsi:type="CE" code="MDC_ECG_WAVC_PWAVE" codeSystem="2.16.840.1.113883.6.24"/>
        <support><supportingROI><code code="ROIFS" codeSystem="2.16.840.1.113883.5.4"/>
          <component><boundary><code code="TIME_ABSOLUTE" codeSystem="2.16.840.1.113883.5.4"/>
            <value xsi:type="IVL_TS"><low value="20021122091000.100"/><high value="20021122091000.200"/></value>
          </boundary></component>
        </supportingROI></support>
      </annotation></component>
      <component><annotation>
        <code code="MDC_ECG_BEAT" codeSystem="2.16.840.1.113883.6.24"/>
        <value xsi:type="CE" code="MDC_ECG_BEAT_NORMAL" codeSystem="2.16.840.1.113883.6.24"/>
        <support><supportingROI><code code="ROIPS" codeSystem="2.16.840.1.113883.5.4"/>
          <component><boundary><code code="TIME_RELATIVE" codeSystem="2.16.840.1.113883.5.4"/>
            <value xsi:type="IVL_PQ"><low value="500" unit="ms"/></value>
          </boundary></component>
          <component><boundary><code code="MDC_ECG_LEAD_II" codeSystem="2.16.840.1.113883.6.24"/>
          </boundary></component>
        </supportingROI></support>
      </annotation></component>
      <component><annotation>
        <code code="MDC_ECG_TIME_PD_QT" codeSystem="2.16.840.1.113883.6.24"/>
        <value xsi:type="PQ" value="400" unit="ms"/>
      </annotation></component>
    </annotationSet></subjectOf>
  </series></component>
</AnnotatedECG>
"""


def test_aecg_leads_scale_and_annotations(tmp):
    from potato.science.converters.aecg import read_aecg
    path = os.path.join(tmp, "ecg.xml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(aecg_xml())
    rec = read_aecg(path)
    assert [c.name for c in rec.channels] == ["I", "II"]
    assert [c.unit for c in rec.channels] == ["uV", "uV"]
    assert rec.channels[0].sampling_rate == pytest.approx(AECG_FS)
    assert rec.duration == pytest.approx(2.0)
    assert np.allclose(rec.read(0, 0, 1000), 10 + 2.5 * LEAD_I)
    assert np.allclose(rec.read(1, 0, 1000), 5 * LEAD_II)
    assert rec.annotations == {
        "intervals": [{"start": 0.1, "end": 0.2, "label": "MDC_ECG_WAVC_PWAVE",
                       "channel": None, "source": "file"}],
        # The QT measurement has no time span: not a label.
        "events": [{"time": 0.5, "label": "MDC_ECG_BEAT_NORMAL", "channel": "II",
                    "source": "file"}]}


def test_aecg_refuses_dtds_and_entities(tmp):
    from potato.science.converters.aecg import read_aecg
    path = os.path.join(tmp, "evil.xml")
    with open(path, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0"?>\n<!DOCTYPE AnnotatedECG [<!ENTITY x "aaaa">]>\n'
                '<AnnotatedECG xmlns="urn:hl7-org:v3">&x;</AnnotatedECG>')
    with pytest.raises(SignalError, match="DTD or entities"):
        read_aecg(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0"?><root/>')
    with pytest.raises(SignalError, match="not an HL7 aECG file"):
        read_aecg(path)


# ---------------------------------------------------------------------------
# DICOM waveform
# ---------------------------------------------------------------------------

ECG_FS = 500.0
ECG_RAW = np.stack([np.round(400 * np.sin(2 * np.pi * 1.1 * np.arange(2000) / ECG_FS)),
                    np.round(300 * np.cos(2 * np.pi * 1.1 * np.arange(2000) / ECG_FS)),
                    np.round(100 * np.sin(2 * np.pi * 0.3 * np.arange(2000) / ECG_FS))],
                   axis=1).astype(np.int16)


def write_dicom_ecg(path, median=True, patient_name="PATIENT-SECRET^Jane"):
    pydicom = pytest.importorskip("pydicom")
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.sequence import Sequence
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid

    def code(value, scheme, meaning):
        c = Dataset()
        c.CodeValue, c.CodingSchemeDesignator, c.CodeMeaning = value, scheme, meaning
        return c

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.9.1.1"     # 12-lead ECG
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = Dataset()
    ds.file_meta = meta
    ds.SOPClassUID = meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.Modality = "ECG"
    ds.PatientName = patient_name
    ds.PatientID = "MRN-PATIENT-SECRET"
    ds.PatientBirthDate = "19570412"
    ds.InstitutionName = "PATIENT-SECRET Hospital"
    ds.AcquisitionDateTime = "20230704143015"

    def group(raw, fs, label, names, offset_ms=0.0):
        g = Dataset()
        g.MultiplexGroupLabel = label
        g.MultiplexGroupTimeOffset = offset_ms
        g.WaveformOriginality = "ORIGINAL"
        g.NumberOfWaveformChannels = raw.shape[1]
        g.NumberOfWaveformSamples = raw.shape[0]
        g.SamplingFrequency = fs
        g.WaveformBitsAllocated = 16
        g.WaveformSampleInterpretation = "SS"
        defs = []
        for i, (meaning, sens, corr, base, unit) in enumerate(names):
            d = Dataset()
            d.ChannelSourceSequence = Sequence([code(f"5.6.3-9-{i + 1}", "SCPECG", meaning)])
            d.ChannelSensitivity = sens
            d.ChannelSensitivityUnitsSequence = Sequence([code(unit, "UCUM", unit)])
            d.ChannelSensitivityCorrectionFactor = corr
            d.ChannelBaseline = base
            d.WaveformBitsStored = 16
            d.ChannelLabel = f"label-{i + 1}"
            defs.append(d)
        g.ChannelDefinitionSequence = Sequence(defs)
        g.WaveformData = raw.astype("<i2").tobytes()
        return g

    groups = [group(ECG_RAW, ECG_FS, "RHYTHM",
                    [("Lead I", 2.5, 1.0, 0.0, "uV"), ("Lead II", 2.5, 2.0, 0.0, "uV"),
                     ("Lead III", 0.001, 1.0, 0.5, "mV")])]
    if median:
        groups.append(group(ECG_RAW[:300, :1], ECG_FS, "MEDIAN BEAT", [("Lead I", 2.5, 1, 0, "uV")]))
    ds.WaveformSequence = Sequence(groups)

    def ann(meaning, positions, kind, channels=None):
        a = Dataset()
        a.ConceptNameCodeSequence = Sequence([code("10:3", "MDC", "Waveform annotation")])
        a.ConceptCodeSequence = Sequence([code("X", "99TEST", meaning)])
        a.TemporalRangeType = kind
        a.ReferencedSamplePositions = positions
        if channels:
            a.ReferencedWaveformChannels = channels
        return a

    measurement = Dataset()
    measurement.ConceptNameCodeSequence = Sequence([code("8634-8", "LN", "QT interval")])
    measurement.NumericValue = 400
    ds.WaveformAnnotationSequence = Sequence([
        ann("Atrial fibrillation", [501, 1001], "SEGMENT"),
        ann("Premature ventricular beat", [751], "POINT", channels=[1, 2]),
        measurement])
    ds.save_as(path, enforce_file_format=True)
    return path


def test_dicom_waveform_channels_units_and_correction(tmp):
    from potato.science.converters.dicom_waveform import read_dicom_waveform
    rec = read_dicom_waveform(write_dicom_ecg(os.path.join(tmp, "ecg.dcm")))
    assert [c.name for c in rec.channels] == ["Lead I", "Lead II", "Lead III"]
    assert [c.unit for c in rec.channels] == ["uV", "uV", "mV"]
    assert rec.channels[0].sampling_rate == ECG_FS and rec.duration == pytest.approx(4.0)
    assert np.allclose(rec.read(0, 0, 2000), ECG_RAW[:, 0] * 2.5)
    assert np.allclose(rec.read(1, 0, 2000), ECG_RAW[:, 1] * 2.5 * 2.0)     # correction factor
    assert np.allclose(rec.read(2, 0, 2000), ECG_RAW[:, 2] * 0.001 + 0.5)   # baseline
    # The median beat is its own time base: left out, with a warning.
    assert any("MEDIAN BEAT" in w for w in rec.warnings)
    assert rec.annotations == {
        "intervals": [{"start": 1.0, "end": 2.0, "label": "Atrial fibrillation",
                       "channel": None, "source": "file"}],
        "events": [{"time": 1.5, "label": "Premature ventricular beat", "channel": "Lead II",
                    "source": "file"}]}


def test_dicom_without_waveforms_is_refused(tmp):
    pydicom = pytest.importorskip("pydicom")
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.uid import ExplicitVRLittleEndian, generate_uid
    from potato.science.converters.dicom_waveform import read_dicom_waveform
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = Dataset()
    ds.file_meta = meta
    ds.SOPClassUID = meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    path = os.path.join(tmp, "ct.dcm")
    ds.save_as(path, enforce_file_format=True)
    with pytest.raises(SignalError, match="no Waveform Sequence"):
        read_dicom_waveform(path)


# ---------------------------------------------------------------------------
# Dispatch: an item names the file directly
# ---------------------------------------------------------------------------

def test_items_name_each_format_directly(tmp):
    import scipy.io
    from potato.science.converters import converter_for
    from potato.science.converters.brainvision import read_brainvision
    from potato.science.converters.eeglab import read_eeglab
    from potato.science.signal_store import clear_caches, open_signal
    media = os.path.join(tmp, "media")
    os.makedirs(media)
    _bv(media, name="bv")
    eeg, _ = _eeg_struct()
    scipy.io.savemat(os.path.join(media, "e.set"), {"EEG": eeg})
    with open(os.path.join(media, "ecg.xml"), "w", encoding="utf-8") as f:
        f.write(aecg_xml())
    write_dicom_ecg(os.path.join(media, "ecg.dcm"))
    cfg = {"task_dir": tmp, "media_directory": "media"}
    clear_caches()
    formats = {name: open_signal(cfg, name)[1].format
               for name in ("bv.vhdr", "e.set", "ecg.xml", "ecg.dcm")}
    assert formats == {"bv.vhdr": "brainvision", "e.set": "eeglab", "ecg.xml": "aecg",
                       "ecg.dcm": "dicom-waveform"}
    assert converter_for("x.VHDR") is read_brainvision and converter_for("x.set") is read_eeglab
