"""
Music annotation files: JAMS, MIREX-style lab files, and the output of beat
and structure models.

A tiered answer is ``{"annotations": {tier: [{start_time, end_time, label,
value}]}}`` with times in milliseconds (see ``tiered_annotation``). A tier's
``music_role`` decides where it goes:

=========  ==================  ======================================
role       JAMS namespace      lab file line
=========  ==================  ======================================
beat       ``beat``            ``time`` or ``time<TAB>position``
chord      ``chord``           ``start<TAB>end<TAB>chord``
key        ``key_mode``        ``start<TAB>end<TAB>key``
segment    ``segment_open``    ``start<TAB>end<TAB>label``
=========  ==================  ======================================

A beat's JAMS value is its position in the bar, counted from the last
``downbeat`` (1 on the downbeat itself), or null before the first downbeat or
when the tier has no downbeats, which is what JAMS's ``beat`` namespace and
mir_eval's beat loaders read.

Nothing here needs the ``jams`` package: a JAMS file is JSON, written and read
directly.
"""

from __future__ import annotations

import json
import math
from typing import Any, Dict, Iterable, List, Optional, Tuple

JAMS_VERSION = "0.3.4"
NAMESPACE = {"beat": "beat", "chord": "chord", "key": "key_mode", "segment": "segment_open"}
#: JAMS namespaces read on import, and the role each fills.
READ_NAMESPACES = {
    "beat": "beat", "beat_position": "beat",
    "chord": "chord", "chord_harte": "chord",
    "key_mode": "key",
    "segment_open": "segment", "segment_salami_function": "segment",
    "segment_salami_upper": "segment", "segment_salami_lower": "segment",
    "segment_tut": "segment",
}
DOWNBEAT = "downbeat"


