"""No patient or recording identification from a signal file reaches the page.

For every signal reader, a file is written carrying a patient name, IDs and
the recording's date, then opened the way an annotation page opens it: the
``time_series`` display's rendered HTML (which embeds its client config) and
the pre-annotations route's payload. Neither may contain the identifying
text or the date. With ``time_format: clock`` the page gets the time of day
of the first sample on 1970-01-01, and still no date.
"""

import json
import os
import re
import uuid

import numpy as np
import pytest

SECRET = "PATIENT-SECRET"


@pytest.fixture
def media(monkeypatch):
    from tests.helpers.test_utils import create_test_directory
    import potato.server_utils.config_module as config_module
    from potato.science.signal_store import clear_caches
    tmp = create_test_directory(f"signal_privacy_{uuid.uuid4().hex[:8]}")
    media = os.path.join(tmp, "media")
    os.makedirs(media)
    cfg = {"task_dir": tmp, "media_directory": "media"}
    monkeypatch.setattr(config_module, "config", cfg, raising=False)
    clear_caches()
    yield cfg, media
    clear_caches()


def _edf(media):
    from potato.science.converters.edf import write_edf
    path = os.path.join(media, "night.edf")
    t = np.arange(0, 10, 0.01)
    write_edf(path, [{"label": "C3", "unit": "uV", "fs": 100, "data": 50 * np.sin(t),
                      "physical_min": -100, "physical_max": 100}],
              start="04.07.23", start_clock="22.15.30", annotations=[(1, 2, "W")])
    with open(path, "r+b") as f:
        f.seek(8)
        f.write(f"MRN-{SECRET} F 12-APR-1957 {SECRET}_Doe".encode().ljust(80))
        f.write(f"Startdate 04-JUL-2023 {SECRET}-REC Dr_{SECRET} EEG-lab".encode().ljust(80))
    return "night.edf", "22:15:30", ["2023", "04.07.23", "1957"]


def _wfdb(media):
    wfdb = pytest.importorskip("wfdb")
    import datetime
    sig = np.stack([np.sin(np.arange(1000) / 20), np.cos(np.arange(1000) / 20)], axis=1)
    wfdb.wrsamp("rec", fs=250, units=["mV", "mV"], sig_name=["MLII", "V5"], p_signal=sig,
                fmt=["16", "16"], write_dir=media,
                comments=[f"name: {SECRET} age: 63 sex: F dob: 1957-04-12"],
                base_date=datetime.date(2023, 7, 4), base_time=datetime.time(22, 15, 30))
    return "rec.hea", "22:15:30", ["2023", "1957"]


def _brainvision(media):
    from potato.science.converters.brainvision import write_brainvision
    path = os.path.join(media, "bv.vhdr")
    write_brainvision(path, [{"name": "Fp1", "data": np.sin(np.arange(500) / 10)}], 250.0,
                      markers=[("Comment", "eyes closed", 10, 1, 0)],
                      comment=f"Subject: {SECRET}, born 1957-04-12")
    # The New Segment marker's date: 2024-03-15 08:30:00.
    return "bv.vhdr", "08:30:00", ["2024", "20240315", "1957"]


def _eeglab(media):
    import scipy.io
    labels = np.zeros((1, 1), dtype=[("labels", "O")])
    labels["labels"][0, 0] = "Fz"
    events = np.zeros((1, 1), dtype=[("type", "O"), ("latency", "O"), ("duration", "O")])
    events[0, 0] = ("stim", 11.0, 0.0)
    scipy.io.savemat(os.path.join(media, "e.set"), {"EEG": {
        "setname": f"{SECRET} 1957-04-12", "subject": SECRET, "group": SECRET,
        "comments": f"{SECRET} recorded 2023-07-04", "nbchan": 1.0, "pnts": 500.0,
        "trials": 1.0, "srate": 250.0, "chanlocs": labels, "event": events,
        "data": np.sin(np.arange(500) / 10).reshape(1, -1)}})
    return "e.set", None, ["2023", "1957"]


