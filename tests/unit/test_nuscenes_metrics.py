"""nuScenes-style centre-distance AP, TP errors and the NDS subset, against
hand-worked cases."""

import math

import pytest

from potato.server_utils.iaa.nuscenes_metrics import boxes_by_frame, detection_measures


def box(x, y=0.0, label="car", size=(4, 2, 1.5), yaw=0.0, score=None):
    b = {"label": label, "center": [x, y, 0.0], "size": list(size),
         "rotation": [0, 0, math.sin(yaw / 2), math.cos(yaw / 2)]}
    if score is not None:
        b["score"] = score
    return b


def test_a_perfect_prediction():
    m = detection_measures({"a": [box(10)]}, {"a": [box(10)]})
    assert m["mAP"] == pytest.approx(1.0)
    assert (m["ate"], m["ase"], m["aoe"]) == (0.0, 0.0, 0.0)
    assert m["nds_subset"] == pytest.approx(1.0)


def test_a_box_1_5_m_off_matches_only_at_2_and_4_m():
    m = detection_measures({"a": [box(11.5)]}, {"a": [box(10)]})
    assert m["per_class"]["car"]["ap"] == pytest.approx(
        {"0.5": 0.0, "1.0": 0.0, "2.0": 1.0, "4.0": 1.0})
    assert m["mAP"] == pytest.approx(0.5)
    assert m["ate"] == pytest.approx(1.5)
    # (5 * 0.5 + (1 - 1) + (1 - 0) + (1 - 0)) / 8
    assert m["nds_subset"] == pytest.approx(4.5 / 8)


def test_scale_and_orientation_errors():
    m = detection_measures({"a": [box(10, size=(4, 2, 1), yaw=0.5)]},
                           {"a": [box(10, size=(2, 2, 1), yaw=-0.25)]})
    # Aligned IoU: 4 / (8 + 4 - 4) = 0.5.
    assert m["ase"] == pytest.approx(0.5)
    assert m["aoe"] == pytest.approx(0.75)


def test_a_confident_false_positive_costs_precision_and_labels_never_match():
    m = detection_measures({"a": [box(30, score=0.9), box(10, score=0.5)],
                            "b": [box(5, label="truck", score=0.8)]},
                           {"a": [box(10)], "b": [box(5)]})
    car = m["per_class"]["car"]
    assert 0 < car["mean_ap"] < 1.0
    assert m["per_class"]["truck"]["n_truth"] == 0     # truck predicted, car annotated


def test_a_sequence_is_scored_frame_by_frame_with_its_tracks_score():
    stored = [{"type": "cuboid_3d", "label": "car", "frame": 0, "track_id": "t",
               "confidence": 0.8, "coordinates": {"center": [0, 0, 0], "size": [4, 2, 1.5],
                                                 "rotation": [0, 0, 0, 1]}},
              {"type": "cuboid_3d", "label": "car", "frame": 2, "track_id": "t",
               "confidence": 0.6, "coordinates": {"center": [4, 0, 0], "size": [4, 2, 1.5],
                                                 "rotation": [0, 0, 0, 1]}}]
    frames = boxes_by_frame(stored)
    assert sorted(frames) == [0, 1, 2]
    assert frames[1][0]["center"][0] == pytest.approx(2.0)       # interpolated
    assert frames[1][0]["score"] == pytest.approx(0.7)


def test_precision_is_interpolated_between_recall_points_as_the_devkit_does():
    # A confident miss, then the hit: (recall, precision) goes (0, 0) to
    # (1, 0.5), and the devkit interpolates linearly, so precision is 0.5 r.
    # Above the 10% floor that is 0.005 k - 0.1 for k = 21..100 (sum 16.2),
    # averaged over the 90 points above 10% recall and rescaled: 0.18 / 0.9.
    # An envelope (best precision at recall >= r) would give 4/9 instead.
    m = detection_measures({"a": [box(30, score=0.9), box(10, score=0.5)]}, {"a": [box(10)]})
    assert m["per_class"]["car"]["ap"]["2.0"] == pytest.approx(0.2)


def test_matching_is_strictly_closer_than_the_threshold():
    m = detection_measures({"a": [box(12.0)]}, {"a": [box(10)]})
    assert m["per_class"]["car"]["ap"]["2.0"] == 0.0
    assert m["per_class"]["car"]["ap"]["4.0"] == pytest.approx(1.0)


def test_errors_are_per_class_then_averaged_and_an_unmatched_class_scores_one():
    # car: one match 1 m off. truck: annotated, predicted 10 m away, no match.
    m = detection_measures({"a": [box(11, score=0.9), box(50, label="truck", score=0.9)]},
                           {"a": [box(10), box(30, label="truck")]})
    assert m["per_class"]["car"]["ate"] == pytest.approx(1.0)
    assert m["per_class"]["truck"]["ate"] == 1.0
    assert m["ate"] == pytest.approx(1.0) and m["ase"] == pytest.approx(0.5)


