"""
nuScenes import: scenes as lidar sequences with ego poses, boxes in global
coordinates, cameras with one picture per frame. A two-sample scene is built
from the tables' own shapes: the vehicle drives 10 m and turns left past a
parked car.
"""

import json
import math
import struct

import pytest

from potato.importers.nuscenes_importer import NuScenesImporter
from potato.media import poses as P


def quat_wxyz(yaw):
    return [math.cos(yaw / 2), 0.0, 0.0, math.sin(yaw / 2)]


def build(root, cameras=True, cam_lag=0.0):
    v = root / "v1.0-mini"
    v.mkdir(parents=True)
    (root / "samples" / "LIDAR_TOP").mkdir(parents=True)
    (root / "samples" / "CAM_FRONT").mkdir(parents=True)
    tables = {k: [] for k in ("scene", "sample", "sample_data", "ego_pose", "calibrated_sensor",
                              "sensor", "sample_annotation", "instance", "category",
                              "attribute", "visibility", "log")}
    tables["sensor"] = [{"token": "s_lidar", "channel": "LIDAR_TOP", "modality": "lidar"},
                        {"token": "s_cam", "channel": "CAM_FRONT", "modality": "camera"}]
    # Lidar 1 m forward of the ego origin, 1.8 m up; camera 1.5 m forward,
    # looking along +x (camera z forward = ego x; camera x right = ego -y).
    tables["calibrated_sensor"] = [
        {"token": "cs_lidar", "sensor_token": "s_lidar", "translation": [1.0, 0.0, 1.8],
         "rotation": [1, 0, 0, 0], "camera_intrinsic": []},
        {"token": "cs_cam", "sensor_token": "s_cam", "translation": [1.5, 0.0, 1.5],
         "rotation": [0.5, -0.5, 0.5, -0.5],
         "camera_intrinsic": [[1000, 0, 800], [0, 1000, 450], [0, 0, 1]]}]
    tables["category"] = [{"token": "c_car", "name": "vehicle.car"},
                          {"token": "c_cone", "name": "movable_object.trafficcone"},
                          {"token": "c_dog", "name": "animal"}]
    tables["instance"] = [{"token": "i_car", "category_token": "c_car"},
                          {"token": "i_dog", "category_token": "c_dog"}]
    tables["attribute"] = [{"token": "a_parked", "name": "vehicle.parked"}]
    tables["visibility"] = [{"token": "4", "level": "v80-100"}]
    tables["scene"] = [{"token": "sc1", "name": "scene-0001", "description": "Parked car",
                        "first_sample_token": "smp0", "nbr_samples": 2, "log_token": "l"}]
    egos = [([0.0, 0.0, 0.0], 0.0), ([10.0, 0.0, 0.0], math.pi / 2)]
    for k, (t, yaw) in enumerate(egos):
        tables["sample"].append({"token": f"smp{k}", "scene_token": "sc1", "timestamp": k,
                                 "prev": f"smp{k-1}" if k else "",
                                 "next": f"smp{k+1}" if k + 1 < len(egos) else ""})
        tables["ego_pose"].append({"token": f"ego{k}", "translation": t,
                                   "rotation": quat_wxyz(yaw)})
        lidar_file = f"samples/LIDAR_TOP/n0__LIDAR_TOP__{k}.pcd.bin"
        (root / lidar_file).write_bytes(struct.pack("<5f", 1, 2, 3, 0.5, 0))
        tables["sample_data"].append({"token": f"sdl{k}", "sample_token": f"smp{k}",
                                      "ego_pose_token": f"ego{k}",
                                      "calibrated_sensor_token": "cs_lidar",
                                      "filename": lidar_file, "is_key_frame": True})
        if cameras:
            # The camera fires a moment after the sweep: the vehicle has moved
            # cam_lag metres on and turned a little.
            tables["ego_pose"].append({"token": f"egoc{k}",
                                       "translation": [t[0] + cam_lag * math.cos(yaw),
                                                       t[1] + cam_lag * math.sin(yaw), 0.0],
                                       "rotation": quat_wxyz(yaw + 0.02 * (cam_lag > 0))})
            tables["sample_data"].append({"token": f"sdc{k}", "sample_token": f"smp{k}",
                                          "ego_pose_token": f"egoc{k}",
                                          "calibrated_sensor_token": "cs_cam",
                                          "filename": f"samples/CAM_FRONT/{k}.jpg",
                                          "is_key_frame": True, "width": 1600, "height": 900})
        # A sweep between key frames is not a frame.
        tables["sample_data"].append({"token": f"sweep{k}", "sample_token": f"smp{k}",
                                      "ego_pose_token": f"ego{k}",
                                      "calibrated_sensor_token": "cs_lidar",
                                      "filename": f"sweeps/x{k}.pcd.bin", "is_key_frame": False})
        # The parked car at global (20, 5, 0.8), and a dog.
        tables["sample_annotation"].append({
            "token": f"ann{k}", "sample_token": f"smp{k}", "instance_token": "i_car",
            "translation": [20.0, 5.0, 0.8], "size": [1.9, 4.5, 1.6],
            "rotation": quat_wxyz(0.2), "attribute_tokens": ["a_parked"],
            "visibility_token": "4"})
        tables["sample_annotation"].append({
            "token": f"dog{k}", "sample_token": f"smp{k}", "instance_token": "i_dog",
            "translation": [3.0, 1.0, 0.3], "size": [0.4, 0.8, 0.5],
            "rotation": [1, 0, 0, 0], "attribute_tokens": [], "visibility_token": ""})
    for name, rows in tables.items():
        (v / f"{name}.json").write_text(json.dumps(rows))
    return root


