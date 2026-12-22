"""
How far two music annotations agree: two annotators, or a model and the
person who corrected it.

The measures are the MIR community's (mir_eval, Raffel et al. ISMIR 2014),
applied per tier role:

- **beat**: F-measure of beats matched within ±70 ms, and the same for
  downbeats. With mir_eval installed, also Cemgil accuracy and the continuity
  scores CMLt and AMLt.
- **segment**: boundary hit-rate F-measure at ±0.5 s and ±3 s. With mir_eval,
  also the pairwise frame-clustering F-measure, which compares section labels.
- **chord**: with mir_eval, duration-weighted accuracy under the ``majmin``
  and ``mirex`` comparisons (the MIREX chord-estimation scores).
- **key**: the share of time the two give the same key (Db:major and C#:major
  are the same key), and with mir_eval the MIREX key score when each gives one
  major or minor key.

The beat and boundary F-measures need no third-party library: events are
matched one-to-one within the window (mir_eval's test, see ``match_count``),
greedily in time order, which for a single window on a line finds a maximum
matching, the count mir_eval's ``match_events`` returns. Measures that need mir_eval are left out, with a
note naming the ``music`` extra, when it is not installed.

A score is None when it is undefined: both annotations empty for an
F-measure, say. An empty reference with a non-empty estimate scores 0.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

BEAT_WINDOW = 0.07
BOUNDARY_WINDOWS = (0.5, 3.0)
MISSING = "install potato-annotation[music] (mir_eval) for this measure"


def _mir_eval():
    try:
        import mir_eval  # noqa: F401
        import numpy  # noqa: F401
        return mir_eval
    except ImportError:
        return None


def match_count(reference: Sequence[float], estimate: Sequence[float], window: float) -> int:
    """How many events can be paired one-to-one within ``window`` seconds.

    A pair is in the window when ``est - window <= ref <= est + window``,
    computed in that order, as mir_eval's ``match_events`` does: at the edge,
    ``abs(ref - est) <= window`` rounds differently (0.95 and 1.02 match
    one way and not the other). Each estimate's window is an interval that
    moves right with the estimate, so pairing greedily in time order finds a
    maximum matching."""
    ref, est = sorted(reference), sorted(estimate)
    i = j = matched = 0
    while i < len(ref) and j < len(est):
        if ref[i] < est[j] - window:
            i += 1
        elif ref[i] > est[j] + window:
            j += 1
        else:
            matched += 1
            i += 1
            j += 1
    return matched


def f_measure(reference: Sequence[float], estimate: Sequence[float],
              window: float) -> Dict[str, Optional[float]]:
    """Precision, recall and F-measure of matched events."""
    if not reference and not estimate:
        return {"precision": None, "recall": None, "f_measure": None}
    hits = match_count(reference, estimate, window)
    precision = hits / len(estimate) if estimate else 0.0
    recall = hits / len(reference) if reference else 0.0
    f = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f_measure": f}


def boundaries(intervals: Sequence[Tuple[float, float]]) -> List[float]:
    """The distinct start and end times of a segmentation."""
    out = sorted({round(t, 6) for start, end in intervals for t in (start, end)})
    return out


def _events(events: List[Dict[str, Any]]):
    times = [e["time"] for e in events]
    downs = [e["time"] for e in events if e.get("label") == "downbeat"]
    return times, downs


def beat_scores(reference: List[Dict[str, Any]], estimate: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Beat and downbeat agreement between two beat tiers' events."""
    ref, ref_down = _events(reference)
    est, est_down = _events(estimate)
    out: Dict[str, Any] = {
        "n_reference": len(ref), "n_estimate": len(est),
        "f_measure": f_measure(ref, est, BEAT_WINDOW)["f_measure"],
        "downbeat_f_measure": (f_measure(ref_down, est_down, BEAT_WINDOW)["f_measure"]
                               if ref_down or est_down else None),
    }
    mir = _mir_eval()
    if mir is None:
        out["note"] = MISSING
        return out
    import numpy as np
    r, e = np.array(sorted(ref)), np.array(sorted(est))
    if len(r) and len(e):
        out["cemgil"] = float(mir.beat.cemgil(r, e)[0])
        if len(r) > 1 and len(e) > 1:
            _cmlc, cmlt, _amlc, amlt = mir.beat.continuity(r, e)
            out["cmlt"], out["amlt"] = float(cmlt), float(amlt)
    return out


