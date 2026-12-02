"""Agreement on relations between video tracks (iaa/relations.py).

Track ids differ between annotators, so relations are compared over tracks
matched by where they are; a relation matches when the subject, predicate
and object match and the frame ranges overlap by a temporal IoU of 0.5.
"""

import json

import pytest

from potato.server_utils.iaa.relations import relation_agreement


def _track(label, x, start=0, end=20):
    box = {"x": x, "y": 0.1, "width": 0.2, "height": 0.2}
    return {"label": label, "keyframes": {str(f): {"frame": f, "bboxNorm": box} for f in (start, end)}}


def _answer(tracks, relations):
    return {"_data": json.dumps({"tracks": tracks, "relations": relations})}


def _rel(subject, obj, start, end, predicate="retracts", rid="r1"):
    return {"id": rid, "subject": subject, "predicate": predicate, "object": obj,
            "start_frame": start, "end_frame": end}


# A's grasper is a1, B's is b7: the ids differ, the boxes agree.
A_TRACKS = {"a1": _track("grasper", 0.1), "a2": _track("gallbladder", 0.6)}
B_TRACKS = {"b7": _track("grasper", 0.11), "b9": _track("gallbladder", 0.61)}


def test_the_same_relation_under_different_ids_agrees():
    report = relation_agreement({"v1": {
        "ann_a": _answer(A_TRACKS, [_rel("a1", "a2", 0, 10)]),
        "ann_b": _answer(B_TRACKS, [_rel("b7", "b9", 1, 10)])}})
    assert report["relation_f1"] == 1.0
    assert report["n_annotator_pairs"] == 1 and report["n_relations"] == 2


def test_reversed_direction_does_not_agree():
    report = relation_agreement({"v1": {
        "ann_a": _answer(A_TRACKS, [_rel("a1", "a2", 0, 10)]),
        "ann_b": _answer(B_TRACKS, [_rel("b9", "b7", 0, 10)])}})
    assert report["relation_f1"] == 0.0
    assert report["relation_f1_ignoring_time"] == 0.0


def test_timing_disagreement_is_told_apart():
    report = relation_agreement({"v1": {
        "ann_a": _answer(A_TRACKS, [_rel("a1", "a2", 0, 4)]),
        "ann_b": _answer(B_TRACKS, [_rel("b7", "b9", 10, 20)])}})
    assert report["relation_f1"] == 0.0
    assert report["relation_f1_ignoring_time"] == 1.0
    assert report["mean_matched_temporal_iou"] == 0.0


def test_partial_agreement_and_per_predicate():
    report = relation_agreement({"v1": {
        "ann_a": _answer(A_TRACKS, [_rel("a1", "a2", 0, 10),
                                    _rel("a1", "a2", 0, 10, "cuts", "r2")]),
        "ann_b": _answer(B_TRACKS, [_rel("b7", "b9", 0, 10)])}})
    assert report["relation_f1"] == pytest.approx(2 / 3, abs=1e-4)
    assert report["per_predicate"]["retracts"]["relation_f1"] == 1.0
    assert report["per_predicate"]["cuts"]["relation_f1"] == 0.0


def test_tracks_in_different_places_do_not_match():
    far = {"b7": _track("grasper", 0.7, 0, 20), "b9": _track("gallbladder", 0.0, 0, 20)}
    report = relation_agreement({"v1": {
        "ann_a": _answer(A_TRACKS, [_rel("a1", "a2", 0, 10)]),
        "ann_b": _answer(far, [_rel("b7", "b9", 0, 10)])}})
    assert report["relation_f1"] == 0.0


def test_nothing_to_compare_is_none():
    assert relation_agreement({"v1": {"ann_a": _answer(A_TRACKS, [_rel("a1", "a2", 0, 10)])}}) is None
    assert relation_agreement({"v1": {"ann_a": _answer(A_TRACKS, []),
                                      "ann_b": _answer(B_TRACKS, [])}}) is None


def test_the_iaa_report_carries_relations():
    from potato.item_state_management import Label
    from potato.server_utils.iaa import dispatcher
    from potato.user_state_management import InMemoryUserState, UserPhase

    scheme = {"annotation_type": "video_annotation", "name": "scene", "description": "d",
              "mode": "tracking", "labels": ["grasper", "gallbladder"],
              "relations": [{"name": "retracts"}]}
    states = {}
    for uid, tracks, rel in (("ann_a", A_TRACKS, _rel("a1", "a2", 0, 10)),
                             ("ann_b", B_TRACKS, _rel("b7", "b9", 0, 10))):
        user = InMemoryUserState(uid)
        user.current_phase_and_page = (UserPhase.ANNOTATION, None)
        user.add_label_annotation("v1", Label("scene", "_data"),
                                  json.dumps({"tracks": tracks, "relations": [rel]}))
        states[uid] = user

    class Ism:
        instance_annotators = {"v1": {"ann_a", "ann_b"}}

        def find_item(self, iid):
            return None

        def _get_annotator_cap_for_item(self, iid):
            return 2

    report, _ = dispatcher._schema_reports(["v1"], states, [scheme], Ism())
    relations = report["scene"]["metrics"]["relations"]
    assert relations["relation_f1"] == 1.0 and relations["n_annotator_pairs"] == 1


def test_malformed_answers_do_not_crash_the_report():
    bad_tracks = dict(A_TRACKS, a3="not a track")
    report = relation_agreement({"v1": {
        "ann_a": _answer(bad_tracks, [_rel("a1", "a2", 0, 10), _rel("a3", "a1", 0, 10, rid="r2"),
                                      _rel(["a1"], "a2", 0, 10, rid="r3")]),
        "ann_b": _answer(B_TRACKS, [_rel("b7", "b9", 0, 10)])}})
    assert report["relation_f1"] == 1.0 and report["n_relations"] == 2