def test_a_scene_is_a_sequence_with_ego_poses(tmp_path):
    result = NuScenesImporter().parse_directory(str(build(tmp_path)))
    [item] = result.images
    cloud = item.extra["point_cloud"]
    assert cloud["frames"] == ["samples/LIDAR_TOP/n0__LIDAR_TOP__0.pcd.bin",
                               "samples/LIDAR_TOP/n0__LIDAR_TOP__1.pcd.bin"]
    poses = P.frame_poses(cloud)
    # Frame 1's lidar: the ego at (10, 0) turned left, the lidar 1 m ahead of it.
    assert P.apply(poses[1], [0, 0, 0]) == pytest.approx([10.0, 1.0, 1.8])


def test_boxes_are_global_and_a_parked_car_stays_put(tmp_path):
    result = NuScenesImporter().parse_directory(str(build(tmp_path)))
    [item] = result.images
    cars = [o for o in item.objects if o["label"] == "vehicle.car"]
    assert [o["frame"] for o in cars] == [0, 1] and {o["track_id"] for o in cars} == {"i_car"}
    for car in cars:
        c = car["coordinates"]
        assert c["center"] == [20.0, 5.0, 0.8]
        assert c["size"] == [4.5, 1.9, 1.6]            # length, width, height
        assert c["rotation"] == pytest.approx([0, 0, math.sin(0.1), math.cos(0.1)])
        assert car["attributes"] == {"state": "vehicle.parked", "visibility": "v80-100"}
    # In each frame's lidar coordinates it is where that frame's sensor saw it.
    poses = P.frame_poses(item.extra["point_cloud"])
    from potato.export.spatial_utils import normalize_spatial_object
    seen = [P.to_sensor(normalize_spatial_object(c), poses[c["frame"]])["center"] for c in cars]
    assert seen[0] == pytest.approx([19.0, 5.0, -1.0])
    assert seen[1] == pytest.approx([4.0, -10.0, -1.0])


def test_the_camera_sees_the_car_on_every_frame_picture(tmp_path):
    from potato.media.calibration import parse_calibration, project_point
    result = NuScenesImporter().parse_directory(str(build(tmp_path)))
    [item] = result.images
    calibration = parse_calibration(item.extra["calibration"])
    [cam] = calibration.cameras
    assert cam.frame_images == ["samples/CAM_FRONT/0.jpg", "samples/CAM_FRONT/1.jpg"]
    # A point 10 m straight ahead of the lidar (1.8 m up) is 9.5 m ahead of
    # the camera (1.5 m up) and 0.3 m above it: on the centre column, just
    # above the middle row.
    u, v = project_point(cam, [10.0, 0.0, 0.0])
    assert u == pytest.approx(800, abs=1e-6)
    assert v == pytest.approx(450 - 1000 * 0.3 / 9.5, abs=1e-6)