def test_errors_follow_the_confidence_order():
    # Two cars, both matched: the confident one 0.2 m off, the other 1.8 m,
    # so the running mean is 0.2 at confidence 0.9 and 1.0 at 0.4. Up to
    # recall 0.5 the confidence is 0.9 (error 0.2); from 0.5 to 1 both run
    # linearly, the error from 0.2 to 1.0, a mean of 0.2 + 0.8 * 25.5 / 50.
    # Over recall 0.11..1.00: (40 * 0.2 + 50 * 0.608) / 90.
    m = detection_measures({"a": [box(10.2, score=0.9)], "b": [box(11.8, score=0.4)]},
                           {"a": [box(10)], "b": [box(10)]})
    assert m["ate"] == pytest.approx((40 * 0.2 + 50 * 0.608) / 90)
    # In the other confidence order the same two matches read differently.
    flipped = detection_measures({"a": [box(10.2, score=0.4)], "b": [box(11.8, score=0.9)]},
                                 {"a": [box(10)], "b": [box(10)]})
    assert flipped["ate"] > m["ate"]


def test_a_barrier_has_no_front_and_a_cone_no_heading():
    flipped = detection_measures({"a": [box(10, label="barrier", yaw=math.pi)]},
                                 {"a": [box(10, label="barrier")]})
    assert flipped["aoe"] == pytest.approx(0.0, abs=1e-9)
    cone = detection_measures({"a": [box(10, label="traffic_cone", yaw=1.0)]},
                              {"a": [box(10, label="traffic_cone")]})
    assert cone["aoe"] is None and cone["per_class"]["traffic_cone"]["aoe"] is None
    # A cone nobody matched is not scored 1 on heading either.
    missed = detection_measures({"a": [box(30, label="traffic_cone")]},
                                {"a": [box(10, label="traffic_cone")]})
    assert missed["per_class"]["traffic_cone"]["aoe"] is None
    assert missed["per_class"]["traffic_cone"]["ate"] == 1.0


def test_tied_scores_rank_last_given_first_as_in_the_devkit():
    # Two boxes at the same score, the first a miss, the second a hit. The
    # devkit ranks the second first: recall reaches 1 at precision 1, and the
    # miss after it repeats recall 1 at precision 0.5, which np.interp reads
    # at the last point: (89 * 1 + 4/9) / 90. The given order would score 0.2.
    m = detection_measures({"a": [box(30, score=0.5), box(10, score=0.5)]}, {"a": [box(10)]})
    assert m["per_class"]["car"]["ap"]["2.0"] == pytest.approx((89 + 4 / 9) / 90)


def _track(track, frames, x=10.0, score=None, label="car", item="i"):
    return {(item, f): [dict(box(x, label=label, score=score), track_id=track)] for f in frames}


def _merge(*parts):
    out = {}
    for part in parts:
        for k, v in part.items():
            out.setdefault(k, []).extend(v)
    return out


def test_amota_of_a_perfect_track_is_one():
    from potato.server_utils.iaa.nuscenes_metrics import tracking_measures
    m = tracking_measures(_track("p", range(5), score=0.9), _track("g", range(5)))
    assert m["amota"] == pytest.approx(1.0)


def test_an_id_switch_costs_one_box_of_four():
    from potato.server_utils.iaa.nuscenes_metrics import tracking_measures
    preds = _merge(_track("p1", [0, 1], score=0.9), _track("p2", [2, 3], score=0.9))
    m = tracking_measures(preds, _track("g", range(4)))
    assert m["amota"] == pytest.approx(0.75)


def test_recall_levels_a_tracker_never_reaches_score_zero():
    from potato.server_utils.iaa.nuscenes_metrics import TRACKING_THRESHOLDS, tracking_measures
    import numpy as np
    m = tracking_measures(_track("p", [0, 1], score=0.9), _track("g", range(4)))
    reached = int((np.linspace(0.1, 1, TRACKING_THRESHOLDS).round(12) <= 0.5).sum())
    assert reached == 18
    assert m["amota"] == pytest.approx(reached / TRACKING_THRESHOLDS)


def test_a_confident_false_track_counts_and_a_doubtful_one_does_not():
    from potato.server_utils.iaa.nuscenes_metrics import tracking_measures
    gt = _track("g", range(4))
    good = _track("p", range(4), score=0.9)
    doubtful = tracking_measures(_merge(good, _track("f", [0], x=50, score=0.5)), gt)
    assert doubtful["amota"] == pytest.approx(1.0)
    confident = tracking_measures(_merge(good, _track("f", [0], x=50, score=0.95)), gt)
    assert confident["amota"] == pytest.approx(0.75)


def test_a_box_two_metres_off_is_not_a_match():
    from potato.server_utils.iaa.nuscenes_metrics import tracking_measures
    m = tracking_measures(_track("p", range(3), x=12.0, score=0.9), _track("g", range(3)))
    assert m["amota"] == 0.0


def test_boxes_without_a_track_are_each_their_own_track():
    from potato.server_utils.iaa.nuscenes_metrics import tracking_measures
    gt = {("i", f): [box(10.0), box(30.0)] for f in range(3)}       # no track ids
    # A tracker that follows both cars perfectly.
    pred = {("i", f): [dict(box(10.0, score=0.9), track_id="p1"),
                       dict(box(30.0, score=0.9), track_id="p2")] for f in range(3)}
    # Each untracked box is a track of its own, seen once, so nothing can
    # switch and the prediction scores 1. Shared as one track per item, the
    # two cars' boxes swapped partners every frame and scored 0.5.
    assert tracking_measures(pred, gt)["amota"] == pytest.approx(1.0)
