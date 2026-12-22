"""
nuScenes-style detection measures for 3D boxes: centre-distance AP, the
true-positive errors, and a detection score built from them, computed as
the nuScenes devkit computes them (``nuscenes.eval.detection``).

nuScenes matches a predicted box to an annotated one by the distance between
their centres on the ground plane, not by volume overlap: at the thresholds
0.5, 1, 2 and 4 m, each prediction, most confident first, takes the nearest
unmatched box of the same class closer than the threshold. Precision is
interpolated at 101 recall points (0 past the highest recall reached), and AP
at a threshold is its mean over the points above 10% recall after taking off
10% precision, rescaled to 0-1. mAP averages AP over the thresholds and the
classes that have annotated boxes (the devkit also counts a configured class
nobody annotated, as 0; classes here come from the data).

The true-positive errors use the matches at 2 m:

* ATE, translation: centre distance on the ground plane, in metres;
* ASE, scale: 1 minus the IoU of the two boxes aligned (same centre and
  heading), so only their sizes differ;
* AOE, orientation: the smallest yaw difference, in radians (modulo pi for
  ``barrier``, which has no front; not measured for ``traffic_cone``).

Per class, each error is the running mean over the matches in confidence
order, read at the same 101 recall points and averaged over those from 10%
recall up to the highest the class reached; a class with no match there
scores 1. The errors are then averaged over the classes.

The nuScenes detection score (NDS) also uses velocity and attribute errors,
which these annotations do not have. ``nds_subset`` is the same formula over
the three errors that exist: (5 mAP + the sum of 1 - min(1, error)) / 8. It
is comparable between runs here, not with published NDS.

A prediction with no score ranks after the scored ones. Boxes with the same
score rank last-given first, as the devkit's sort leaves them.
Distances and yaw differences do not change under a rigid transform, so boxes
can be scored in whatever frame both sides are stored in.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

THRESHOLDS = (0.5, 1.0, 2.0, 4.0)
TP_THRESHOLD = 2.0
MIN_RECALL = 0.1
MIN_PRECISION = 0.1
#: An unscored prediction's confidence on the error curves: above zero, so
#: its matches count, and below any real score.
_UNSCORED = 1e-12
#: Classes whose heading is measured modulo pi, or not at all (the devkit's).
HALF_TURN_CLASSES = ("barrier",)
NO_HEADING_CLASSES = ("traffic_cone",)


def _yaw(q: Sequence[float]) -> float:
    x, y, z, w = q
    return math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))


def _yaw_error(a, b, label: str) -> float:
    if label in NO_HEADING_CLASSES:
        return float("nan")
    period = math.pi if label in HALF_TURN_CLASSES else 2 * math.pi
    d = abs(_yaw(a) - _yaw(b)) % period
    return min(d, period - d)


def _scale_error(a, b) -> float:
    inter = 1.0
    for x, y in zip(a, b):
        inter *= min(float(x), float(y))
    union = math.prod(float(v) for v in a) + math.prod(float(v) for v in b) - inter
    return 1 - inter / union if union else 1.0


def _class_curve(cands, gts, thr: float):
    """Matching at one distance: the 101-point precision and confidence,
    and the matches' errors in confidence order."""
    import numpy as np
    npos = sum(len(v) for v in gts.values())
    used = {key: [False] * len(v) for key, v in gts.items()}
    tp, conf, errors = [], [], {"ate": [], "ase": [], "aoe": [], "conf": []}
    for score, _n, key, b in cands:
        best, best_d = None, math.inf
        for i, g in enumerate(gts.get(key, [])):
            if used[key][i]:
                continue
            d = math.dist(b["center"][:2], g["center"][:2])
            if d < best_d:
                best, best_d = i, d
        hit = best is not None and best_d < thr
        tp.append(1.0 if hit else 0.0)
        conf.append(score)
        if hit:
            used[key][best] = True
            g = gts[key][best]
            errors["ate"].append(best_d)
            errors["ase"].append(_scale_error(b["size"], g["size"]))
            errors["aoe"].append(_yaw_error(b["rotation"], g["rotation"], b["label"]))
            errors["conf"].append(score)
    levels = np.linspace(0, 1, 101)
    if not npos or not errors["ate"]:
        return np.zeros(101), np.zeros(101), None
    tp_c = np.cumsum(tp)
    fp_c = np.cumsum([1.0 - t for t in tp])
    prec = tp_c / (tp_c + fp_c)
    rec = tp_c / npos
    precision = np.interp(levels, rec, prec, right=0)
    confidence = np.interp(levels, rec, np.array(conf), right=0)
    curves = {}
    match_conf = np.array(errors["conf"])
    for name in ("ate", "ase", "aoe"):
        vals = np.array(errors[name], dtype=float)
        if np.isnan(vals).all():
            curves[name] = np.full(101, np.nan)
            continue
        cummean = np.nancumsum(vals) / np.cumsum(~np.isnan(vals)).clip(min=1)
        curves[name] = np.interp(confidence[::-1], match_conf[::-1], cummean[::-1])[::-1]
    return precision, confidence, curves


