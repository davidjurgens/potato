"""Point-cloud sequences as training targets: one row per frame after the
split, boxes in each frame's sensor coordinates, and frame predictions linked
back into tracks (training/tracking3d.py)."""

import json
import math
import sys

import pytest

from potato.training.dataset import build_bundle
from potato.training.events import EXIT_OK
from potato.training.tracking3d import track
from tests.unit.test_training_spatial import DETECTOR, SCHEME, cuboid, scan
from tests.unit.test_training_trainers import _context, _predictions, _run, _spec

np = pytest.importorskip("numpy")


def yaw_pose(th, tx=0.0):
    return [[math.cos(th), -math.sin(th), 0, tx], [math.sin(th), math.cos(th), 0, 0],
            [0, 0, 1, 0], [0, 0, 0, 1]]


def det(x, y=0.0, label="Car", conf=0.9):
    return {"label": label, "center": [x, y, 1.0], "size": [4, 2, 1.5],
            "rotation": [0, 0, 0, 1], "confidence": conf}


class TestTracker:
    def test_two_cars_keep_their_ids_as_they_move(self):
        frames = [[det(0 + 1.0 * k), det(10 - 1.0 * k, 5)] for k in range(5)]
        objects = track(frames)
        ids = {}
        for o in objects:
            ids.setdefault(o["track_id"], []).append(o["coordinates"]["center"][1])
        assert len(ids) == 2 and all(len(set(ys)) == 1 for ys in ids.values())

    def test_a_stray_detection_is_dropped_and_labels_never_mix(self):
        frames = [[det(0)], [det(1), det(30, label="Pedestrian")], [det(2)]]
        objects = track(frames)
        assert {o["label"] for o in objects} == {"Car"}
        assert {o["track_id"] for o in objects} == {"m1"}

    def test_constant_velocity_bridges_a_missed_frame(self):
        # 1.5 m a frame; frame 2 is missed. From x=1.5, x=4.5 is 3 m away,
        # beyond 2 m, but it is where the track's velocity puts it.
        frames = [[det(0)], [det(1.5)], [], [det(4.5)], [det(6.0)]]
        objects = track(frames)
        assert {o["track_id"] for o in objects} == {"m1"}
        assert [o["frame"] for o in objects] == [0, 1, 3, 4]

    def test_a_track_never_takes_a_box_of_another_label(self):
        # The car is missed on frame 1, where a pedestrian stands 0.5 m from it.
        frames = [[det(0)], [det(0.5, label="Pedestrian")], [det(1.0)]]
        objects = track(frames)
        assert [(o["label"], o["frame"]) for o in objects] == [("Car", 0), ("Car", 2)]

    def test_a_track_survives_max_age_missed_frames_and_no_more(self):
        # 1 m a frame. Frames 2 and 3 missed (max_age 2): one track.
        two = [[det(0)], [det(1)], [], [], [det(4)], [det(5)]]
        assert {o["track_id"] for o in track(two)} == {"m1"}
        # Frames 2, 3 and 4 missed: the track has ended.
        three = [[det(0)], [det(1)], [], [], [], [det(5)], [det(6)]]
        assert {o["track_id"] for o in track(three)} == {"m1", "m2"}

    def test_after_a_gap_a_different_object_does_not_take_the_track(self):
        # A parked car seen on frames 0-1 goes; another appears 5.5 m away on
        # frame 4. The gap does not widen the 2 m limit.
        frames = [[det(0)], [det(0)], [], [], [det(5.5)], [det(5.5)]]
        ids = {o["frame"]: o["track_id"] for o in track(frames)}
        assert ids[0] == ids[1] and ids[4] == ids[5] and ids[0] != ids[4]

    def test_a_one_frame_sequence_keeps_its_detections(self):
        (obj,) = track([[det(3)]])
        assert obj["frame"] == 0 and obj["track_id"] == "m1"

    def test_bad_input_says_what_is_wrong(self):
        with pytest.raises(ValueError, match="2 frame.*1 pose"):
            track([[det(0)], [det(1)]], [yaw_pose(0)])
        with pytest.raises(ValueError, match="no size"):
            track([[{"label": "Car", "center": [0, 0, 0]}]])
        no_rotation = {"label": "Car", "center": [0, 0, 0], "size": [1, 1, 1]}
        assert track([[no_rotation], [no_rotation]])[0]["coordinates"]["rotation"] == [0, 0, 0, 1]

    def test_objects_are_in_the_viewers_shape(self):
        from potato.export.spatial_utils import normalize_spatial_object
        obj = track([[det(0)], [det(1)]])[0]
        assert obj["color"] == "" and obj["source"] == "model"
        assert normalize_spatial_object(obj)["size"] == [4.0, 2.0, 1.5]

    def test_poses_link_a_parked_car_the_vehicle_drives_past(self):
        # The car is parked at world x=20; the vehicle drives 3 m a frame, so
        # in sensor coordinates the car comes 3 m closer each frame.
        poses = [yaw_pose(0, 3.0 * k) for k in range(4)]
        frames = [[det(20 - 3.0 * k)] for k in range(4)]
        objects = track(frames, poses, max_distance=1.0)
        assert {o["track_id"] for o in objects} == {"m1"}
        assert all(o["coordinates"]["center"][0] == pytest.approx(20) for o in objects)
        # Without the poses, 3 m a frame is too far to be the same object.
        assert track(frames, None, max_distance=1.0) == []