def test_detection_labels_leave_out_other_categories(tmp_path):
    result = NuScenesImporter().parse_directory(str(build(tmp_path)),
                                                {"labels": "detection"})
    [item] = result.images
    assert {o["label"] for o in item.objects} == {"car"}
    assert any("Left out 2 box(es)" in w for w in result.warnings)


def test_no_cameras_when_asked(tmp_path):
    result = NuScenesImporter().parse_directory(str(build(tmp_path)), {"cameras": "none"})
    assert "calibration" not in result.images[0].extra


def test_the_cli_recognises_the_folder(tmp_path):
    from potato.importers.cli import _detect_directory_format
    assert _detect_directory_format(str(build(tmp_path))) == "nuscenes"


def test_a_folder_without_tables_says_what_it_needs(tmp_path):
    with pytest.raises(ValueError, match="scene.json"):
        NuScenesImporter().parse_directory(str(tmp_path))



def test_each_frame_projects_through_the_cameras_own_ego_pose(tmp_path):
    """The camera fired 0.3 m further on: the devkit chain, lidar -> global at
    the sweep, global -> ego at the exposure, ego -> camera."""
    from potato.media.calibration import parse_calibration, project_point
    result = NuScenesImporter().parse_directory(str(build(tmp_path, cam_lag=0.3)))
    [item] = result.images
    [cam] = parse_calibration(item.extra["calibration"]).cameras
    poses = P.frame_poses(item.extra["point_cloud"])
    tables = {n: {r["token"]: r for r in json.loads((tmp_path / "v1.0-mini" / f"{n}.json")
                                                     .read_text())}
              for n in ("ego_pose", "calibrated_sensor")}
    cam_cal = P.parse_pose({"translation": tables["calibrated_sensor"]["cs_cam"]["translation"],
                            "rotation": tables["calibrated_sensor"]["cs_cam"]["rotation"]})
    for frame in (0, 1):
        ego = tables["ego_pose"][f"egoc{frame}"]
        ego_cam = P.parse_pose({"translation": ego["translation"], "rotation": ego["rotation"]})
        point = [12.0, 6.0, 0.5]                       # in this frame's lidar coordinates
        world = P.apply(poses[frame], point)
        x, y, z = P.apply(P.invert(cam_cal), P.apply(P.invert(ego_cam), world))
        expected = (1000 * x / z + 800, 1000 * y / z + 450)
        got = project_point(cam.at_frame(frame), point)
        assert got == pytest.approx(expected, abs=1e-6)
        # Assuming the camera fired at the sweep's ego pose misses by pixels.
        lidar_to_ego = [[1, 0, 0, 1.0], [0, 1, 0, 0], [0, 0, 1, 1.8], [0, 0, 0, 1]]
        sx, sy, sz = P.apply(P.invert(cam_cal), P.apply(lidar_to_ego, point))
        assert abs(1000 * sx / sz + 800 - expected[0]) > 1


def test_a_url_prefix_does_not_count_as_leaving_the_folder(tmp_path):
    result = NuScenesImporter().parse_directory(str(build(tmp_path)),
                                                {"image_url_prefix": "/media"})
    [item] = result.images
    assert item.extra["point_cloud"]["frames"][0].startswith("/media/samples/LIDAR_TOP/")


def test_a_bad_camera_path_blanks_that_picture_only(tmp_path):
    root = build(tmp_path)
    path = root / "v1.0-mini" / "sample_data.json"
    rows = json.loads(path.read_text())
    for r in rows:
        if r["token"] == "sdc1":
            r["filename"] = "../../etc/x.jpg"
    path.write_text(json.dumps(rows))
    result = NuScenesImporter().parse_directory(str(root))
    [item] = result.images
    assert item.extra["calibration"]["cameras"][0]["image"] == ["samples/CAM_FRONT/0.jpg", ""]
    assert any("left out" in w for w in result.warnings)
