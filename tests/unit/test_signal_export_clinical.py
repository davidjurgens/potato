"""The ``edf_annotations`` and ``wfdb_atr`` exports, read back.

Each test exports annotators' interval_label answers, reads the files with
a reader that did not write them (the EDF+ TAL parser behind ``read_edf``,
the ``wfdb`` package's ``rdann``, and Potato's WFDB reader), and compares
onsets, durations, labels and channels with what went in.
"""

import json
import os
import uuid

import numpy as np
import pytest

ANSWER = {
    "intervals": [
        {"start": 0.0, "end": 30.0, "label": "W", "channel": None},
        {"start": 30.0, "end": 60.0, "label": "N2", "channel": None},
        {"start": 41.25, "end": 43.5, "label": "artefact", "channel": "V5"},
        # Overlaps the one above and leaves a gap after it.
        {"start": 42.0, "end": 45.004, "label": "Sleep stage ?", "channel": None},
    ],
    "events": [
        {"time": 12.5, "label": "arousal", "channel": None},
        {"time": 20.004, "label": "V", "channel": "MLII"},
        {"time": 50.0, "label": "N", "channel": None},
    ],
}


@pytest.fixture
def tmp():
    from tests.helpers.test_utils import create_test_directory
    return create_test_directory(f"signal_export_{uuid.uuid4().hex[:8]}")


def _ctx(tmp, answers, items=None, schemes=None):
    from potato.export.base import ExportContext
    schemes = schemes or [{"annotation_type": "interval_label", "name": "stage",
                           "description": "d", "signal_field": "sig",
                           "labels": ["W", "N2", "artefact"]}]
    anns = [{"user_id": u, "instance_id": i, "labels": {s: {s: json.dumps(a)}}}
            for (s, u, i), a in answers.items()]
    config = {"task_dir": tmp, "media_directory": "media",
              "instance_display": {"fields": [{"key": "sig", "type": "time_series"}]}}
    return ExportContext(config=config, annotations=anns, items=items or {},
                         schemas=schemes, output_dir="")


def _expected(answer):
    iv = sorted((round(x["start"], 6), round(x["end"] - x["start"], 6), x["label"], x["channel"])
                for x in answer["intervals"])
    ev = sorted((round(x["time"], 6), x["label"], x["channel"]) for x in answer["events"])
    return iv, ev


# ---------------------------------------------------------------------------
# EDF+
# ---------------------------------------------------------------------------

def test_edf_annotations_round_trip(tmp):
    from potato.export.signal_exporter import EDFAnnotationsExporter
    from potato.science.converters.edf import parse_header, parse_tals, read_edf_annotations
    ctx = _ctx(tmp, {("stage", "ann1", "night/01"): ANSWER,
                     ("stage", "ann2", "night/01"): {"intervals": [], "events": [
                         {"time": 3.0, "label": "spindle", "channel": None}]}})
    out = os.path.join(tmp, "edf")
    res = EDFAnnotationsExporter().export(ctx, out)
    assert res.success, res.errors
    path = os.path.join(out, "ann1", "night_01_8370a2aa_annotations.edf")
    assert path in res.files_written and res.stats["num_annotations"] == 8

    raw = open(path, "rb").read()
    h = parse_header(raw[:512], len(raw))
    assert h["reserved"].startswith("EDF+C") and h["ns"] == 1
    assert h["signals"][0]["label"] == "EDF Annotations"
    assert h["record_duration"] == 0 and h["record_bytes"] <= 61440
    # No identification: the EDF+ "unknown" values.
    assert raw[8:88].strip() == b"X X X X" and raw[88:168].strip() == b"Startdate X X X X"
    assert raw[168:184] == b"01.01.8500.00.00"
    onset, tals = parse_tals(raw[512:])
    assert onset == 0.0                              # the timekeeping TAL
    assert (41.25, 2.25, "artefact@@V5") in tals     # channel as label@@channel (MNE)

    got = read_edf_annotations(path)
    iv = sorted((round(x["start"], 6), round(x["end"] - x["start"], 6), x["label"], x["channel"])
                for x in got["intervals"])
    ev = sorted((round(x["time"], 6), x["label"], x["channel"]) for x in got["events"])
    assert (iv, ev) == _expected(ANSWER)
    other = read_edf_annotations(os.path.join(out, "ann2", "night_01_8370a2aa_annotations.edf"))
    assert other["events"] == [{"time": 3.0, "label": "spindle", "channel": None, "source": "file"}]