def _eeglab_v73(media):
    from tests.unit.test_signal_formats_readers import _write_v73
    _write_v73(os.path.join(media, "v73.set"))
    return "v73.set", None, []


def _aecg(media):
    from tests.unit.test_signal_formats_readers import aecg_xml
    with open(os.path.join(media, "ecg.xml"), "w", encoding="utf-8") as f:
        f.write(aecg_xml())
    return "ecg.xml", "09:10:00", ["2002", "20021122", "1957", "SUBJ-0042"]


def _dicom(media):
    from tests.unit.test_signal_formats_readers import write_dicom_ecg
    write_dicom_ecg(os.path.join(media, "ecg.dcm"))
    return "ecg.dcm", "14:30:15", ["2023", "20230704", "1957", "MRN"]


READERS = [_edf, _wfdb, _brainvision, _eeglab, _eeglab_v73, _aecg, _dicom]


def _page(cfg, name, time_format="auto"):
    """What the browser receives for this file: the rendered display and the
    pre-annotations payload."""
    from potato.science.signal_store import open_signal, preannotations
    from potato.server_utils.displays.registry import display_registry
    renderer = display_registry.get("time_series").renderer
    field = {"key": "sig", "type": "time_series", "time_format": time_format}
    html = renderer.render(field, name)
    assert 'data-viewer-kind="time_series"' in html and "pv-failed" not in html, html[:500]
    cc = renderer.client_config(field, name, renderer.get_display_options(field))
    _key, rec = open_signal(cfg, name, renderer.get_display_options(field))
    pre = preannotations(cfg, {"name": "s", "pre_annotations": True}, {"sig": name}, rec)
    return html, cc, pre


@pytest.mark.parametrize("make", READERS, ids=lambda f: f.__name__.strip("_"))
def test_no_identifying_field_reaches_the_page(media, make):
    cfg, folder = media
    name, clock, dates = make(folder)
    html, cc, pre = _page(cfg, name)
    payload = html + json.dumps(cc) + json.dumps(pre)
    assert SECRET not in payload
    for d in dates:
        assert d not in payload, f"{d!r} reached the page"
    # Relative time only, unless the clock is asked for.
    assert cc["startTime"] is None
    assert cc["tStart"] == 0.0


@pytest.mark.parametrize("make", [r for r in READERS if r not in (_eeglab, _eeglab_v73)],
                         ids=lambda f: f.__name__.strip("_"))
def test_clock_time_format_gets_the_time_of_day_only(media, make):
    cfg, folder = media
    name, clock, dates = make(folder)
    html, cc, _pre = _page(cfg, name, time_format="clock")
    assert cc["startTime"] == f"1970-01-01T{clock}Z"
    payload = html + json.dumps(cc)
    for d in dates:
        assert d not in payload
    assert SECRET not in payload


def test_edf_header_keeps_no_identification_fields(media):
    """The parsed EDF header held the patient and recording fields; anything
    that serialised the header (a debug view, a cache) would carry them."""
    from potato.science.converters.edf import read_edf
    cfg, folder = media
    name, _clock, _dates = _edf(folder)
    rec = read_edf(os.path.join(folder, name))
    assert SECRET not in json.dumps(rec.header, default=str)
    assert "patient" not in rec.header and "recording" not in rec.header
    assert rec.start_time == "2023-07-04T22:15:30"     # kept on the server


def test_describe_has_no_start_time(media):
    from potato.science.converters.edf import read_edf
    cfg, folder = media
    name, _clock, _dates = _edf(folder)
    described = read_edf(os.path.join(folder, name)).describe()
    assert "start_time" not in described
    assert not re.search(r"20\d\d-\d\d-\d\d", json.dumps(described))


def test_clock_origin_drops_the_date_and_zone():
    from potato.science.signals import clock_origin
    assert clock_origin("2024-01-01T22:00:00") == "1970-01-01T22:00:00Z"
    assert clock_origin("2024-01-01T22:00:00.250+01:00") == "1970-01-01T22:00:00.250Z"
    assert clock_origin(None) is None and clock_origin("garbage") is None
