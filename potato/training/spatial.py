"""Point-cloud cuboids as training targets, and 3D detection scoring.

A ``spatial_annotation`` answer is a list of objects in absolute metres in
the sensor frame (``export/spatial_utils``). The training target is its
``cuboid_3d`` objects, normalized: ``{label, center, size, rotation}``,
rotation a quaternion ``(qx, qy, qz, qw)``. Points, polylines and point
segments are not detection targets.

A sequence trains a single-scan detector on each of its frames: the bundle
gives each frame a row of its own (``<item>@<frame>``) after the split, so a
sequence's frames stay in one split, with that frame's boxes interpolated
between keyframes and moved into the frame's sensor coordinates when the
sequence has ego poses (:func:`sequence_frame_targets`). The frames'
predictions are linked back into tracks by ``tracking3d.track`` and written
as the sequence's answer (:func:`stitch_sequences`).

Held-out scoring is 3D average precision: predictions matched greedily, by
score, to unmatched annotated cuboids of the same label at a volumetric IoU
of at least 0.5 (``iaa.geometry.iou_cuboid_3d``, exact for any rotation),
then VOC-style AP per label, averaged over labels.

Standard library only, apart from what ``iaa.geometry`` uses.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

__all__ = ["spatial_target", "score_cuboids", "client_cuboid", "sequence_frame_targets",
           "stitch_sequences", "SEQUENCES_FILE"]

#: The bundle's list of expanded sequences: ``{instance_id, n_frames, poses}``.
SEQUENCES_FILE = "sequences.jsonl"


def sequence_frame_targets(value_map: Any, n_frames: int,
                           poses: Optional[list] = None) -> Optional[List[List[Dict[str, Any]]]]:
    """A sequence answer as each frame's cuboids, interpolated between
    keyframes, in that frame's sensor coordinates; None when it has none."""
    from potato.export.spatial_sequences import dense_frames
    from potato.media.poses import to_sensor
    from potato.training.vision import blob
    answer = blob(value_map)
    if isinstance(answer, dict):
        answer = answer.get("objects")
    if not isinstance(answer, list):
        return None
    tracked = [o for o in answer if isinstance(o, dict) and o.get("type") == "cuboid_3d"
               and o.get("frame") is not None and o.get("track_id") is not None]
    if not tracked:
        return None
    out: List[List[Dict[str, Any]]] = [[] for _ in range(n_frames)]
    for frame, objects in dense_frames(tracked, n_frames).items():
        for obj in objects:
            if not obj.get("label") or not obj.get("size") or obj.get("center") is None:
                continue
            if poses:
                obj = to_sensor(obj, poses[frame])
            out[frame].append({"label": str(obj["label"]),
                               "center": [float(v) for v in obj["center"]],
                               "size": [float(v) for v in obj["size"]],
                               "rotation": [float(v) for v in obj["rotation"]]})
    return out