def test_edf_annotations_split_into_records_of_at_most_61440_bytes(tmp):
    from potato.science.converters.edf import parse_header, read_edf_annotations, write_edf_annotations
    many = {"intervals": [{"start": i * 2.0, "end": i * 2.0 + 1.5, "label": f"label {i} " + "x" * 40,
                           "channel": None} for i in range(3000)], "events": []}
    path = os.path.join(tmp, "many.edf")
    assert write_edf_annotations(path, many) == 3000
    raw = open(path, "rb").read()
    h = parse_header(raw[:512], len(raw))
    assert h["n_records"] > 1 and h["record_bytes"] <= 61440
    back = read_edf_annotations(path)
    assert len(back["intervals"]) == 3000
    assert back["intervals"][2999]["label"] == "label 2999 " + "x" * 40


def test_edf_annotation_file_as_preannotation_field(tmp):
    """The export goes back in: an EDF+ annotation file named by
    preannotation_field becomes pre-annotations on another recording."""
    from potato.science.converters.edf import write_edf, write_edf_annotations
    from potato.science.signal_store import clear_caches, open_signal, preannotations
    media = os.path.join(tmp, "media")
    os.makedirs(media)
    write_edf(os.path.join(media, "a.edf"), [{"label": "V5", "unit": "uV", "fs": 10,
                                              "data": np.zeros(700), "physical_min": -1,
                                              "physical_max": 1}])
    write_edf_annotations(os.path.join(media, "labels.edf"), ANSWER)
    cfg = {"task_dir": tmp, "media_directory": "media"}
    clear_caches()
    _key, rec = open_signal(cfg, "a.edf")
    got = preannotations(cfg, {"preannotation_field": "pre", "labels": ["W", "N2", "artefact"]},
                         {"pre": "labels.edf"}, rec)
    assert [(i["start"], i["end"], i["label"], i["channel"]) for i in got["intervals"]] == [
        (0.0, 30.0, "W", None), (30.0, 60.0, "N2", None), (41.25, 43.5, "artefact", "V5")]


def test_edf_annotations_with_pyedflib(tmp):
    pyedflib = pytest.importorskip("pyedflib")
    from potato.science.converters.edf import write_edf_annotations
    path = os.path.join(tmp, "p.edf")
    write_edf_annotations(path, ANSWER)
    with pyedflib.EdfReader(path) as r:
        onsets, durations, texts = r.readAnnotations()
    assert sorted(zip(np.round(onsets, 6), texts)) == sorted(
        [(x["start"], x["label"] + (f"@@{x['channel']}" if x["channel"] else ""))
         for x in ANSWER["intervals"]]
        + [(x["time"], x["label"] + (f"@@{x['channel']}" if x["channel"] else ""))
           for x in ANSWER["events"]])


# ---------------------------------------------------------------------------
# WFDB
# ---------------------------------------------------------------------------

def _record(media, fs=250, seconds=70):
    wfdb = pytest.importorskip("wfdb")
    n = int(fs * seconds)
    sig = np.stack([np.sin(np.arange(n) / 20), np.cos(np.arange(n) / 20)], axis=1)
    wfdb.wrsamp("100", fs=fs, units=["mV", "mV"], sig_name=["MLII", "V5"], p_signal=sig,
                fmt=["16", "16"], write_dir=media)
    return "100.hea"


