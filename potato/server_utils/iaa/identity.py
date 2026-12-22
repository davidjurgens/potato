"""
Identity agreement between two annotators' tracks: MOTA, IDF1, ID switches.

Frame-by-frame matching (the spatial and video reports) says whether two
annotators boxed the same things on each frame. It cannot see an identity
error: annotator A tracks two pedestrians who cross, B swaps their ids where
they cross, and every frame still matches. The multi-object-tracking
measures can, and here they are computed between two annotators:

* **MOTA** = 1 - (misses + extra objects + ID switches) / reference
  object-frames. Matching is per frame at the report's IoU threshold. A pair
  matched on an earlier frame stays matched while it still clears the
  threshold (CLEAR MOT, Bernardin and Stiefelhagen 2008), and a reference
  track matched to a different track than last time is an ID switch.
* **IDF1** = 2 IDTP / (A's object-frames + B's object-frames), where IDTP is
  the number of object-frames matched under the one-to-one assignment of A's
  tracks to B's that maximizes it (Ristani et al. 2016).
* **HOTA** = the geometric mean of detection accuracy (DetA: matched
  object-frames over matched + unmatched on either side) and association
  accuracy (AssA: for each match, how much of the two tracks' lives they are
  matched to each other), averaged over overlap thresholds 0.05 to 0.95
  (Luiten et al. 2021). It splits a disagreement into "did not box the same
  things" and "boxed them but linked them into different tracks".

Neither annotator is ground truth. MOTA and the ID switch count depend on
which side is the reference, so both directions are counted and pooled. IDF1
is the same either way.

A track's objects are given per frame, already interpolated between
keyframes, as ``{frame: [(track_id, object), ...]}``.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

Frames = Dict[int, List[Tuple[str, Any]]]
Similarity = Callable[[Any, Any], float]


def _frame_scores(a: Frames, b: Frames, similarity: Similarity) -> Dict[int, List[List[float]]]:
    """Every frame's a-by-b similarity matrix, computed once.

    The two CLEAR MOT directions and IDTP all read these; computing the
    similarity in each of them tripled the cost, which at KITTI scale (a
    hundred frames of forty cars) is seconds per annotator pair.
    """
    return {frame: [[similarity(obj_a, obj_b) for _tb, obj_b in b[frame]]
                    for _ta, obj_a in a[frame]]
            for frame in set(a) & set(b)}


def _transpose(scores: Dict[int, List[List[float]]], rows: Frames) -> Dict[int, List[List[float]]]:
    out = {}
    for frame, matrix in scores.items():
        width = len(rows.get(frame, []))
        out[frame] = [list(column) for column in zip(*matrix)] if matrix else [[] for _ in range(width)]
    return out


def clear_mot(reference: Frames, other: Frames, similarity: Similarity,
              threshold: float, scores: Optional[Dict[int, List[List[float]]]] = None,
              matched_out: Optional[List[Any]] = None) -> Dict[str, int]:
    """Misses, extra objects and ID switches with ``reference`` as the truth.

    ``scores``: precomputed reference-by-other matrices (``_frame_scores``).
    ``matched_out``: when given, each matched ``other`` object is appended.
    """
    from potato.server_utils.iaa.geometry import match_instances

    if scores is None:
        scores = _frame_scores(reference, other, similarity)
    partner: Dict[str, str] = {}
    counts = {"reference": 0, "misses": 0, "extra": 0, "id_switches": 0}
    for frame in sorted(set(reference) | set(other)):
        ref_here, other_here = reference.get(frame, []), other.get(frame, [])
        counts["reference"] += len(ref_here)
        matrix = scores.get(frame)
        index_of = {track: j for j, (track, _obj) in enumerate(other_here)}
        matched: Dict[int, int] = {}
        for i, (track, _obj) in enumerate(ref_here):
            j = index_of.get(partner.get(track))
            if (j is not None and j not in matched.values()
                    and matrix[i][j] >= threshold):
                matched[i] = j
        rest_ref = [i for i in range(len(ref_here)) if i not in matched]
        taken = set(matched.values())
        rest_other = [j for j in range(len(other_here)) if j not in taken]
        pairs, _a, _b = match_instances(rest_ref, rest_other, threshold,
                                        sim_fn=lambda i, j: matrix[i][j])
        for a, b, _score in pairs:
            i, j = rest_ref[a], rest_other[b]
            track, other_track = ref_here[i][0], other_here[j][0]
            if track in partner and partner[track] != other_track:
                counts["id_switches"] += 1
            partner[track] = other_track
            matched[i] = j
        counts["misses"] += len(ref_here) - len(matched)
        counts["extra"] += len(other_here) - len(matched)
        if matched_out is not None:
            matched_out.extend(other_here[j][1] for j in matched.values())
    return counts


def _max_assignment(weights: List[List[int]]) -> int:
    """The largest total weight of a one-to-one assignment of rows to columns."""
    if not weights or not weights[0]:
        return 0
    try:
        from scipy.optimize import linear_sum_assignment  # type: ignore
        rows, cols = linear_sum_assignment([[-w for w in row] for row in weights])
        return int(sum(weights[r][c] for r, c in zip(rows.tolist(), cols.tolist())))
    except ImportError:
        order = sorted(((w, r, c) for r, row in enumerate(weights)
                        for c, w in enumerate(row) if w > 0), reverse=True)
        used_r, used_c, total = set(), set(), 0
        for w, r, c in order:
            if r not in used_r and c not in used_c:
                used_r.add(r)
                used_c.add(c)
                total += w
        return total


def id_true_positives(a: Frames, b: Frames, similarity: Similarity, threshold: float,
                      scores: Optional[Dict[int, List[List[float]]]] = None) -> int:
    """IDTP: object-frames matched under the best track-to-track assignment."""
    if scores is None:
        scores = _frame_scores(a, b, similarity)
    tracks_a = sorted({t for objs in a.values() for t, _o in objs})
    tracks_b = sorted({t for objs in b.values() for t, _o in objs})
    row = {t: i for i, t in enumerate(tracks_a)}
    col = {t: j for j, t in enumerate(tracks_b)}
    weights = [[0] * len(tracks_b) for _ in tracks_a]
    for frame, matrix in scores.items():
        for i, (track_a, _oa) in enumerate(a[frame]):
            for j, (track_b, _ob) in enumerate(b[frame]):
                if matrix[i][j] >= threshold:
                    weights[row[track_a]][col[track_b]] += 1
    return _max_assignment(weights)


ALPHAS = [round(0.05 * k, 2) for k in range(1, 20)]      # 0.05 ... 0.95


def _assign(score):
    """Row-to-column pairs maximising the total score (Hungarian when scipy is
    there, greedy best-first otherwise)."""
    if not score or not score[0]:
        return []
    try:
        from scipy.optimize import linear_sum_assignment
        rows, cols = linear_sum_assignment([[-v for v in row] for row in score])
        return [(r, c) for r, c in zip(rows.tolist(), cols.tolist()) if score[r][c] > 0]
    except ImportError:
        order = sorted(((score[i][j], i, j) for i in range(len(score))
                        for j in range(len(score[0]))), reverse=True)
        used_r, used_c, out = set(), set(), []
        for s, i, j in order:
            if s <= 0 or i in used_r or j in used_c:
                continue
            used_r.add(i)
            used_c.add(j)
            out.append((i, j))
        return out


def hota(a, b, similarity, scores=None):
    """HOTA between two annotators' tracks (Luiten et al. 2021), with its
    detection (DetA) and association (AssA) parts, averaged over the
    localisation thresholds 0.05 to 0.95.

    Symmetric: neither side is ground truth. Counts are returned so pairs can
    be pooled (``hota_report``)."""
    scores = scores if scores is not None else {
        f: [[similarity(oa, ob) for _t, ob in b[f]] for _t, oa in a[f]]
        for f in set(a) & set(b)}
    ids_a = sorted({t for v in a.values() for t, _o in v})
    ids_b = sorted({t for v in b.values() for t, _o in v})
    ia = {t: k for k, t in enumerate(ids_a)}
    ib = {t: k for k, t in enumerate(ids_b)}
    count_a = [0] * len(ids_a)
    count_b = [0] * len(ids_b)
    for v in a.values():
        for t, _o in v:
            count_a[ia[t]] += 1
    for v in b.values():
        for t, _o in v:
            count_b[ib[t]] += 1
    # How much each pair of tracks overlaps over the whole sequence, which
    # weights the per-frame matching towards consistent identities.
    potential = [[0.0] * len(ids_b) for _ in ids_a]
    for f, sim in scores.items():
        if not sim or not sim[0]:
            continue
        row_sum = [sum(r) for r in sim]
        col_sum = [sum(sim[i][j] for i in range(len(sim))) for j in range(len(sim[0]))]
        for i, (ta, _o) in enumerate(a[f]):
            for j, (tb, _p) in enumerate(b[f]):
                denom = row_sum[i] + col_sum[j] - sim[i][j]
                if denom > 1e-12:
                    potential[ia[ta]][ib[tb]] += sim[i][j] / denom
    gas = [[potential[i][j] / max(1e-12, count_a[i] + count_b[j] - potential[i][j])
            for j in range(len(ids_b))] for i in range(len(ids_a))]
    tp = {al: 0 for al in ALPHAS}
    matches = {al: {} for al in ALPHAS}
    for f, sim in scores.items():
        if not sim or not sim[0]:
            continue
        rows_t = [ia[t] for t, _o in a[f]]
        cols_t = [ib[t] for t, _o in b[f]]
        score = [[gas[rows_t[i]][cols_t[j]] * sim[i][j] for j in range(len(cols_t))]
                 for i in range(len(rows_t))]
        for i, j in _assign(score):
            for al in ALPHAS:
                if sim[i][j] >= al - 1e-10:
                    tp[al] += 1
                    key = (rows_t[i], cols_t[j])
                    matches[al][key] = matches[al].get(key, 0) + 1
    total_a, total_b = sum(count_a), sum(count_b)
    out = {"alphas": {}}
    for al in ALPHAS:
        ass_sum = sum(m * m / max(1, count_a[i] + count_b[j] - m)
                      for (i, j), m in matches[al].items())
        out["alphas"][al] = {"tp": tp[al], "fn": total_a - tp[al], "fp": total_b - tp[al],
                             "ass_sum": ass_sum}
    return out


def hota_report(pairs):
    """HOTA, DetA and AssA pooled over annotator pairs, averaged over the
    thresholds (TrackEval pools counts over sequences, then averages)."""
    import math
    pooled = {al: {"tp": 0, "fn": 0, "fp": 0, "ass_sum": 0.0} for al in ALPHAS}
    for pair in pairs:
        for al, c in pair["alphas"].items():
            for k in pooled[al]:
                pooled[al][k] += c[k]
    hs, ds, as_ = [], [], []
    for al in ALPHAS:
        c = pooled[al]
        det = c["tp"] / max(1, c["tp"] + c["fn"] + c["fp"])
        ass = c["ass_sum"] / max(1, c["tp"])
        hs.append(math.sqrt(det * ass))
        ds.append(det)
        as_.append(ass)
    n = len(ALPHAS)
    return {"hota": sum(hs) / n, "deta": sum(ds) / n, "assa": sum(as_) / n}


def pair_counts(a: Frames, b: Frames, similarity: Similarity,
                threshold: float) -> Dict[str, Any]:
    """Everything the report pools, for one pair of annotators on one item.

    The similarity runs once per object pair on a shared frame.
    """
    scores = _frame_scores(a, b, similarity)
    return {"a_as_reference": clear_mot(a, b, similarity, threshold, scores),
            "b_as_reference": clear_mot(b, a, similarity, threshold, _transpose(scores, b)),
            "idtp": id_true_positives(a, b, similarity, threshold, scores),
            "hota": hota(a, b, similarity, scores),
            "object_frames": (sum(len(v) for v in a.values())
                              + sum(len(v) for v in b.values()))}


def identity_report(pairs: Iterable[Dict[str, Any]], threshold: float) -> Dict[str, Any]:
    """MOTA, IDF1 and ID switches pooled over annotator pairs.

    Pooled over object-frames, as the tracking benchmarks pool over
    sequences, so a long sequence weighs more than a short one. ``id_switches``
    is per direction (the two directions' total halved).
    """
    pairs = list(pairs)
    reference = errors = switches = idtp = object_frames = 0
    for pair in pairs:
        for side in ("a_as_reference", "b_as_reference"):
            counts = pair[side]
            reference += counts["reference"]
            errors += counts["misses"] + counts["extra"] + counts["id_switches"]
            switches += counts["id_switches"]
        idtp += pair["idtp"]
        object_frames += pair["object_frames"]
    if not pairs or not object_frames:
        return {"n_pairs": len(pairs), "match_iou": threshold,
                "note": "No pair of annotators has tracks on the same item yet."}
    out = {"mota": 1.0 - errors / reference if reference else None,
            "idf1": 2.0 * idtp / object_frames,
            "id_switches": switches / 2.0,
            "n_pairs": len(pairs),
            "n_object_frames": object_frames,
            "match_iou": threshold}
    if all("hota" in p for p in pairs):
        out.update(hota_report([p["hota"] for p in pairs]))
    return out


def video_track_frames(tracks: List[dict]) -> Frames:
    """A video_annotation value's tracks as normalized boxes on every frame."""
    from potato.server_utils.iaa.attribute_agreement import _box_at, track_canonical

    out: Frames = {}
    for index, track in enumerate(tracks):
        canonical = track_canonical(track)
        if canonical is None:
            continue
        # Position as well as id: two tracks saved under one id (a hand-edited
        # or merged file) are still two tracks, and keyed by id alone each
        # frame would count an ID switch between them.
        track_id = f"{index}:{track.get('id') or ''}"
        for frame in range(canonical["start"], canonical["end"] + 1):
            box = _box_at(canonical["frames"], frame)
            if box:
                out.setdefault(frame, []).append((track_id, box))
    return out


def video_identity(rows: Dict[str, Dict[str, Any]], threshold: float = 0.5
                   ) -> Optional[Dict[str, Any]]:
    """The identity report for a video_annotation scheme, or None with no tracks."""
    import itertools
    from potato.server_utils.iaa.attribute_agreement import _iou, track_objects

    pairs = []
    any_tracks = False
    for per_user in rows.values():
        frames = {uid: video_track_frames(track_objects(v)) for uid, v in per_user.items()}
        # An annotator with no tracks on an item someone else tracked is
        # paired too: every one of the other's object-frames is a miss.
        if not any(frames.values()):
            continue
        any_tracks = True
        for (_ua, a), (_ub, b) in itertools.combinations(sorted(frames.items()), 2):
            pairs.append(pair_counts(a, b, _iou, threshold))
    if not any_tracks:
        return None
    return identity_report(pairs, threshold)
