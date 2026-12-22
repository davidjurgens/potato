"""Argoverse 2 logs as point-cloud sequences: sweeps read in place (Arrow),
ego poses from city_SE3_egovehicle, boxes moved into the city frame, and
cameras with a per-sweep transform through the city frame."""

import math
import os
import subprocess
import sys

import pytest

pa = pytest.importorskip("pyarrow")
feather = pytest.importorskip("pyarrow.feather")

from potato.importers.av2_importer import Argoverse2Importer  # noqa: E402
from potato.media.pointcloud import read_point_cloud  # noqa: E402

NS = 1_000_000_000
T0 = 315_970_000 * NS     # an Argoverse-like timestamp in ns


def write(path, **cols):
    path.parent.mkdir(parents=True, exist_ok=True)
    feather.write_feather(pa.table(cols), str(path))


def make_log(root, name="log-a", n=3, yaw=0.0):
    """The vehicle drives +x at 10 m/s, a sweep every 0.1 s; a parked car sits
    at city (30, 2). Pose rows every 0.05 s; pictures 10 ms after each sweep."""
    log = root / name
    ts = [T0 + k * NS // 10 for k in range(n)]
    pose_ts = [T0 - NS // 20 + j * NS // 20 for j in range(2 * n + 3)]
    write(log / "city_SE3_egovehicle.feather",
          timestamp_ns=pose_ts, qw=[math.cos(yaw / 2)] * len(pose_ts), qx=[0.0] * len(pose_ts),
          qy=[0.0] * len(pose_ts), qz=[math.sin(yaw / 2)] * len(pose_ts),
          tx_m=[10.0 * (t - T0) / NS for t in pose_ts], ty_m=[0.0] * len(pose_ts),
          tz_m=[0.0] * len(pose_ts))
    for k, t in enumerate(ts):
        write(log / "sensors" / "lidar" / f"{t}.feather",
              x=pa.array([1.0, 2.0 + k], pa.float32()), y=pa.array([0.0, 0.0], pa.float32()),
              z=pa.array([0.0, 0.0], pa.float32()), intensity=pa.array([5, 9], pa.uint8()),
              laser_number=pa.array([0, 1], pa.uint8()))
    # The parked car, in the ego frame at each sweep: city x 30 - ego x.
    write(log / "annotations.feather",
          timestamp_ns=ts, track_uuid=["car-1"] * n, category=["REGULAR_VEHICLE"] * n,
          length_m=[4.5] * n, width_m=[1.9] * n, height_m=[1.6] * n,
          qw=[1.0] * n, qx=[0.0] * n, qy=[0.0] * n, qz=[0.0] * n,
          tx_m=[30.0 - 10.0 * (t - T0) / NS for t in ts], ty_m=[2.0] * n, tz_m=[0.8] * n,
          num_interior_pts=[100] * n)
    write(log / "calibration" / "egovehicle_SE3_sensor.feather",
          sensor_name=["ring_front_center"], qw=[0.5], qx=[-0.5], qy=[0.5], qz=[-0.5],
          tx_m=[1.5], ty_m=[0.0], tz_m=[1.4])
    write(log / "calibration" / "intrinsics.feather",
          sensor_name=["ring_front_center"], fx_px=[1700.0], fy_px=[1700.0], cx_px=[775.0],
          cy_px=[1024.0], k1=[-0.2], k2=[0.1], k3=[-0.01], height_px=[2048], width_px=[1550])
    cam = log / "sensors" / "cameras" / "ring_front_center"
    cam.mkdir(parents=True)
    for t in ts:
        (cam / f"{t + NS // 100}.jpg").write_bytes(b"\xff\xd8x\xff\xd9")
    return log, ts


def test_a_log_is_a_city_frame_sequence_with_its_tracks(tmp_path):
    make_log(tmp_path)
    result = Argoverse2Importer().parse_directory(str(tmp_path), {})
    (item,) = result.images
    cloud = item.extra["point_cloud"]
    assert cloud["frames"][0] == f"log-a/sensors/lidar/{T0}.feather"
    assert [round(p[0][3], 6) for p in cloud["poses"]] == [0.0, 1.0, 2.0]
    # The parked car is at city (30, 2) on every frame.
    assert {tuple(o["coordinates"]["center"][:2]) for o in item.objects} == {(30.0, 2.0)}
    assert {o["track_id"] for o in item.objects} == {"car-1"}
    assert item.objects[0]["coordinates"]["size"] == [4.5, 1.9, 1.6]
    assert item.objects[0]["attributes"] == {"num_interior_pts": 100}
    assert result.project["media_root"] == str(tmp_path.resolve())


def test_boxes_turn_with_the_vehicle(tmp_path):
    make_log(tmp_path, yaw=math.pi / 2)
    (item,) = Argoverse2Importer().parse_directory(str(tmp_path), {"cameras": "none"}).images
    q = item.objects[0]["coordinates"]["rotation"]
    assert 2 * math.atan2(q[2], q[3]) == pytest.approx(math.pi / 2)


def test_the_camera_is_placed_at_its_own_time(tmp_path):
    make_log(tmp_path)
    (item,) = Argoverse2Importer().parse_directory(str(tmp_path), {}).images
    (cam,) = item.extra["calibration"]["cameras"]
    assert cam["intrinsics"] == [[1700.0, 0.0, 775.0], [0.0, 1700.0, 1024.0], [0.0, 0.0, 1.0]]
    # av2-api projects with the pinhole K alone, so k1-k3 are not applied.
    assert cam["distortion"] == [0.0] * 5
    assert all(cam["image"])
    # A point 10 m ahead of the sweep's vehicle: the vehicle moves 0.1 m in
    # the 10 ms to the picture and the camera sits 1.5 m forward, so it is
    # 8.4 m in front of the camera (camera z), centred (camera x 0).
    rt = cam["frame_extrinsics"][1]
    z = sum(rt[2][i] * v for i, v in enumerate((10.0, 0.0, 1.4))) + rt[2][3]
    x = sum(rt[0][i] * v for i, v in enumerate((10.0, 0.0, 1.4))) + rt[0][3]
    assert z == pytest.approx(8.4) and x == pytest.approx(0.0, abs=1e-9)


def test_stride_and_log_choice(tmp_path):
    make_log(tmp_path, "log-a", n=5)
    make_log(tmp_path, "log-b", n=2)
    result = Argoverse2Importer().parse_directory(str(tmp_path), {
        "logs": "log-a", "stride": 2, "cameras": "none"})
    (item,) = result.images
    assert item.instance_id == "log-a" and len(item.extra["point_cloud"]["frames"]) == 3
    assert {o["frame"] for o in item.objects} == {0, 1, 2}


def test_one_log_folder_as_input(tmp_path):
    log, _ = make_log(tmp_path)
    result = Argoverse2Importer().parse_directory(str(log), {"cameras": "none"})
    assert result.images[0].extra["point_cloud"]["frames"][0].startswith("log-a/")
    assert result.project["media_root"] == str(tmp_path.resolve())


def test_the_viewer_reads_a_sweep_in_place(tmp_path):
    _log, ts = make_log(tmp_path)
    cloud = read_point_cloud(tmp_path / "log-a" / "sensors" / "lidar" / f"{ts[1]}.feather")
    assert cloud.source_format == "arrow"
    assert list(cloud.intensity) == [5.0, 9.0]
    assert cloud.count == 2


def test_the_cli_detects_and_imports_a_log(tmp_path):
    make_log(tmp_path / "data")
    from potato.importers.cli import _detect_directory_format
    assert _detect_directory_format(str(tmp_path / "data")) == "argoverse2"
    out = tmp_path / "proj"
    r = subprocess.run([sys.executable, "-m", "potato.importers", "--input",
                        str(tmp_path / "data"), "--output-dir", str(out), "--av2-stride", "2"],
                       capture_output=True, text=True,
                       env=dict(os.environ, PYTHONPATH=os.getcwd()))
    assert r.returncode == 0, r.stderr + r.stdout
    assert "spatial_annotation" in (out / "config.yaml").read_text()


def test_a_box_keeps_its_own_heading_on_top_of_the_vehicles(tmp_path):
    log, ts = make_log(tmp_path, yaw=math.pi / 2)
    t = feather.read_table(str(log / "annotations.feather")).to_pydict()
    t["qw"] = [math.cos(math.pi / 8)] * len(ts)     # the car turned 45 degrees in the ego frame
    t["qz"] = [math.sin(math.pi / 8)] * len(ts)
    feather.write_feather(pa.table(t), str(log / "annotations.feather"))
    (item,) = Argoverse2Importer().parse_directory(str(tmp_path), {"cameras": "none"}).images
    q = item.objects[0]["coordinates"]["rotation"]
    assert 2 * math.atan2(q[2], q[3]) == pytest.approx(3 * math.pi / 4)


def test_a_picture_too_far_from_its_sweep_is_not_used(tmp_path):
    log, ts = make_log(tmp_path)
    cam = log / "sensors" / "cameras" / "ring_front_center"
    (cam / f"{ts[1] + NS // 100}.jpg").rename(cam / f"{ts[1] + NS // 100 + NS // 5}.jpg")
    (item,) = Argoverse2Importer().parse_directory(str(tmp_path), {}).images
    images = item.extra["calibration"]["cameras"][0]["image"]
    assert images[0] and images[1] == "" and images[2]


def test_a_corrupt_calibration_warns_and_the_log_still_imports(tmp_path):
    log, _ = make_log(tmp_path)
    (log / "calibration" / "intrinsics.feather").write_bytes(b"ARROW1 not really")
    result = Argoverse2Importer().parse_directory(str(tmp_path), {})
    assert len(result.images) == 1 and "calibration" not in result.images[0].extra
    assert any("no camera calibration" in w for w in result.warnings)


def test_a_log_without_annotations_says_so(tmp_path):
    log, _ = make_log(tmp_path)
    (log / "annotations.feather").unlink()
    result = Argoverse2Importer().parse_directory(str(tmp_path), {"cameras": "none"})
    assert result.images[0].objects == []
    assert any("no annotations.feather" in w for w in result.warnings)


def test_null_coordinates_are_dropped_before_the_origin_is_chosen(tmp_path):
    from potato.media.pointcloud import PointCloudError
    p = tmp_path / "s.feather"
    feather.write_feather(pa.table({"x": [None, 1e6 + 1, 1e6 + 2], "y": [0.0, 0.0, 0.0],
                                    "z": [0.0, 0.0, 0.0]}), str(p))
    cloud = read_point_cloud(p)
    assert cloud.count == 2 and cloud.origin is not None
    # The far-from-zero coordinates keep their precision through the origin.
    xs = [cloud.positions[0] + cloud.origin[0], cloud.positions[3] + cloud.origin[0]]
    assert xs == [1e6 + 1, 1e6 + 2]
    q = tmp_path / "t.feather"
    feather.write_feather(pa.table({"x": [1.0, 2.0, None], "y": [0.0, 0.0, 0.0],
                                    "z": [0.0, 0.0, 0.0]}), str(q))
    assert read_point_cloud(q).count == 2
    bad = tmp_path / "u.feather"
    feather.write_feather(pa.table({"x": ["a", "b"], "y": [0.0, 0.0], "z": [0.0, 0.0]}), str(bad))
    with pytest.raises(PointCloudError, match="not a readable point table"):
        read_point_cloud(bad)
    cols = tmp_path / "v.feather"
    feather.write_feather(pa.table({"a": [1.0], "b": [2.0]}), str(cols))
    with pytest.raises(PointCloudError, match=r"found: a, b"):
        read_point_cloud(cols)
    v1 = tmp_path / "w.feather"
    v1.write_bytes(b"FEA1" + b"\0" * 60)
    with pytest.raises(PointCloudError, match="Feather v1"):
        read_point_cloud(v1)
