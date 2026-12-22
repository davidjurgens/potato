"""Per-frame ego poses: parsing, inverting, and moving objects between frames."""

import math

import pytest

from potato.media import poses as P


def yaw_pose(theta, tx=0.0, ty=0.0, tz=0.0):
    c, s = math.cos(theta), math.sin(theta)
    return [[c, -s, 0, tx], [s, c, 0, ty], [0, 0, 1, tz], [0, 0, 0, 1]]


def test_the_accepted_forms_agree():
    theta = 0.3
    m = yaw_pose(theta, 5, -2, 1)
    flat16 = [v for row in m for v in row]
    flat12 = flat16[:12]
    half = theta / 2
    nus = {"translation": [5, -2, 1], "rotation": [math.cos(half), 0, 0, math.sin(half)]}
    xyzw = {"translation": [5, -2, 1], "quaternion": [0, 0, math.sin(half), math.cos(half)]}
    for form in (m, flat16, flat12, nus, xyzw):
        got = P.parse_pose(form)
        assert all(abs(a - b) < 1e-9 for ra, rb in zip(got, m) for a, b in zip(ra, rb)), form


@pytest.mark.parametrize("bad,needle", [
    ([1, 2, 3], "12 or 16"),
    ([[2, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], "not a rotation"),
    ([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [1, 0, 0, 1]], "last row"),
    ({"translation": [0, 0]}, "translation"),
    ({"translation": [0, 0, 0]}, "rotation"),
    ({"translation": [0, 0, 0], "rotation": [0, 0, 0, 0]}, "length 0"),
    ("pose", "matrix or an object"),
    ([float("nan")] * 16, "non-finite"),
])
def test_unusable_poses_say_why(bad, needle):
    with pytest.raises(P.PoseError, match=needle):
        P.parse_pose(bad)


def test_frame_poses_come_from_the_cloud_field_or_a_pose_field():
    frames = ["a.pcd", "b.pcd"]
    ident = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
    assert P.frame_poses({"frames": frames, "poses": [ident, ident]}) == [ident, ident]
    assert P.frame_poses(frames, {"ego": [ident, ident]}, "ego") == [ident, ident]
    assert P.frame_poses({"frames": frames}) is None
    with pytest.raises(P.PoseError, match="1 poses for 2 frames"):
        P.frame_poses({"frames": frames, "poses": [ident]})
    with pytest.raises(P.PoseError, match="frame 1"):
        P.frame_poses({"frames": frames, "poses": [ident, "x"]})


def test_inverse_round_trips():
    m = yaw_pose(1.1, 3, 4, 5)
    p = [1.5, -2.0, 0.3]
    back = P.apply(P.invert(m), P.apply(m, p))
    assert back == pytest.approx(p)


def test_a_parked_car_stays_put_in_the_world_frame():
    """The vehicle drives 10 m forward and turns; the car it passes is still
    at the same world position, and its sensor-frame box moves accordingly."""
    world_car = {"type": "cuboid_3d", "center": [20.0, 3.0, 0.0], "size": [4, 2, 1.5],
                 "rotation": (0.0, 0.0, 0.0, 1.0), "points": None}
    for pose in (yaw_pose(0.0), yaw_pose(0.0, 10), yaw_pose(math.pi / 2, 10, 5)):
        in_sensor = P.to_sensor(world_car, pose)
        # Back to the world: the same place every frame.
        again = P.transform_object(in_sensor, pose)
        assert again["center"] == pytest.approx(world_car["center"])
    # From the second pose (10 m on) the car is 10 m closer.
    assert P.to_sensor(world_car, yaw_pose(0.0, 10))["center"] == pytest.approx([10, 3, 0])
    # Turned 90 degrees left, the car's heading in the sensor frame is -90.
    q = P.to_sensor(world_car, yaw_pose(math.pi / 2, 10, 5))["rotation"]
    yaw = math.atan2(2 * (q[3] * q[2] + q[0] * q[1]), 1 - 2 * (q[1] ** 2 + q[2] ** 2))
    assert yaw == pytest.approx(-math.pi / 2)


def test_points_move_and_indices_do_not():
    obj = {"type": "polyline_3d", "center": None, "rotation": None,
           "points": [[1, 0, 0], [2, 0, 0]], "indices": [4, 5]}
    out = P.transform_object(obj, yaw_pose(0, 1, 1, 1))
    assert out["points"] == [[2, 1, 1], [3, 1, 1]] and out["indices"] == [4, 5]


def test_quaternion_round_trip_on_every_branch():
    import itertools
    for angles in itertools.product((0.0, 1.0, 2.5, -2.9), repeat=3):
        ax, ay, az = angles
        cx, sx, cy, sy, cz, sz = (math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay),
                                  math.cos(az), math.sin(az))
        r = [[cy * cz, -cy * sz, sy],
             [sx * sy * cz + cx * sz, -sx * sy * sz + cx * cz, -sx * cy],
             [-cx * sy * cz + sx * sz, cx * sy * sz + sx * cz, cx * cy]]
        back = P.quat_to_matrix(P.matrix_to_quat(r))
        assert all(abs(a - b) < 1e-9 for ra, rb in zip(back, r) for a, b in zip(ra, rb))


