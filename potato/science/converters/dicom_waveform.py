"""DICOM waveforms: 12-lead and general ECG, and other waveform objects.

Read with ``pydicom``'s waveform support, installed with
``pip install 'potato-annotation[signals]'`` (it is also in the ``volumes``
extra). Any DICOM file with a Waveform Sequence is accepted: the 12-Lead ECG,
General ECG, Ambulatory ECG, Hemodynamic and Basic Cardiac
Electrophysiology objects all store their samples this way.

* **Channels.** Each multiplex group in the Waveform Sequence contributes its
  channels at the group's own sampling frequency, starting at its Multiplex
  Group Time Offset. A channel is named by its Channel Source code meaning
  (``Lead I``, ``Lead V1``), else its Channel Label. A group labelled as a
  median or representative beat is a single averaged beat on its own time
  base; it is left out, with a warning.
* **Values.** Physical value = raw x Channel Sensitivity x Channel
  Sensitivity Correction Factor + Channel Baseline, in the units the Channel
  Sensitivity Units code gives (UCUM, e.g. ``uV``).
* **Annotations.** Waveform Annotation Sequence items that point at samples
  (Referenced Sample Positions) or times (Referenced Time Offsets) become
  pre-annotations: ``SEGMENT`` and ``MULTISEGMENT`` give intervals, ``POINT``
  and ``MULTIPOINT`` give point events. The label is the coded concept's
  meaning, else the unformatted text, else the concept name's meaning. An
  annotation on one channel keeps that channel. Measurements with no time
  reference (QT interval, axis) are skipped.
* Patient, study, institution and operator attributes are not read. The
  acquisition time is kept on the server only.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from potato.science.signals import SignalError, InMemoryRecording

MAX_BYTES = 512 * 1024 * 1024
_SKIP_GROUPS = ("MEDIAN", "REPRESENTATIVE", "AVERAGE")


def _pydicom():
    try:
        import pydicom  # noqa: F401
        from pydicom.waveforms import numpy_handler  # noqa: F401
    except ImportError as e:
        from potato.science.converters import ConverterUnavailable
        raise ConverterUnavailable(
            "Reading DICOM waveforms needs the pydicom library, which is not installed. "
            "Install it with: pip install 'potato-annotation[signals]'") from e
    return pydicom


def _meaning(seq) -> str:
    try:
        return str(seq[0].CodeMeaning).strip()
    except (AttributeError, IndexError, TypeError):
        return ""


def _code_value(seq) -> str:
    try:
        return str(seq[0].CodeValue).strip()
    except (AttributeError, IndexError, TypeError):
        return ""


def _start_time(ds) -> Optional[str]:
    raw = str(ds.get("AcquisitionDateTime", "") or "")
    if not raw:
        raw = str(ds.get("ContentDate", "") or "") + str(ds.get("ContentTime", "") or "")
    if len(raw) < 14 or not raw[:14].isdigit():
        return None
    return f"{raw[0:4]}-{raw[4:6]}-{raw[6:8]}T{raw[8:10]}:{raw[10:12]}:{raw[12:14]}"


def read_dicom_waveform(path: str, max_bytes: int = MAX_BYTES) -> InMemoryRecording:
    """Open a DICOM waveform object (``.dcm``)."""
    import numpy as np
    pydicom = _pydicom()
    from pydicom.waveforms.numpy_handler import multiplex_array
    size = os.path.getsize(path)
    if size > max_bytes:
        raise SignalError(f"{os.path.basename(path)} is {size / 1e6:.0f} MB, over the "
                          f"{max_bytes / 1e6:.0f} MB limit for DICOM waveforms")
    try:
        ds = pydicom.dcmread(path)
    except Exception as e:      # InvalidDicomError and friends
        raise SignalError(f"the file could not be read as DICOM: {e}")
    if "WaveformSequence" not in ds:
        raise SignalError("this DICOM file has no Waveform Sequence; it is not a waveform "
                          "object (for images, use a volume or image display)")
    rec = InMemoryRecording("dicom-waveform")
    rec.start_time = _start_time(ds)
    #: (group index, 1-based channel number) -> channel name, for annotations.
    chan_of: Dict[Tuple[int, int], str] = {}
    rate_of: Dict[int, Tuple[float, float]] = {}
    for g, group in enumerate(ds.WaveformSequence):
        label = str(group.get("MultiplexGroupLabel", "") or "").upper()
        if any(word in label for word in _SKIP_GROUPS):
            rec.warnings.append(f"The '{group.get('MultiplexGroupLabel')}' group is an "
                                f"averaged beat on its own time base and is not drawn.")
            continue
        try:
            fs = float(group.SamplingFrequency)
            arr = multiplex_array(ds, g, as_raw=False)
        except (AttributeError, KeyError, ValueError, TypeError) as e:
            raise SignalError(f"DICOM waveform group {g + 1} could not be read: {e}")
        if not fs > 0:
            raise SignalError(f"DICOM waveform group {g + 1} has no positive sampling frequency")
        t0 = float(group.get("MultiplexGroupTimeOffset", 0) or 0) / 1000.0
        rate_of[g] = (fs, t0)
        defs = list(group.get("ChannelDefinitionSequence", []) or [])
        for c in range(arr.shape[1]):
            d = defs[c] if c < len(defs) else None
            name = ""
            unit = ""
            if d is not None:
                name = _meaning(d.get("ChannelSourceSequence")) or \
                    str(d.get("ChannelLabel", "") or "").strip()
                unit = _code_value(d.get("ChannelSensitivityUnitsSequence"))
            name = name or f"channel {c + 1}"
            rec.add_channel(name, np.asarray(arr[:, c], dtype=np.float64), unit=unit,
                            sampling_rate=fs, t0=t0)
            chan_of[(g, c + 1)] = len(rec.channels) - 1
    if not rec.channels:
        raise SignalError("the DICOM file's waveform groups are all averaged beats; "
                          "there is no rhythm to plot")
    names = [c.name for c in rec.channels]
    for i, c in enumerate(rec.channels):
        if names.count(c.name) > 1:
            c.name = f"{c.name} ({i + 1})"
    channel_names = {k: rec.channels[v].name for k, v in chan_of.items()}
    rec.annotations = _annotations(ds, channel_names, rate_of)
    return rec


def _annotations(ds, channel_names, rate_of) -> Dict[str, List[Dict[str, Any]]]:
    intervals, events = [], []
    first_group = min(rate_of) if rate_of else 0
    for item in ds.get("WaveformAnnotationSequence", []) or []:
        label = (_meaning(item.get("ConceptCodeSequence"))
                 or str(item.get("UnformattedTextValue", "") or "").strip()
                 or _meaning(item.get("ConceptNameCodeSequence")))
        if not label:
            continue
        refs = [int(x) for x in (item.get("ReferencedWaveformChannels") or [])]
        group, channel = first_group, None
        if len(refs) >= 2:
            group = refs[0] - 1
            if refs[1] > 0:
                channel = channel_names.get((group, refs[1]))
        if group not in rate_of:
            continue
        fs, t0 = rate_of[group]
        times: List[float] = []
        if item.get("ReferencedSamplePositions") is not None:
            pos = item.ReferencedSamplePositions
            pos = pos if isinstance(pos, (list, tuple)) or hasattr(pos, "__iter__") else [pos]
            times = [t0 + (int(p) - 1) / fs for p in pos]
        elif item.get("ReferencedTimeOffsets") is not None:
            off = item.ReferencedTimeOffsets
            off = off if hasattr(off, "__iter__") else [off]
            times = [t0 + float(x) for x in off]
        if not times:
            continue
        kind = str(item.get("TemporalRangeType", "POINT") or "POINT").upper()
        if kind in ("SEGMENT", "MULTISEGMENT"):
            for a, b in zip(times[0::2], times[1::2]):
                if b > a:
                    intervals.append({"start": round(a, 6), "end": round(b, 6), "label": label,
                                      "channel": channel, "source": "file"})
        else:
            for t in times:
                events.append({"time": round(t, 6), "label": label, "channel": channel,
                               "source": "file"})
    intervals.sort(key=lambda x: (x["start"], x["end"]))
    events.sort(key=lambda x: x["time"])
    return {"intervals": intervals, "events": events}