def _intervals(events: List[Dict[str, Any]]) -> List[Tuple[float, float, str]]:
    return [(e["time"], e["time"] + e["duration"], e["value"] or e["label"])
            for e in events if e["duration"] > 0]


def segment_scores(reference: List[Dict[str, Any]], estimate: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Boundary and labelling agreement between two section tiers."""
    ref, est = _intervals(reference), _intervals(estimate)
    rb, eb = boundaries([(s, e) for s, e, _ in ref]), boundaries([(s, e) for s, e, _ in est])
    out: Dict[str, Any] = {"n_reference": len(ref), "n_estimate": len(est)}
    for window in BOUNDARY_WINDOWS:
        out[f"boundary_f_{window:g}s"] = f_measure(rb, eb, window)["f_measure"]
    mir = _mir_eval()
    if mir is None:
        out["note"] = MISSING
        return out
    if ref and est:
        # mir_eval's segment measures need both to tile the same span from 0.
        r_iv, r_lab = _contiguous(ref, start=0.0)
        e_iv, e_lab = _contiguous(est, start=0.0, end=r_iv[-1][1])
        import numpy as np
        try:
            _p, _r, f = mir.segment.pairwise(np.array(r_iv), r_lab, np.array(e_iv), e_lab)
            out["pairwise_f"] = float(f)
        except ValueError as exc:  # mir_eval refuses a malformed segmentation
            out["pairwise_note"] = str(exc)
    return out


def _contiguous(rows, start: Optional[float] = None, end: Optional[float] = None):
    """Intervals that tile ``[start, end]`` with no gap or overlap, as mir_eval's
    segment measures need: gaps become an unlabelled ``_`` section, and the
    span is clipped or padded to the reference's."""
    rows = sorted(rows)
    start = rows[0][0] if start is None else start
    end = max(r[1] for r in rows) if end is None else end
    out, labels, cursor = [], [], start
    for s, e, label in rows:
        s, e = max(s, cursor), min(e, end)
        if e <= s:
            continue
        if s > cursor:
            out.append([cursor, s])
            labels.append("_")
        out.append([s, e])
        labels.append(label)
        cursor = e
    if cursor < end:
        out.append([cursor, end])
        labels.append("_")
    return out, labels


def _overlap_share(ref, est, same) -> Optional[float]:
    """The share of the reference's labelled time on which an estimate
    interval covering the same instant satisfies ``same``. Overlapping
    estimate intervals count each instant once, so the share is at most 1."""
    total = sum(e - s for s, e, _ in ref)
    if total <= 0:
        return None
    agree = 0.0
    for rs, re_, rl in ref:
        spans = sorted((max(rs, es), min(re_, ee)) for es, ee, el in est
                       if min(re_, ee) > max(rs, es) and same(rl, el))
        cursor = rs
        for start, end in spans:
            start = max(start, cursor)
            if end > start:
                agree += end - start
                cursor = end
    return agree / total


def chord_scores(reference: List[Dict[str, Any]], estimate: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Duration-weighted chord accuracy (MIREX's measures, through mir_eval)."""
    ref, est = _intervals(reference), _intervals(estimate)
    out: Dict[str, Any] = {"n_reference": len(ref), "n_estimate": len(est),
                           "exact": _overlap_share(ref, est, lambda a, b: a == b)}
    mir = _mir_eval()
    if mir is None:
        out["note"] = MISSING
        return out
    if not ref:
        return out
    import numpy as np
    r_iv, r_lab = _contiguous(ref)
    r_lab = ["N" if l == "_" else l for l in r_lab]
    if est:
        e_iv, e_lab = _contiguous(est, start=r_iv[0][0], end=r_iv[-1][1])
        e_lab = ["N" if l == "_" else l for l in e_lab]
    else:
        e_iv, e_lab = [[r_iv[0][0], r_iv[-1][1]]], ["N"]
    try:
        e_iv, e_lab = mir.util.adjust_intervals(np.array(e_iv), e_lab, r_iv[0][0], r_iv[-1][1],
                                                "N", "N")
        merged, ref_labels, est_labels = mir.util.merge_labeled_intervals(
            np.array(r_iv), r_lab, e_iv, e_lab)
        durations = mir.util.intervals_to_durations(merged)
        for name in ("majmin", "mirex", "root"):
            comparison = getattr(mir.chord, name)(ref_labels, est_labels)
            out[name] = float(mir.chord.weighted_accuracy(comparison, durations))
    except (ValueError, mir.chord.InvalidChordException) as exc:
        out["chord_note"] = str(exc)
    return out


def key_scores(reference: List[Dict[str, Any]], estimate: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Share of time with the same key, and the MIREX key score for one key each."""
    from potato.music.harte import key_pitch_class, normalize_key
    ref = [(s, e, normalize_key(l)) for s, e, l in _intervals(reference)]
    est = [(s, e, normalize_key(l)) for s, e, l in _intervals(estimate)]

    def same(a, b):
        # Db:major and C#:major are one key; N matches only N.
        return a == b or (key_pitch_class(a) is not None and key_pitch_class(a) == key_pitch_class(b))
    out: Dict[str, Any] = {"n_reference": len(ref), "n_estimate": len(est),
                           "same_key": _overlap_share(ref, est, same)}
    mir = _mir_eval()
    if mir is None:
        out["note"] = MISSING
        return out
    if len(ref) == 1 and len(est) == 1:
        def mirex(k):
            if k == "N":
                return "X"
            tonic, _, mode = k.partition(":")
            return f"{tonic} {mode or 'major'}"
        try:
            out["mirex_weighted"] = float(mir.key.weighted_score(mirex(ref[0][2]), mirex(est[0][2])))
        except ValueError as exc:
            out["key_note"] = str(exc)
    return out


SCORERS = {"beat": beat_scores, "segment": segment_scores,
           "chord": chord_scores, "key": key_scores}


def compare(scheme: Dict[str, Any], reference: Dict[str, Any],
            estimate: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Every music tier of two tiered answers compared: ``{tier: scores}``."""
    from potato.music.formats import music_tiers, tier_events
    out = {}
    ref_anns = (reference or {}).get("annotations") or {}
    est_anns = (estimate or {}).get("annotations") or {}
    for tier in music_tiers(scheme):
        scores = SCORERS[tier["music_role"]](tier_events(ref_anns, tier), tier_events(est_anns, tier))
        out[tier["name"]] = dict(scores, role=tier["music_role"])
    return out


def edit_counts(scheme: Dict[str, Any], model: Dict[str, Any],
                corrected: Dict[str, Any]) -> Dict[str, Dict[str, int]]:
    """How much a person changed a model's answer, per music tier: points or
    intervals kept as they were, moved (matched within the role's window but
    not at the same time), relabelled, deleted and added."""
    from potato.music.formats import music_tiers, tier_events
    out = {}
    m_anns = (model or {}).get("annotations") or {}
    c_anns = (corrected or {}).get("annotations") or {}
    for tier in music_tiers(scheme):
        window = BEAT_WINDOW if tier["music_role"] == "beat" else BOUNDARY_WINDOWS[0]
        before, after = tier_events(m_anns, tier), tier_events(c_anns, tier)
        used = set()
        counts = {"kept": 0, "moved": 0, "relabelled": 0, "deleted": 0, "added": 0}
        for b in before:
            best = None
            for j, a in enumerate(after):
                if j in used:
                    continue
                gap = abs(a["time"] - b["time"])
                if gap <= window + 1e-9 and (best is None or gap < best[0]):
                    best = (gap, j)
            if best is None:
                counts["deleted"] += 1
                continue
            used.add(best[1])
            a = after[best[1]]
            same_time = best[0] < 1e-6 and abs(a["duration"] - b["duration"]) < 1e-6
            same_label = (a["value"] or a["label"]) == (b["value"] or b["label"])
            if not same_label:
                counts["relabelled"] += 1
            elif same_time:
                counts["kept"] += 1
            else:
                counts["moved"] += 1
        counts["added"] = len(after) - len(used)
        out[tier["name"]] = counts
    return out