def test_kitti_tracking_writes_each_frame_in_its_sensor_frame():
    """A parked car stored once in world coordinates is written where each
    frame's sensor saw it: 10 m closer after the vehicle drove 10 m."""
    from potato.export import spatial_sequences as seq
    from potato.media.calibration import parse_kitti_calib
    from tests.unit.test_calibration import KITTI_CALIB
    reference = parse_kitti_calib(KITTI_CALIB).reference_rt

    def car(frame, x):
        return {"type": "cuboid_3d", "label": "Car", "frame": frame, "track_id": "a",
                "coordinates": {"center": [x, 2.0, -0.8], "size": [4.0, 1.8, 1.5],
                                "rotation": [0.0, 0.0, 0.0, 1.0]}}

    world = [car(0, 20.0), car(1, 20.0)]
    poses = [yaw_pose(0.0), yaw_pose(0.0, 10.0)]
    with_poses, _ = seq.kitti_tracking_lines(world, 2, reference, poses=poses)
    # The same boxes as a sensor-frame sequence would have stored them.
    sensor = [car(0, 20.0), car(1, 10.0)]
    without, _ = seq.kitti_tracking_lines(sensor, 2, reference)
    assert with_poses == without
    # Identity poses change nothing.
    same, _ = seq.kitti_tracking_lines(world, 2, reference, poses=[yaw_pose(0.0)] * 2)
    plain, _ = seq.kitti_tracking_lines(world, 2, reference)
    assert same == plain


# --------------------------------------------------------------------------
# Review round 1
# --------------------------------------------------------------------------

@pytest.mark.parametrize("bad,needle", [
    ([[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], "reflection"),
    ([["1", 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]], "numbers"),
    ({"translation": [0, 0, 0], "rotation": [1, 0, 0, 0], "quaternion": [0, 0, 0, 1]},
     "both"),
    # Column-major: the translation in the last row.
    ([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, 6, 7, 1], "last row"),
])
def test_poses_the_viewer_would_refuse_are_refused(bad, needle):
    with pytest.raises(P.PoseError, match=needle):
        P.parse_pose(bad)


def test_a_camera_transform_per_frame():
    from potato.media.calibration import parse_camera_dict
    cam = parse_camera_dict({"name": "front", "intrinsics": {"fx": 1, "fy": 1, "cx": 0, "cy": 0},
                             "extrinsics": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]],
                             "frame_extrinsics": [[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]],
                                                  [[1, 0, 0, 2], [0, 1, 0, 0], [0, 0, 1, 0]]]})
    assert cam.at_frame(1).rt[3] == 2.0 and cam.at_frame(0).rt[3] == 0.0
    assert cam.at_frame(9).rt == cam.rt
    assert cam.to_dict()["frame_rts"][1][3] == 2.0


def test_spatial_config_names_a_bad_accumulate_frames():
    from potato.server_utils.config_module import ConfigValidationError, validate_yaml_structure
    base = {"annotation_type": "spatial_annotation", "name": "o", "description": "d",
            "labels": ["car"], "tools": ["cuboid_3d"]}
    for bad in (25, -1, "3", 2.5, True):
        config = {"annotation_schemes": [dict(base, accumulate_frames=bad)],
                  "item_properties": {"id_key": "id", "text_key": "text"},
                  "data_files": ["d.json"], "task_dir": ".", "output_annotation_dir": "o",
                  "annotation_task_name": "t"}
        with pytest.raises(ConfigValidationError, match="accumulate_frames"):
            validate_yaml_structure(config)


def test_an_empty_nuscenes_scan_is_an_error(tmp_path):
    from potato.media.pointcloud import PointCloudError, read_point_cloud
    path = tmp_path / "x.pcd.bin"
    path.write_bytes(b"")
    with pytest.raises(PointCloudError, match="empty"):
        read_point_cloud(path)


@pytest.mark.parametrize("bad,needle", [
    ([[[5, 0, 0, 0], [0, 5, 0, 0], [0, 0, 5, 0]]], "scales"),
    ([[[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]], "reflection"),
    ([[[float("nan"), 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]], "non-finite"),
    (["abc"], "not a transform"),
    ([None], "not a transform"),
    ([], "one transform per frame"),
])
def test_frame_extrinsics_must_each_be_a_rigid_transform(bad, needle):
    from potato.media.calibration import CalibrationError, parse_camera_dict
    with pytest.raises(CalibrationError, match=needle):
        parse_camera_dict({"intrinsics": {"fx": 1, "fy": 1, "cx": 0, "cy": 0},
                           "frame_extrinsics": bad})


def test_kitti_tracking_uses_one_camera_per_sequence():
    """KITTI holds one Tr_velo_cam per sequence: the 2D boxes use the same
    camera the 3D fields do, even when the calibration moves per frame."""
    import dataclasses
    from potato.export import spatial_sequences as seq
    from potato.media.calibration import parse_kitti_calib
    from tests.unit.test_calibration import KITTI_CALIB
    calib = parse_kitti_calib(KITTI_CALIB)
    cam = calib.cameras[0]
    moved = list(cam.rt)
    moved[3] += 5.0
    moving = dataclasses.replace(cam, frame_rts=[cam.rt, tuple(moved)])

    def box(frame):
        return {"type": "cuboid_3d", "label": "Car", "frame": frame, "track_id": "a",
                "coordinates": {"center": [15.0, 0.0, -0.8], "size": [4.0, 1.8, 1.5],
                                "rotation": [0, 0, 0, 1]}}
    with_frames, _ = seq.kitti_tracking_lines([box(0), box(1)], 2, calib.reference_rt,
                                              camera=moving, image_size=(1242, 375))
    plain, _ = seq.kitti_tracking_lines([box(0), box(1)], 2, calib.reference_rt,
                                        camera=cam, image_size=(1242, 375))
    assert with_frames == plain