def stitch_sequences(bundle, path: str, schema_names) -> int:
    """Add one record per expanded sequence to *path* (predictions.jsonl):
    its frames' boxes linked into tracks. The frames' own records are kept,
    marked ``heldout_only`` and ``frame_of`` the sequence, so held-out scoring
    still reads them per frame while write-back, review and validation see
    only the sequence. Running it again replaces the sequence records it
    wrote; the file is replaced whole, never left half-written. Returns the
    number of sequence records written."""
    import json
    import os
    from potato.training.tracking3d import track
    seq_path = os.path.join(bundle.root, SEQUENCES_FILE)
    if not os.path.isfile(seq_path) or not os.path.isfile(path):
        return 0
    with open(seq_path, encoding="utf-8") as fh:
        parents = {r["instance_id"]: r for r in (json.loads(l) for l in fh if l.strip())}
    records, by_parent = [], {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            record = json.loads(line)
            iid = str(record.get("instance_id"))
            parent, _, frame = iid.rpartition("@")
            if parent in parents and frame.isdigit():
                record["heldout_only"] = True
                record["frame_of"] = parent
                by_parent.setdefault((parent, str(record.get("schema_name"))), {})[
                    int(frame)] = _canonical(record.get("payload"))
            records.append(record)
    # A sequence record from an earlier run is replaced, not kept beside the new.
    records = [r for r in records
               if (str(r.get("instance_id")), str(r.get("schema_name"))) not in by_parent]
    written = 0
    for (parent, schema), frames in sorted(by_parent.items()):
        info = parents[parent]
        detections = [frames.get(k, []) for k in range(int(info["n_frames"]))]
        objects = track(detections, info.get("poses") or None)
        # The mean, as merged tiles have: one weak frame does not sink a drive.
        confs = [o["confidence"] for o in objects if o.get("confidence") is not None]
        records.append({"instance_id": parent, "schema_name": schema, "payload": objects,
                        "confidence": round(sum(confs) / len(confs), 4) if confs else None})
        written += 1
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    os.replace(tmp, path)
    return written


def spatial_target(value_map: Any) -> Optional[List[Dict[str, Any]]]:
    """The answer's labelled cuboids, normalized; None when there are none."""
    from potato.export.spatial_utils import normalize_spatial_object
    from potato.training.vision import blob
    answer = blob(value_map)
    if isinstance(answer, dict):
        answer = answer.get("objects")
    if not isinstance(answer, list):
        return None
    out = []
    for obj in answer:
        if not isinstance(obj, dict) or obj.get("type") != "cuboid_3d":
            continue
        if obj.get("frame") is not None or obj.get("track_id") is not None:
            continue
        canonical = normalize_spatial_object(obj)
        if not canonical or not canonical.get("label") or not canonical.get("size"):
            continue
        out.append({"label": str(canonical["label"]),
                    "center": [float(v) for v in canonical["center"]],
                    "size": [float(v) for v in canonical["size"]],
                    "rotation": [float(v) for v in canonical["rotation"]]})
    return out or None


def client_cuboid(label: str, center: Sequence[float], size: Sequence[float],
                  yaw: float, score: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """A predicted cuboid in the viewer's stored shape, marked as a model's."""
    from potato.export.spatial_utils import to_client_spatial_object
    obj = to_client_spatial_object("cuboid_3d", label, center=center, size=size, yaw=yaw)
    if obj is None:
        return None
    obj["source"] = "model"
    if score is not None:
        obj["confidence"] = round(float(score), 4)
    return obj


def _canonical(payload: Any) -> List[Dict[str, Any]]:
    """Predicted cuboids, from the stored client shape or the target shape."""
    from potato.export.spatial_utils import normalize_spatial_object
    out = []
    for obj in payload if isinstance(payload, list) else []:
        if not isinstance(obj, dict):
            continue
        if "coordinates" in obj:
            if obj.get("type") != "cuboid_3d":
                continue
            canonical = normalize_spatial_object(obj)
            if not canonical or not canonical.get("size"):
                continue
            obj = {"label": canonical["label"], "center": canonical["center"],
                   "size": canonical["size"], "rotation": canonical["rotation"],
                   "confidence": obj.get("confidence")}
        out.append(obj)
    return out


def _average_precision(hits: List[bool], n_truth: int) -> float:
    """VOC all-point AP from matches in descending score order."""
    if not n_truth:
        return 0.0
    precisions, recalls, tp = [], [], 0
    for rank, hit in enumerate(hits, start=1):
        tp += hit
        precisions.append(tp / rank)
        recalls.append(tp / n_truth)
    ap, previous = 0.0, 0.0
    for i, recall in enumerate(recalls):
        if recall > previous:
            ap += (recall - previous) * max(precisions[i:])
            previous = recall
    return ap


def score_cuboids(gold: List[Any], predicted: List[Any],
                  thresholds: Sequence[float] = (0.25, 0.5)) -> Dict[str, float]:
    """3D AP per label at each IoU threshold, mean over labels; F1 at 0.5."""
    from potato.server_utils.iaa.geometry import iou_cuboid_3d
    labels = sorted({t["label"] for target in gold for t in target or []})
    if not labels:
        return {}
    out: Dict[str, float] = {}
    for threshold in thresholds:
        aps, tp_all, fp_all, fn_all = [], 0, 0, 0
        for label in labels:
            scored, n_truth = [], 0
            for target, payload in zip(gold, predicted):
                truths = [t for t in target or [] if t["label"] == label]
                n_truth += len(truths)
                guesses = sorted((p for p in _canonical(payload) if p.get("label") == label),
                                 key=lambda p: -(p.get("confidence") or 0.0))
                taken = set()
                for guess in guesses:
                    best, best_iou = None, threshold
                    for index, truth in enumerate(truths):
                        if index in taken:
                            continue
                        iou = iou_cuboid_3d(truth, guess)
                        if iou >= best_iou:
                            best, best_iou = index, iou
                    if best is not None:
                        taken.add(best)
                    scored.append((guess.get("confidence") or 0.0, best is not None))
                fn_all += len(truths) - len(taken)
            scored.sort(key=lambda s: -s[0])
            hits = [hit for _, hit in scored]
            tp_all += sum(hits)
            fp_all += len(hits) - sum(hits)
            aps.append(_average_precision(hits, n_truth))
            if threshold == 0.5:
                out["ap_3d_50_%s" % label] = aps[-1]
        key = "map_3d_%d" % round(threshold * 100)
        out[key] = sum(aps) / len(aps)
        if threshold == 0.5:
            precision = tp_all / (tp_all + fp_all) if tp_all + fp_all else 0.0
            recall = tp_all / (tp_all + fn_all) if tp_all + fn_all else 0.0
            out.update(precision=precision, recall=recall,
                       f1=2 * precision * recall / (precision + recall)
                       if precision + recall else 0.0)
    return out
