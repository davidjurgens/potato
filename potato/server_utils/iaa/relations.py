"""
Agreement on relations between tracked objects in a video (scene graphs).

Each annotator draws their own tracks, so a track id means nothing across
annotators. The tracks are first matched across annotators the way the
attribute report matches them (``attribute_agreement.track_similarity``:
temporal IoU times the mean box IoU, at 0.5). A relation then becomes
``(subject cluster, predicate, object cluster, start_frame, end_frame)``.

Between two annotators, a relation of A's matches one of B's with the same
subject cluster, predicate and object cluster whose frame range overlaps it
by a temporal IoU of at least ``TIME_MATCH``. Each relation matches at most
once, best overlap first. The report gives:

* ``relation_f1``: mean over annotator pairs of 2 x matched / (A's + B's
  relations), counts pooled over the items both annotated;
* ``relation_f1_ignoring_time``: the same with any frame ranges matching, so
  a gap between the two tells timing disagreement from disagreement about
  what relates to what;
* ``mean_matched_temporal_iou``: the mean frame-range IoU of the relations
  matched ignoring time;
* ``per_predicate``: the pooled F1 for each predicate.

A relation on a track that matched no other annotator's track can only be
unmatched. Tracks without normalized boxes cannot be matched at all, and
are counted in ``n_tracks_unmatchable``.
"""

from __future__ import annotations

from itertools import combinations
from typing import Any, Dict, List, Optional, Tuple

TRACK_MATCH = 0.5
TIME_MATCH = 0.5

Relation = Tuple[int, str, int, int, int]


def _temporal_iou(a: Relation, b: Relation) -> float:
    inter = min(a[4], b[4]) - max(a[3], b[3]) + 1
    if inter <= 0:
        return 0.0
    return inter / (max(a[4], b[4]) - min(a[3], b[3]) + 1)


def _match(a: List[Relation], b: List[Relation], time_match: float) -> List[float]:
    """The temporal IoUs of A's relations matched one-to-one to B's."""
    candidates = []
    for i, ra in enumerate(a):
        for j, rb in enumerate(b):
            if ra[:3] != rb[:3]:
                continue
            iou = _temporal_iou(ra, rb)
            if iou >= time_match:
                candidates.append((iou, i, j))
    candidates.sort(reverse=True)
    used_a, used_b, ious = set(), set(), []
    for iou, i, j in candidates:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        ious.append(iou)
    return ious


def _item_relations(per_user: Dict[str, Any]) -> Tuple[Dict[str, List[Relation]], int]:
    """Each annotator's relations on one item, with tracks as cluster indices."""
    from potato.server_utils.iaa import attribute_agreement as aa
    from potato.server_utils.iaa import geometry_agreement as ga
    from potato.server_utils.schemas.track_relations import relations_of, stored_answer

    canonical: Dict[str, List[dict]] = {}
    unmatchable = 0
    for annotator, stored in per_user.items():
        tracks = stored_answer(stored).get("tracks")
        converted = []
        for track_id, track in (tracks.items() if isinstance(tracks, dict) else []):
            shape = aa.track_canonical(track) if isinstance(track, dict) else None
            if shape is None or not aa.has_normalized_box(track):
                unmatchable += 1
                continue
            shape = dict(shape)
            shape["_id"] = track_id
            converted.append(shape)
        canonical[annotator] = converted
    cluster_of: Dict[Tuple[str, str], int] = {}
    clusters = ga._matched_clusters(canonical, TRACK_MATCH, aa.track_similarity)
    for index, cluster in enumerate(clusters):
        for annotator, shape in cluster.items():
            cluster_of[(annotator, shape["_id"])] = index
    next_index = len(clusters)
    out: Dict[str, List[Relation]] = {}
    for annotator, stored in per_user.items():
        rels = []
        for rel in relations_of(stored):
            ends = []
            for side in ("subject", "object"):
                key = (annotator, rel[side])
                if key not in cluster_of:
                    # A track no one else can match: its own cluster.
                    cluster_of[key] = next_index
                    next_index += 1
                ends.append(cluster_of[key])
            rels.append((ends[0], str(rel["predicate"]), ends[1],
                         rel["start_frame"], rel["end_frame"]))
        out[annotator] = rels
    return out, unmatchable


def relation_agreement(raw_rows: Dict[str, Dict[str, Any]],
                       time_match: float = TIME_MATCH) -> Optional[Dict[str, Any]]:
    """The relation report for ``{item: {annotator: stored value}}``, or None
    when no item has two annotators and a relation between them."""
    pair_counts: Dict[Tuple[str, str], List[int]] = {}
    predicate_counts: Dict[str, List[int]] = {}
    matched_ious: List[float] = []
    n_items = n_relations = unmatchable = 0
    for per_user in raw_rows.values():
        if len(per_user or {}) < 2:
            continue
        rels, unmatched_tracks = _item_relations(per_user)
        unmatchable += unmatched_tracks
        if not any(rels.values()):
            continue
        n_items += 1
        n_relations += sum(len(r) for r in rels.values())
        for a, b in combinations(sorted(rels), 2):
            timed = _match(rels[a], rels[b], time_match)
            untimed = _match(rels[a], rels[b], 0.0)
            matched_ious.extend(untimed)
            counts = pair_counts.setdefault((a, b), [0, 0, 0])
            counts[0] += len(timed)
            counts[1] += len(untimed)
            counts[2] += len(rels[a]) + len(rels[b])
            for predicate in {r[1] for r in rels[a] + rels[b]}:
                pa = [r for r in rels[a] if r[1] == predicate]
                pb = [r for r in rels[b] if r[1] == predicate]
                entry = predicate_counts.setdefault(predicate, [0, 0])
                entry[0] += len(_match(pa, pb, time_match))
                entry[1] += len(pa) + len(pb)
    scored = [c for c in pair_counts.values() if c[2]]
    if not scored:
        return None
    return {
        "relation_f1": round(sum(2 * c[0] / c[2] for c in scored) / len(scored), 4),
        "relation_f1_ignoring_time": round(sum(2 * c[1] / c[2] for c in scored) / len(scored), 4),
        "mean_matched_temporal_iou": (round(sum(matched_ious) / len(matched_ious), 4)
                                      if matched_ious else None),
        "per_predicate": {p: {"relation_f1": round(2 * m / n, 4), "n_relations": n}
                          for p, (m, n) in sorted(predicate_counts.items()) if n},
        "n_items": n_items,
        "n_annotator_pairs": len(scored),
        "n_relations": n_relations,
        "n_tracks_unmatchable": unmatchable,
        "track_match_threshold": TRACK_MATCH,
        "time_match_threshold": time_match,
    }