def test_wfdb_atr_round_trip_through_wfdb_and_the_reader(tmp):
    wfdb = pytest.importorskip("wfdb")
    from potato.export.signal_exporter import WFDBAnnotationsExporter
    from potato.science.converters.wfdb_record import read_wfdb
    media = os.path.join(tmp, "media")
    os.makedirs(media)
    _record(media)
    ctx = _ctx(tmp, {("stage", "ann1", "r100"): ANSWER}, items={"r100": {"sig": "100.hea"}})
    out = os.path.join(tmp, "wfdb")
    res = WFDBAnnotationsExporter().export(ctx, out)
    assert res.success, (res.errors, res.warnings)
    # Named after the source record, so it drops in beside 100.hea, as
    # annotator "potato" rather than the reference "atr".
    atr = os.path.join(out, "ann1", "100.potato")
    assert res.files_written == [atr]

    a = wfdb.rdann(os.path.join(out, "ann1", "100"), "potato")
    assert a.fs == 250
    marks = list(zip(a.sample.tolist(), a.symbol, a.aux_note))
    assert (12500, "N", "") in marks                      # a WFDB beat symbol stays a symbol
    assert (5001, "V", "@@MLII") in marks                 # 20.004 s x 250 Hz
    assert (3125, '"', "arousal") in marks                # other labels are comments
    assert (int(41.25 * 250), "(", "artefact@@V5") in marks
    assert (int(43.5 * 250), ")", "artefact@@V5") in marks

    # Potato's own WFDB reader, on the exported .atr beside a copy of the record.
    import shutil
    for ext in ("hea", "dat"):
        shutil.copy(os.path.join(media, f"100.{ext}"), os.path.join(out, "ann1", f"100.{ext}"))
    rec = read_wfdb(os.path.join(out, "ann1", "100.hea"), annotation_extension="potato")
    iv = sorted((round(x["start"], 3), round(x["end"] - x["start"], 3), x["label"], x["channel"])
                for x in rec.annotations["intervals"])
    ev = sorted((round(x["time"], 3), x["label"], x["channel"]) for x in rec.annotations["events"])
    # Times come back as whole samples at 250 Hz (4 ms): the exported value
    # rounded to the nearest sample.
    def q(t):
        return round(round(t * 250) / 250, 3)
    assert iv == sorted((q(x["start"]), round(q(x["end"]) - q(x["start"]), 3), x["label"],
                         x["channel"]) for x in ANSWER["intervals"])
    assert ev == sorted((q(x["time"]), x["label"], x["channel"]) for x in ANSWER["events"])


def test_wfdb_atr_needs_a_sampling_rate(tmp):
    pytest.importorskip("wfdb")
    from potato.export.signal_exporter import WFDBAnnotationsExporter
    ctx = _ctx(tmp, {("stage", "ann1", "x"): ANSWER},
               items={"x": {"sig": {"channels": [{"name": "a", "time": [0, 1, 5],
                                                  "data": [1, 2, 3]}]}}})
    out = os.path.join(tmp, "w2")
    res = WFDBAnnotationsExporter().export(ctx, out)
    assert not res.success and "irregularly sampled" in " ".join(res.errors)
    res = WFDBAnnotationsExporter().export(ctx, out, {"fs": "100"})
    assert res.success and res.files_written == [os.path.join(out, "ann1", "x.potato")]


def test_wfdb_atr_leaves_the_reference_annotations_of_a_record_alone(tmp):
    """potato-website: the export wrote <record>.atr, and the docs said to copy
    it beside the .hea, which replaced a PhysioNet record's reference
    annotations. It now writes annotator "potato" unless told otherwise."""
    wfdb = pytest.importorskip("wfdb")
    import numpy as np
    from potato.export.signal_exporter import WFDBAnnotationsExporter
    media = os.path.join(tmp, "media")
    os.makedirs(media)
    _record(media)
    wfdb.wrann("100", "atr", np.array([7, 9]), symbol=["N", "N"], fs=250, write_dir=media)
    ctx = _ctx(tmp, {("stage", "ann1", "r100"): ANSWER}, items={"r100": {"sig": "100.hea"}})
    out = os.path.join(tmp, "wfdb_ref")
    res = WFDBAnnotationsExporter().export(ctx, out)
    assert res.success and not res.warnings
    assert os.listdir(os.path.join(out, "ann1")) == ["100.potato"]
    # Copied beside the record, as the docs say: the reference is untouched.
    import shutil
    shutil.copy(res.files_written[0], media)
    ref = wfdb.rdann(os.path.join(media, "100"), "atr")
    assert ref.sample.tolist() == [7, 9] and ref.symbol == ["N", "N"]

    # Asking for atr still works, with a warning saying what it would replace.
    res = WFDBAnnotationsExporter().export(ctx, os.path.join(tmp, "wfdb_atr"),
                                           {"annotation_extension": "atr"})
    assert res.success and res.files_written[0].endswith("100.atr")
    assert any("reference annotations" in w for w in res.warnings)

    # wfdb.wrann takes letters only; a digit failed inside wfdb mid-export.
    res = WFDBAnnotationsExporter().export(ctx, os.path.join(tmp, "wfdb_digit"),
                                           {"annotation_extension": "a1"})
    assert not res.success and "letters only" in res.errors[0]