def sequence_project(tmp, n_items=4, n_frames=3, poses=True):
    """Items that are drives: the sensor moves 2 m a frame past a parked car
    at world (12, -2)."""
    items, annotations = {}, []
    for i in range(n_items):
        iid = "d%d" % i
        frames, pose_list = [], []
        for k in range(n_frames):
            pose = yaw_pose(0, 2.0 * k) if poses else yaw_pose(0)
            pose_list.append(pose)
            sensor_x = 12.0 - pose[0][3]
            scan(tmp / "media" / iid / ("%d.bin" % k), (sensor_x, -2.0, 1.0), (4.0, 2.0, 1.5),
                 seed=10 * i + k)
            frames.append("media/%s/%d.bin" % (iid, k))
        cloud = {"frames": frames, "poses": pose_list} if poses else frames
        items[iid] = {"id": iid, "point_cloud": cloud}
        stored = [dict(cuboid("Car", (12.0 if poses else 12.0, -2.0, 1.0), (4.0, 2.0, 1.5)),
                       frame=0, track_id="t1"),
                  dict(cuboid("Car", (12.0, -2.0, 1.0), (4.0, 2.0, 1.5)),
                       frame=n_frames - 1, track_id="t1")]
        annotations.append({"instance_id": iid, "user_id": "a",
                            "labels": {"objs": {"_data": json.dumps(stored)}}})
    return _context(tmp, [SCHEME], items, annotations)


def test_a_sequence_becomes_one_row_per_frame_in_one_split(tmp_path):
    _config, context = sequence_project(tmp_path)
    bundle, _stats, split_ids = build_bundle(context, str(tmp_path / "b"), ["objs"],
                                             split_seed=0)
    rows = [r for s in ("train", "val", "test") for r in bundle.read_split(s)]
    assert {r["instance_id"] for r in rows} == {f"d{i}@{k}" for i in range(4) for k in range(3)}
    # Every frame of a drive is in its drive's split; the ledger sees drives.
    for split, ids in split_ids.items():
        frame_rows = list(bundle.read_split(split))
        assert {r["parent_id"] for r in frame_rows} == set(ids)
    # Each frame's box is where that frame's sensor saw the parked car.
    by_id = {r["instance_id"]: r for r in rows}
    for k in range(3):
        (box,) = by_id[f"d0@{k}"]["targets"]["objs"]
        assert box["center"][0] == pytest.approx(12.0 - 2.0 * k)
        assert by_id[f"d0@{k}"]["media"].endswith("%d.bin" % k)
    assert bundle.manifest["sequences"] == "sequences.jsonl"


def test_frame_predictions_are_linked_into_the_sequences_track(tmp_path):
    script = tmp_path / "detector.py"
    script.write_text(DETECTOR)
    trainer = tmp_path / "train.py"
    trainer.write_text("pass\n")
    config, context = sequence_project(tmp_path, n_items=6)
    bundle, _, _ = build_bundle(context, str(tmp_path / "b"), ["objs"], split_seed=0)
    spec = _spec(tmp_path, config, bundle, "external-3d", "objs", {
        "train_command": "%s %s" % (sys.executable, trainer),
        "predict_command": "%s %s {dataset} {predictions}" % (sys.executable, script)})
    code, result, report = _run(spec)
    assert code == EXIT_OK, report.of_type("error")
    # Held-out frames are scored as single scans.
    assert result["metrics"]["heldout_score"] > 0.9
    records = _predictions(spec)
    frames = [r for r in records if "@" in r["instance_id"]]
    drives = [r for r in records if "@" not in r["instance_id"]]
    assert frames and all(r.get("heldout_only") for r in frames)
    assert drives
    for drive in drives:
        objs = drive["payload"]
        assert {o["track_id"] for o in objs} == {"m1"} and len(objs) == 3
        # One parked car, in world coordinates, on every frame.
        assert all(abs(o["coordinates"]["center"][0] - 12.0) < 0.5 for o in objs)


def test_stitching_twice_replaces_the_sequence_records(tmp_path):
    from potato.training.spatial import stitch_sequences
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "sequences.jsonl").write_text(json.dumps(
        {"instance_id": "d0", "n_frames": 2, "poses": None}) + "\n")
    path = tmp_path / "predictions.jsonl"
    frame_box = lambda c: {"instance_id": "d0@%d" % c, "schema_name": "objs", "payload": [
        {"label": "Car", "center": [c, 0, 0], "size": [4, 2, 1.5], "rotation": [0, 0, 0, 1],
         "confidence": 0.4 + 0.4 * c}]}
    path.write_text("".join(json.dumps(frame_box(c)) + "\n" for c in (0, 1)))
    bundle = type("B", (), {"root": str(root)})()
    for _ in range(2):
        assert stitch_sequences(bundle, str(path), ["objs"]) == 1
    records = [json.loads(l) for l in path.read_text().splitlines()]
    assert [r["instance_id"] for r in records] == ["d0@0", "d0@1", "d0"]
    assert all(r["frame_of"] == "d0" and r["heldout_only"] for r in records[:2])
    assert records[2]["confidence"] == pytest.approx(0.6)       # the mean
    assert not (tmp_path / "predictions.jsonl.tmp").exists()


def test_validation_reads_the_sequence_not_its_frames(tmp_path):
    from potato.model_validation.runs import Run, _read_predictions_file
    path = tmp_path / "predictions.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in (
        {"instance_id": "d0@0", "schema_name": "objs", "payload": [], "heldout_only": True,
         "frame_of": "d0"},
        {"instance_id": "d0", "schema_name": "objs", "payload": []},
        # A held-out prediction on a real item (SAM, VLM trainers) still counts.
        {"instance_id": "img1", "schema_name": "objs", "payload": [], "heldout_only": True})))
    run = Run(key="training:x", origin="training")
    _read_predictions_file(str(path), run)
    assert sorted(run.payloads) == [("d0", "objs"), ("img1", "objs")]
