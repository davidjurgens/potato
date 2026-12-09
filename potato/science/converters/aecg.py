"""HL7 annotated ECG (aECG, the FDA's XML ECG format).

Parsed with ``defusedxml`` (a core dependency), which refuses DTDs, entity
declarations and external references, so a file cannot make the parser
expand entities or fetch anything.

* **Waveforms.** The first rhythm ``series`` is read. Its ``sequenceSet``
  holds a time sequence (``TIME_ABSOLUTE`` as ``GLIST_TS``, or
  ``TIME_RELATIVE`` as ``GLIST_PQ``) whose ``increment`` gives the sampling
  interval, and one ``SLIST_PQ`` sequence per lead: physical value =
  ``origin + scale x digit``, in the scale's unit (usually uV). Leads are
  named by their code with the ``MDC_ECG_LEAD_`` prefix removed (``I``,
  ``II``, ``V1``). Derived series (a representative beat) are not drawn.
* **Annotations.** Every ``annotation`` under the series' ``annotationSet``
  that has a time span (``supportingROI`` with a ``TIME_ABSOLUTE`` or
  ``TIME_RELATIVE`` boundary) becomes a pre-annotation: an interval when the
  span has a ``high``, otherwise a point event. The label is the
  annotation's coded value when it has one (``MDC_ECG_WAVC_PWAVE``,
  ``MDC_ECG_BEAT_NORMAL``), else its code. A boundary on one lead keeps that
  lead as the channel. Annotations without a time (global measurements such
  as the QT interval) are not labels and are skipped.
* Subject demographics, investigators, sites and the trial are not read.
  The recording's start time is kept on the server only.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from potato.science.signals import SignalError, InMemoryRecording

NS = "urn:hl7-org:v3"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
MAX_BYTES = 256 * 1024 * 1024
_UNIT_SCALE = {"s": 1.0, "ms": 1e-3, "us": 1e-6}


def _q(tag: str) -> str:
    return f"{{{NS}}}{tag}"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xsi_type(el) -> str:
    return (el.get(f"{{{XSI}}}type") or "").split(":")[-1]


def _ts_seconds(text: str) -> Optional[float]:
    """An HL7 TS (``YYYYMMDDHHMMSS.UUUU[+ZZZZ]``) as seconds since a fixed epoch."""
    import calendar
    m = re.match(r"^(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\.\d+)?", text or "")
    if not m:
        return None
    y, mo, d, h, mi, s = (int(g) if g else dflt for g, dflt in
                          zip(m.groups()[:6], (0, 1, 1, 0, 0, 0)))
    frac = float(m.group(7)) if m.group(7) else 0.0
    try:
        return calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0)) + frac
    except (ValueError, OverflowError):
        return None


def _ts_iso(text: str) -> Optional[str]:
    m = re.match(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", text or "")
    if not m:
        return None
    return "{}-{}-{}T{}:{}:{}".format(*m.groups())


def _pq(el) -> Optional[float]:
    """A physical quantity in seconds (``value`` with ``unit`` s/ms/us)."""
    if el is None:
        return None
    try:
        v = float(el.get("value"))
    except (TypeError, ValueError):
        return None
    return v * _UNIT_SCALE.get((el.get("unit") or "s").strip(), 1.0)


def _code(el) -> str:
    c = el.find(_q("code")) if el is not None else None
    return (c.get("code") or "").strip() if c is not None else ""


def _lead_name(code: str) -> str:
    return code[len("MDC_ECG_LEAD_"):] if code.startswith("MDC_ECG_LEAD_") else code


def parse_aecg(path: str, max_bytes: int = MAX_BYTES) -> InMemoryRecording:
    import numpy as np
    from defusedxml import ElementTree as DET
    from defusedxml.common import DefusedXmlException
    size = os.path.getsize(path)
    if size > max_bytes:
        raise SignalError(f"{os.path.basename(path)} is {size / 1e6:.0f} MB, over the "
                          f"{max_bytes / 1e6:.0f} MB limit for aECG files")
    try:
        root = DET.parse(path, forbid_dtd=True, forbid_entities=True,
                         forbid_external=True).getroot()
    except DefusedXmlException as e:
        raise SignalError(f"the aECG file was refused: it declares a DTD or entities ({e})")
    except Exception as e:      # ParseError and friends
        raise SignalError(f"the aECG file is not well-formed XML: {e}")
    if _local(root.tag) != "AnnotatedECG" or not root.tag.startswith(f"{{{NS}}}"):
        raise SignalError("not an HL7 aECG file: the root element must be AnnotatedECG "
                          "in the urn:hl7-org:v3 namespace")
    series = None
    for comp in root.findall(_q("component")):
        series = comp.find(_q("series"))
        if series is not None:
            break
    if series is None:
        raise SignalError("the aECG file has no series")

    rec = InMemoryRecording("aecg")
    head_ts: Optional[float] = None
    for ss_comp in series.findall(_q("component")):
        seq_set = ss_comp.find(_q("sequenceSet"))
        if seq_set is None:
            continue
        increment = None
        leads = []
        for comp in seq_set.findall(_q("component")):
            seq = comp.find(_q("sequence"))
            if seq is None:
                continue
            code = _code(seq)
            value = seq.find(_q("value"))
            if value is None:
                continue
            kind = _xsi_type(value)
            if code in ("TIME_ABSOLUTE", "TIME_RELATIVE"):
                increment = _pq(value.find(_q("increment")))
                head = value.find(_q("head"))
                if code == "TIME_ABSOLUTE" and head is not None:
                    head_ts = _ts_seconds(head.get("value") or "")
                    rec.start_time = _ts_iso(head.get("value") or "")
                continue
            if kind != "SLIST_PQ":
                continue
            try:
                origin_el, scale_el = value.find(_q("origin")), value.find(_q("scale"))
                origin = float(origin_el.get("value")) if origin_el is not None else 0.0
                scale = float(scale_el.get("value")) if scale_el is not None else 1.0
            except (TypeError, ValueError):
                raise SignalError(f"aECG lead {code}: origin and scale must be numbers")
            unit = (scale_el.get("unit") if scale_el is not None else "") or \
                   (origin_el.get("unit") if origin_el is not None else "") or ""
            digits_el = value.find(_q("digits"))
            text = (digits_el.text or "") if digits_el is not None else ""
            try:
                digits = np.array(text.split(), dtype=np.float64)
            except ValueError:
                raise SignalError(f"aECG lead {code}: digits must be whitespace-separated numbers")
            leads.append((_lead_name(code) or f"lead {len(leads) + 1}", unit,
                          origin + scale * digits))
        if leads:
            if not increment or increment <= 0:
                raise SignalError("the aECG sequence set has no positive time increment")
            for name, unit, values in leads:
                rec.add_channel(name, values, unit=unit, sampling_rate=1.0 / increment)
            break
    if not rec.channels:
        raise SignalError("the aECG series holds no lead sequences")
    names = [c.name for c in rec.channels]
    for i, c in enumerate(rec.channels):
        if names.count(c.name) > 1:
            c.name = f"{c.name} ({i + 1})"
    rec.annotations = _annotations(series, head_ts, {c.name for c in rec.channels})
    return rec


def _annotations(series, head_ts: Optional[float], channels) -> Dict[str, List[Dict[str, Any]]]:
    intervals, events = [], []
    for subj in series.findall(_q("subjectOf")):
        aset = subj.find(_q("annotationSet"))
        if aset is None:
            continue
        for ann in aset.iter(_q("annotation")):
            label = ""
            value = ann.find(_q("value"))
            if value is not None and value.get("code"):
                label = (value.get("code") or "").strip()
            if not label:
                label = _code(ann)
            if not label:
                continue
            span = _span(ann, head_ts)
            if span is None:
                continue
            start, end, lead = span
            channel = lead if lead in channels else None
            if end is not None and end > start:
                intervals.append({"start": start, "end": end, "label": label,
                                  "channel": channel, "source": "file"})
            else:
                events.append({"time": start, "label": label, "channel": channel,
                               "source": "file"})
    intervals.sort(key=lambda x: (x["start"], x["end"]))
    events.sort(key=lambda x: x["time"])
    return {"intervals": intervals, "events": events}


def _span(ann, head_ts):
    """``(start, end or None, lead or None)`` from an annotation's own ROI."""
    roi = None
    for support in ann.findall(_q("support")):
        roi = support.find(_q("supportingROI"))
        if roi is not None:
            break
    if roi is None:
        return None
    start = end = None
    lead = None
    for comp in roi.findall(_q("component")):
        boundary = comp.find(_q("boundary"))
        if boundary is None:
            continue
        code = _code(boundary)
        value = boundary.find(_q("value"))
        if code.startswith("MDC_ECG_LEAD_"):
            lead = _lead_name(code)
            continue
        if value is None:
            continue
        low, high = value.find(_q("low")), value.find(_q("high"))
        if code == "TIME_ABSOLUTE":
            if head_ts is None:
                continue
            lo = _ts_seconds(low.get("value")) if low is not None else None
            hi = _ts_seconds(high.get("value")) if high is not None else None
            start = lo - head_ts if lo is not None else None
            end = hi - head_ts if hi is not None else None
        elif code == "TIME_RELATIVE":
            start, end = _pq(low), _pq(high)
    if start is None:
        return None
    return (round(start, 6), round(end, 6) if end is not None else None, lead)


def read_aecg(path: str, max_bytes: int = MAX_BYTES) -> InMemoryRecording:
    """Open an HL7 aECG XML file."""
    return parse_aecg(path, max_bytes=max_bytes)