def _ap(precision) -> float:
    import numpy as np
    first = round(100 * MIN_RECALL) + 1
    p = np.clip(precision[first:] - MIN_PRECISION, 0, None)
    return float(np.mean(p)) / (1 - MIN_PRECISION)


def _tp_error(confidence, curve) -> float:
    import numpy as np
    first = round(100 * MIN_RECALL) + 1
    nonzero = np.nonzero(confidence)[0]
    last = int(nonzero[-1]) if len(nonzero) else 0
    if curve is None or last < first:
        return 1.0
    return float(np.mean(curve[first:last + 1]))


def detection_measures(preds: Dict[Any, List[Dict[str, Any]]],
                       truth: Dict[Any, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """``preds`` and ``truth`` map a key (an item, or an item's frame) to boxes
    ``{label, center, size, rotation, score?}``."""
    import numpy as np
    classes = sorted({b["label"] for bs in truth.values() for b in bs}
                     | {b["label"] for bs in preds.values() for b in bs})
    per_class: Dict[str, Dict[str, Any]] = {}
    for label in classes:
        cands = [(b["score"] if b.get("score") is not None else _UNSCORED, n, key, b)
                 for key, bs in preds.items() for n, b in enumerate(bs) if b["label"] == label]
        # Most confident first. The devkit sorts (score, index) ascending and
        # reverses, so tied boxes (unscored ones among them) come last-given first.
        cands.sort(key=lambda c: (c[0], c[1]), reverse=True)
        gts = {key: [b for b in bs if b["label"] == label] for key, bs in truth.items()}
        n_truth = sum(len(v) for v in gts.values())
        aps, tp_errors = {}, {}
        for thr in THRESHOLDS:
            precision, confidence, curves = _class_curve(cands, gts, thr)
            aps[str(thr)] = _ap(precision)
            if thr == TP_THRESHOLD:
                for name in ("ate", "ase", "aoe"):
                    curve = None if curves is None else curves[name]
                    if name == "aoe" and label in NO_HEADING_CLASSES:
                        tp_errors[name] = None          # never measured, matches or not
                    elif curve is not None and np.isnan(curve).all():
                        tp_errors[name] = None
                    else:
                        tp_errors[name] = _tp_error(confidence, curve)
        per_class[label] = {"ap": aps, "mean_ap": sum(aps.values()) / len(aps),
                            "n_truth": n_truth, "n_predicted": len(cands), **tp_errors}
    scored = [c for c in per_class.values() if c["n_truth"]]
    m_ap = sum(c["mean_ap"] for c in scored) / len(scored) if scored else None
    tp = {}
    for name in ("ate", "ase", "aoe"):
        vals = [c[name] for c in scored if c.get(name) is not None]
        tp[name] = sum(vals) / len(vals) if vals else None
    nds = None
    if m_ap is not None and all(v is not None for v in tp.values()):
        nds = (5 * m_ap + sum(max(0.0, 1 - v) for v in tp.values())) / 8
    return {"mAP": m_ap, "per_class": per_class, "ate": tp["ate"], "ase": tp["ase"],
            "aoe": tp["aoe"], "nds_subset": nds, "thresholds_m": list(THRESHOLDS)}


#: nuScenes tracking: MOTAR is read at this many recall levels from MIN_RECALL to 1.
TRACKING_THRESHOLDS = 40


def _motar(counts: Dict[str, int]) -> Optional[float]:
    p = counts["reference"]
    matches = p - counts["misses"]
    recall = matches / p if p else 0.0
    if not recall:
        return None
    errors = counts["misses"] + counts["id_switches"] + counts["extra"]
    return max(0.0, 1 - (errors - (1 - recall) * p) / (recall * p))


def tracking_measures(preds: Dict[Any, List[Dict[str, Any]]],
                      truth: Dict[Any, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """AMOTA, as the nuScenes tracking benchmark computes it, per class and
    averaged over classes.

    ``preds`` and ``truth`` map ``(item, frame)`` to boxes that carry a
    ``track_id`` (unique within the item) and, for predictions, a ``score``.
    Boxes match at a centre distance under 2 m on the ground plane, tracks
    are followed frame to frame (CLEAR MOT), and the prediction scores give
    40 thresholds, one for each recall level from 0.1 to 1. At each, MOTAR =
    max(0, 1 - (IDS + FP + FN - (1 - r) P) / (r P)), with r the recall reached
    and P the annotated boxes; a recall level no threshold reaches scores 0.
    AMOTA is MOTAR's mean over the 40 levels. The levels are rounded to 12
    places, so a level that falls exactly on k/n is not lost to float noise
    (the devkit does not round, and differs there by up to 0.004).
    Predictions without a score all score 0, so every threshold is the same
    and AMOTA is MOTAR at full recall."""
    import numpy as np
    from potato.server_utils.iaa.identity import clear_mot

    def sim(a, b):
        return TP_THRESHOLD - math.dist(a["center"][:2], b["center"][:2])

    def frames_of(boxes_by_key, label, min_score=None):
        out: Dict[Any, List] = {}
        for key, boxes in boxes_by_key.items():
            for n, b in enumerate(boxes):
                if b["label"] != label:
                    continue
                if min_score is not None and (b.get("score") or 0.0) < min_score:
                    continue
                # A box with no track is a track of its own, not one shared
                # with every other untracked box on the item.
                tid = b.get("track_id")
                track = (key[0], tid) if tid not in (None, "") else (key, "untracked", n)
                out.setdefault(key, []).append((track, b))
        return out

    classes = sorted({b["label"] for bs in truth.values() for b in bs})
    per_class: Dict[str, Dict[str, Any]] = {}
    levels = np.linspace(MIN_RECALL, 1, TRACKING_THRESHOLDS).round(12)
    for label in classes:
        gt = frames_of(truth, label)
        n_gt = sum(len(v) for v in gt.values())
        matched: List[Dict[str, Any]] = []
        clear_mot(gt, frames_of(preds, label), sim, 1e-12, matched_out=matched)
        scores = np.sort(np.array([m.get("score") or 0.0 for m in matched]))[::-1]
        motars = []
        if len(scores) and n_gt:
            rec = np.arange(1, len(scores) + 1) / n_gt
            thresholds = np.interp(levels, rec, scores, right=0)
            thresholds[levels > rec.max() + 1e-12] = np.nan
            for t in thresholds:
                if np.isnan(t):
                    motars.append(0.0)
                    continue
                counts = clear_mot(gt, frames_of(preds, label, t), sim, 1e-12)
                motars.append(_motar(counts) or 0.0)
        else:
            motars = [0.0] * TRACKING_THRESHOLDS
        per_class[label] = {"amota": float(np.mean(motars)), "n_truth": n_gt}
    amota = (sum(c["amota"] for c in per_class.values()) / len(per_class)
             if per_class else None)
    return {"amota": amota, "per_class": per_class}


def boxes_by_frame(value: Any, scores: Sequence[Any] = ()) -> Dict[Any, List[Dict[str, Any]]]:
    """A stored spatial answer as boxes per frame: ``{None: [...]}`` for a
    single cloud, ``{frame: [...]}`` for a sequence (interpolated between
    keyframes, each box scored by its track's mean confidence)."""
    from potato.export.spatial_sequences import dense_frames
    from potato.export.spatial_utils import normalize_spatial_object
    raw = [o for o in (value or []) if isinstance(o, dict)]
    # Scores line up with the answer's objects (a family's object
    # confidences), or ride on the objects themselves.
    scored = [(o, scores[i] if i < len(scores) and scores[i] is not None
               else o.get("confidence")) for i, o in enumerate(raw)]
    scored = [(_stored(o), sc) for o, sc in scored if o.get("type") == "cuboid_3d"]
    scored = [(o, sc) for o, sc in scored if o is not None]
    objs = [o for o, _sc in scored]
    if any(o.get("frame") is not None and o.get("track_id") is not None for o in objs):
        track_scores: Dict[str, List[float]] = {}
        for o, sc in scored:
            if sc is not None:
                track_scores.setdefault(str(o.get("track_id")), []).append(float(sc))
        n = max(int(o.get("frame") or 0) for o in objs) + 1
        out: Dict[Any, List[Dict[str, Any]]] = {}
        for frame, boxes in dense_frames(objs, n).items():
            for b in boxes:
                if b.get("center") is None or not b.get("size"):
                    continue
                s = track_scores.get(str(b.get("track_id")))
                out.setdefault(frame, []).append({
                    "label": str(b.get("label")), "center": b["center"], "size": b["size"],
                    "rotation": b["rotation"], "score": sum(s) / len(s) if s else None,
                    "track_id": (str(b["track_id"]) if b.get("track_id") not in (None, "")
                                 else None)})
        return out
    boxes = []
    for o, score in scored:
        c = normalize_spatial_object(o)
        if not c or c.get("center") is None or not c.get("size"):
            continue
        boxes.append({"label": str(c.get("label")), "center": c["center"], "size": c["size"],
                      "rotation": c["rotation"], "score": score})
    return {None: boxes}


def _stored(o: Dict[str, Any]):
    """A box in the stored shape (``coordinates``), from that shape or from
    the canonical one a family reads answers into."""
    if "coordinates" in o:
        return o
    if o.get("center") is None or not o.get("size"):
        return None
    out = {k: o[k] for k in ("type", "label", "frame", "track_id", "attributes") if k in o}
    out["coordinates"] = {"center": list(o["center"]), "size": list(o["size"]),
                          "rotation": list(o.get("rotation") or (0.0, 0.0, 0.0, 1.0))}
    return out