def music_tiers(scheme: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The scheme's processed tiers that have a ``music_role``."""
    from potato.server_utils.schemas.tiered_annotation import _process_tiers
    try:
        tiers = _process_tiers([t for t in scheme.get("tiers") or [] if isinstance(t, dict)])
    except ValueError:
        return []
    return [t for t in tiers if t.get("music_role")]


def _seconds(ms: Any) -> Optional[float]:
    try:
        value = float(ms) / 1000.0
    except (TypeError, ValueError):
        return None
    return round(value, 6) if value >= 0 else None


def tier_events(annotations: Dict[str, Any], tier: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A tier's annotations as ``{"time", "duration", "label", "value"}`` in
    seconds, sorted by time; entries without a usable time are left out."""
    out = []
    for ann in (annotations or {}).get(tier["name"]) or []:
        if not isinstance(ann, dict):
            continue
        start, end = _seconds(ann.get("start_time")), _seconds(ann.get("end_time"))
        if start is None:
            continue
        if end is None or end < start or tier.get("point"):
            end = start
        text = ann.get("value") if tier.get("value_type") == "text" else ann.get("label")
        if tier.get("value_type") == "text" and not str(text or "").strip():
            continue       # a chord or key span drawn but not typed yet
        out.append({"time": start, "duration": round(end - start, 6),
                    "label": str(ann.get("label") or ""), "value": str(text or "")})
    out.sort(key=lambda e: e["time"])
    return out


def beat_positions(events: List[Dict[str, Any]]) -> List[Optional[int]]:
    """Each beat's position in its bar (1 on a downbeat), or None before the
    first downbeat. With no downbeat at all, every position is None."""
    out, position = [], None
    for event in events:
        if event["label"] == DOWNBEAT:
            position = 1
        elif position is not None:
            position += 1
        out.append(position)
    return out


def to_jams(scheme: Dict[str, Any], answer: Dict[str, Any], *, duration: Optional[float] = None,
            annotator: str = "", title: str = "",
            identifiers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """One annotator's answer as a JAMS document, one annotation per music tier."""
    annotations = (answer or {}).get("annotations") or {}
    jams_annotations = []
    longest = 0.0
    for tier in music_tiers(scheme):
        role = tier["music_role"]
        events = tier_events(annotations, tier)
        if role == "beat":
            data = [{"time": e["time"], "duration": 0.0, "value": pos, "confidence": None}
                    for e, pos in zip(events, beat_positions(events))]
        else:
            data = [{"time": e["time"], "duration": e["duration"],
                     "value": e["value"] if role in ("chord", "key") else (e["value"] or e["label"]),
                     "confidence": None} for e in events]
        if events:
            longest = max(longest, max(e["time"] + e["duration"] for e in events))
        jams_annotations.append({
            "namespace": NAMESPACE[role],
            "data": data,
            "annotation_metadata": {
                "annotator": {"name": annotator} if annotator else {},
                "annotation_tools": "Potato", "annotation_rules": "", "validation": "",
                "data_source": "manual annotation", "curator": {"name": "", "email": ""},
                "version": "", "corpus": "",
            },
            "sandbox": {"potato_tier": tier["name"]},
            "time": 0, "duration": None,
        })
    total = duration if duration and duration > 0 else (longest or None)
    for ann in jams_annotations:
        ann["duration"] = total
    return {
        "annotations": jams_annotations,
        "file_metadata": {"title": title, "artist": "", "release": "", "duration": total,
                          "identifiers": dict(identifiers or {}), "jams_version": JAMS_VERSION},
        "sandbox": {},
    }


def _fmt(t: float) -> str:
    """Seconds with up to six decimals and no trailing zeros."""
    return f"{t:.6f}".rstrip("0").rstrip(".") or "0"


def to_lab(tier: Dict[str, Any], answer: Dict[str, Any]) -> str:
    """One tier as a MIREX-style lab file (tab-separated, times in seconds)."""
    events = tier_events((answer or {}).get("annotations") or {}, tier)
    lines = []
    if tier.get("music_role") == "beat" or tier.get("point"):
        positions = beat_positions(events)
        with_positions = any(p is not None for p in positions)
        for e, pos in zip(events, positions):
            lines.append(f"{_fmt(e['time'])}\t{pos if pos is not None else 0}"
                         if with_positions else _fmt(e["time"]))
    else:
        for e in events:
            text = e["value"] or e["label"]
            lines.append(f"{_fmt(e['time'])}\t{_fmt(e['time'] + e['duration'])}\t{text}")
    return "\n".join(lines) + ("\n" if lines else "")


# --------------------------------------------------------------------------
# Reading model output and JAMS files into a tiered answer
# --------------------------------------------------------------------------

def _ann(tier: str, i: int, start: float, end: float, label: str, value: str = "") -> Dict[str, Any]:
    return {"id": f"imp-{tier}-{i}", "tier": tier,
            "start_time": round(start * 1000, 3), "end_time": round(end * 1000, 3),
            "label": label, "value": value, "parent_id": None}


def beats_answer(tier: str, beats: Iterable[Tuple[float, bool]]) -> List[Dict[str, Any]]:
    """``(time_s, is_downbeat)`` pairs as point annotations on a beat tier."""
    return [_ann(tier, i, t, t, DOWNBEAT if down else "beat")
            for i, (t, down) in enumerate(sorted(beats))]


def intervals_answer(tier: str, rows: Iterable[Tuple[float, float, str]], *,
                     text: bool) -> List[Dict[str, Any]]:
    """``(start_s, end_s, label)`` rows as interval annotations; on a text tier
    (chords, keys) the label is the value and the tier's name the label."""
    out = []
    for i, (start, end, label) in enumerate(sorted(rows)):
        if end < start:
            continue
        out.append(_ann(tier, i, start, end, tier if text else str(label),
                        str(label) if text else ""))
    return out


def from_jams(doc: Dict[str, Any], tier_names: Dict[str, str]) -> Tuple[Dict[str, list], List[str]]:
    """A JAMS document's annotations as ``{tier: [annotations]}``, with
    warnings. *tier_names* maps a role to the tier that receives it; the
    first annotation of each role is read (a JAMS file may hold several
    annotators' versions; the rest are reported)."""
    if not isinstance(doc, dict):
        raise ValueError("not a JAMS document: the top level is not an object")
    out: Dict[str, list] = {}
    warnings: List[str] = []
    seen = set()
    for annotation in doc.get("annotations") or []:
        if not isinstance(annotation, dict):
            continue
        namespace = annotation.get("namespace")
        role = READ_NAMESPACES.get(namespace)
        if role is None or role not in tier_names:
            warnings.append(f"namespace {namespace!r} has no tier here; left out")
            continue
        if role in seen:
            warnings.append(f"a second {role} annotation ({namespace}) was left out; "
                            f"the first is imported")
            continue
        seen.add(role)
        rows, dropped = _jams_rows(annotation.get("data"))
        if dropped:
            warnings.append(f"{namespace}: {dropped} observation(s) left out (a time or "
                            f"duration that is missing, negative or not finite, or a dense "
                            f"column shorter than the others)")
        tier = tier_names[role]
        if role == "beat":
            beats = []
            for t, _d, value in rows:
                position = value.get("position") if isinstance(value, dict) else value
                beats.append((t, _is_one(position)))
            out[tier] = beats_answer(tier, beats)
        else:
            out[tier] = intervals_answer(
                tier, [(t, t + d, str(v)) for t, d, v in rows if v is not None],
                text=role in ("chord", "key"))
    return out, warnings


def _is_one(value: Any) -> bool:
    try:
        return float(value) == 1.0
    except (TypeError, ValueError):
        return False


def _jams_rows(data: Any) -> Tuple[List[Tuple[float, float, Any]], int]:
    """JAMS observations as ``(time, duration, value)``, and how many were left
    out. Reads the sparse list form (``[{time, duration, value}]``) and the
    dense column form (``{"time": [...], "duration": [...], "value": [...]}``)."""
    rows, dropped = [], 0
    if isinstance(data, dict) and isinstance(data.get("time"), list):
        cols = [data.get(k) if isinstance(data.get(k), list) else [] for k in
                ("time", "duration", "value")]
        if not cols[1]:
            cols[1] = [0.0] * len(cols[0])
        if not cols[2]:
            cols[2] = [None] * len(cols[0])
        dropped += max(len(c) for c in cols) - min(len(c) for c in cols)
        data = [{"time": t, "duration": d, "value": v} for t, d, v in zip(*cols)]
    for obs in data if isinstance(data, list) else []:
        if not isinstance(obs, dict):
            dropped += 1
            continue
        try:
            t, d = float(obs.get("time")), float(obs.get("duration") or 0.0)
        except (TypeError, ValueError):
            dropped += 1
            continue
        if not (math.isfinite(t) and math.isfinite(d)) or t < 0 or d < 0:
            dropped += 1
            continue
        rows.append((t, d, obs.get("value")))
    return rows, dropped


def from_allin1(doc: Dict[str, Any], tier_names: Dict[str, str]) -> Dict[str, list]:
    """The All-In-One Music Structure Analyzer's JSON (``allin1``): beats,
    downbeats and functional segments."""
    if not isinstance(doc, dict):
        raise ValueError("not allin1 output: the top level is not an object")
    out: Dict[str, list] = {}
    if "beat" in tier_names:
        downs = {round(float(t), 4) for t in doc.get("downbeats") or [] if _number(t)}
        out[tier_names["beat"]] = beats_answer(
            tier_names["beat"], [(float(t), round(float(t), 4) in downs)
                                 for t in doc.get("beats") or [] if _number(t)])
    if "segment" in tier_names:
        rows = []
        for seg in doc.get("segments") or []:
            if isinstance(seg, dict) and _number(seg.get("start")) and _number(seg.get("end")):
                rows.append((float(seg["start"]), float(seg["end"]), str(seg.get("label") or "")))
        out[tier_names["segment"]] = intervals_answer(tier_names["segment"], rows, text=False)
    return out


def from_beats_file(text: str, tier: str) -> List[Dict[str, Any]]:
    """A ``.beats`` file (Beat This!, madmom's DBN trackers): one beat per line,
    ``time`` or ``time<TAB>position``, position 1 on a downbeat."""
    beats = []
    for line in text.splitlines():
        parts = line.split()
        if not parts or not _number(parts[0]):
            continue
        beats.append((float(parts[0]), len(parts) > 1 and _is_one(parts[1])))
    return beats_answer(tier, beats)


def from_lab(text: str, tier: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A lab file into one tier: beats (``time [position]``) for a point tier,
    ``start end label`` rows otherwise."""
    if tier.get("point"):
        return from_beats_file(text, tier["name"])
    rows = []
    for line in text.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and _number(parts[0]) and _number(parts[1]):
            rows.append((float(parts[0]), float(parts[1]), parts[2].strip()))
    return intervals_answer(tier["name"], rows, text=tier.get("value_type") == "text")


def _number(value: Any) -> bool:
    """A finite number, or text that reads as one ("nan" and "inf" do not)."""
    if value is None or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def dumps(doc: Dict[str, Any]) -> str:
    return json.dumps(doc, indent=2, ensure_ascii=False)