def test_a_wfdb_annotation_file_is_a_preannotation_field(tmp):
    """potato-website: interval_label's docstring said preannotation_field could
    name a WFDB .atr file, but only BIDS events and EDF+ files were read."""
    wfdb = pytest.importorskip("wfdb")
    import shutil
    from potato.export.signal_exporter import WFDBAnnotationsExporter
    from potato.science.signal_store import open_signal, preannotations
    media = os.path.join(tmp, "media")
    os.makedirs(media)
    _record(media)
    ctx = _ctx(tmp, {("stage", "ann1", "r100"): ANSWER}, items={"r100": {"sig": "100.hea"}})
    res = WFDBAnnotationsExporter().export(ctx, os.path.join(tmp, "wfdb_pre"))
    assert res.success, res.errors
    # One annotator's labels as the starting point for another pass, kept
    # apart from the record so the record's own annotations are not read too.
    os.makedirs(os.path.join(media, "first_pass"))
    shutil.copy(res.files_written[0], os.path.join(media, "first_pass", "100.potato"))
    # Any annotator name, told apart from a text events.tsv by its bytes.
    shutil.copy(res.files_written[0], os.path.join(media, "first_pass", "100.ann1"))
    config = {"task_dir": tmp, "media_directory": "media"}
    _key, rec = open_signal(config, "100.hea")
    scheme = {"labels": [{"name": "W"}, {"name": "N2"}, {"name": "artefact"},
                         {"name": "arousal", "kind": "event"}],
              "pre_annotations": False, "preannotation_field": "first"}
    for name in ("first_pass/100.potato", "first_pass/100.ann1"):
        got = preannotations(config, scheme, {"first": name}, rec)
        assert sorted((round(i["start"], 3), i["label"], i["channel"])
                      for i in got["intervals"]) == [(0.0, "W", None), (30.0, "N2", None),
                                                     (41.248, "artefact", "V5")]
        assert [(round(e["time"], 3), e["label"]) for e in got["events"]] == [(12.5, "arousal")]


def test_new_exporters_are_registered():
    from potato.export.registry import export_registry
    assert export_registry.is_registered("edf_annotations")
    assert export_registry.is_registered("wfdb_atr")


def test_preannotations_past_the_recordings_end_are_left_out():
    """potato-skill: a WFDB mark at 50 s on a 10 s record was kept, where
    nothing can be seen or edited. Applies to every pre-annotation source."""
    from types import SimpleNamespace
    from potato.science.signal_store import _within_recording
    rec = SimpleNamespace(t_end=10.0)
    out = _within_recording({
        "events": [{"time": 5.0, "label": "N"}, {"time": 50.0, "label": "N"}],
        "intervals": [{"start": 2.0, "end": 4.0, "label": "AF"},
                      {"start": 8.0, "end": 12.0, "label": "AF"},
                      {"start": 11.0, "end": 13.0, "label": "AF"}]}, rec)
    assert [e["time"] for e in out["events"]] == [5.0]
    assert [(i["start"], i["end"]) for i in out["intervals"]] == [(2.0, 4.0), (8.0, 10.0)]
    # And preannotations() applies it, to the file's own marks too.
    from potato.science.signal_store import preannotations
    rec = SimpleNamespace(t_end=10.0, channels=[], annotations={
        "intervals": [], "events": [{"time": 5.0, "label": "N"}, {"time": 50.0, "label": "N"}]})
    got = preannotations({}, {}, {}, rec)
    assert [e["time"] for e in got["events"]] == [5.0]
    # An unknown length keeps everything.
    unknown = {"events": [{"time": 50.0, "label": "N"}], "intervals": []}
    assert _within_recording(unknown, SimpleNamespace(t_end=0)) == unknown
