"""MCAP (ROS 2) recordings as point-cloud sequences: clouds decoded and
written, ego poses from /tf interpolated to each sweep, pictures matched in
time with a calibration from CameraInfo and the transform tree."""

import json
import math
import os
import subprocess
import sys

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("mcap")
writer_mod = pytest.importorskip("mcap_ros2.writer")

from potato.importers.mcap_importer import MCAPImporter, TransformTree, cloud_points  # noqa: E402

HEADER = """
================================================================================
MSG: std_msgs/Header
builtin_interfaces/Time stamp
string frame_id
================================================================================
MSG: builtin_interfaces/Time
int32 sec
uint32 nanosec"""
VEC = """
================================================================================
MSG: geometry_msgs/Vector3
float64 x
float64 y
float64 z
================================================================================
MSG: geometry_msgs/Quaternion
float64 x
float64 y
float64 z
float64 w"""
CLOUD = """std_msgs/Header header
uint32 height
uint32 width
sensor_msgs/PointField[] fields
bool is_bigendian
uint32 point_step
uint32 row_step
uint8[] data
bool is_dense
================================================================================
MSG: sensor_msgs/PointField
string name
uint32 offset
uint8 datatype
uint32 count""" + HEADER
TFMSG = """geometry_msgs/TransformStamped[] transforms
================================================================================
MSG: geometry_msgs/TransformStamped
std_msgs/Header header
string child_frame_id
geometry_msgs/Transform transform
================================================================================
MSG: geometry_msgs/Transform
geometry_msgs/Vector3 translation
geometry_msgs/Quaternion rotation""" + HEADER + VEC
JPEG = """std_msgs/Header header
string format
uint8[] data""" + HEADER
INFO = """std_msgs/Header header
uint32 height
uint32 width
string distortion_model
float64[] d
float64[9] k
float64[9] r
float64[12] p
uint32 binning_x
uint32 binning_y
sensor_msgs/RegionOfInterest roi
================================================================================
MSG: sensor_msgs/RegionOfInterest
uint32 x_offset
uint32 y_offset
uint32 height
uint32 width
bool do_rectify""" + HEADER


def stamp(t):
    return {"sec": int(t), "nanosec": int(round((t - int(t)) * 1e9))}


def cloud_msg(t, points, frame="lidar", extra_field=False):
    """xyz float32 + intensity float32 (+ 4 padding bytes when extra_field)."""
    step = 20 if extra_field else 16
    buf = bytearray()
    for p in points:
        buf += np.array(p, dtype="<f4").tobytes() + (b"\0" * 4 if extra_field else b"")
    fields = [{"name": n, "offset": 4 * i, "datatype": 7, "count": 1}
              for i, n in enumerate(("x", "y", "z", "intensity"))]
    return {"header": {"stamp": stamp(t), "frame_id": frame}, "height": 1,
            "width": len(points), "fields": fields, "is_bigendian": False,
            "point_step": step, "row_step": step * len(points), "data": bytes(buf),
            "is_dense": True}


def tf(t, parent, child, xyz, yaw=0.0):
    return {"header": {"stamp": stamp(t), "frame_id": parent}, "child_frame_id": child,
            "transform": {"translation": dict(zip("xyz", xyz)),
                          "rotation": {"x": 0.0, "y": 0.0, "z": math.sin(yaw / 2),
                                       "w": math.cos(yaw / 2)}}}


def recording(path, n=4, speed=2.0, cameras=True, odom_frame="odom", tf_times=None):
    """The vehicle drives +x at *speed* m/s; a sweep every 0.1 s at t=10+0.1k.
    base_link -> lidar is static (1 m up); odom -> base_link moves."""
    with open(path, "wb") as fh:
        w = writer_mod.Writer(fh)
        sc = w.register_msgdef("sensor_msgs/msg/PointCloud2", CLOUD)
        st = w.register_msgdef("tf2_msgs/msg/TFMessage", TFMSG)
        si = w.register_msgdef("sensor_msgs/msg/CompressedImage", JPEG)
        sn = w.register_msgdef("sensor_msgs/msg/CameraInfo", INFO)
        ns = lambda t: int(t * 1e9)
        w.write_message("/tf_static", st, {"transforms": [
            tf(0, "base_link", "lidar", (0, 0, 1)),
            tf(0, "base_link", "camera_optical", (1.0, 0, 1.5))]}, ns(9.0))
        for t in (tf_times if tf_times is not None else [9.95 + 0.2 * j for j in range(n)]):
            w.write_message("/tf", st, {"transforms": [
                tf(t, odom_frame, "base_link", (speed * (t - 10.0), 0, 0))]}, ns(t))
        for k in range(n):
            t = 10.0 + 0.1 * k
            w.write_message("/lidar/points", sc, cloud_msg(
                t, [(5.0, 0.0, 0.0, 0.5), (float("nan"), 0.0, 0.0, 0.1), (1.0, 2.0, 3.0, 0.9)]),
                ns(t))
            if cameras:
                w.write_message("/cam/front/image_raw/compressed", si, {
                    "header": {"stamp": stamp(t + 0.02), "frame_id": "camera_optical"},
                    "format": "jpeg", "data": b"\xff\xd8fake%d\xff\xd9" % k}, ns(t + 0.02))
        if cameras:
            w.write_message("/cam/front/camera_info", sn, {
                "header": {"stamp": stamp(10.0), "frame_id": "camera_optical"},
                "height": 480, "width": 640, "distortion_model": "plumb_bob",
                "d": [0.1, -0.05, 0.0, 0.0, 0.0], "k": [500.0, 0, 320, 0, 500, 240, 0, 0, 1],
                "r": [1.0, 0, 0, 0, 1, 0, 0, 0, 1], "p": [0.0] * 12, "binning_x": 0,
                "binning_y": 0, "roi": {"x_offset": 0, "y_offset": 0, "height": 0,
                                        "width": 0, "do_rectify": False}}, ns(10.0))
        w.finish()


def parse(tmp_path, **opts):
    return MCAPImporter().parse_directory(str(tmp_path / "rec.mcap"),
                                          dict({"output_dir": str(tmp_path / "out")}, **opts))


def test_clouds_become_a_sequence_with_interpolated_poses(tmp_path):
    recording(tmp_path / "rec.mcap")
    result = parse(tmp_path)
    (item,) = result.images
    cloud = item.extra["point_cloud"]
    assert len(cloud["frames"]) == 4
    media = tmp_path / "out" / "media"
    pts = np.fromfile(media / cloud["frames"][0], dtype=np.float32).reshape(-1, 4)
    assert pts.tolist() == [[5.0, 0.0, 0.0, 0.5], [1.0, 2.0, 3.0, pytest.approx(0.9)]]
    # The pose at t=10.1 sits between /tf at 9.95 and 10.15: x = 2 m/s * 0.1 s.
    pose = cloud["poses"][1]
    assert pose[0][3] == pytest.approx(0.2) and pose[2][3] == pytest.approx(1.0)
    assert result.project["media_root"] == str(media)


def test_a_picture_is_matched_and_calibrated_through_the_world_frame(tmp_path):
    recording(tmp_path / "rec.mcap")
    (item,) = parse(tmp_path).images
    (cam,) = item.extra["calibration"]["cameras"]
    assert cam["intrinsics"] == [[500.0, 0, 320], [0, 500.0, 240], [0, 0, 1]]
    assert cam["distortion"] == [0.1, -0.05, 0.0, 0.0, 0.0]
    assert all(cam["image"]) and len(cam["image"]) == 4
    path = tmp_path / "out" / "media" / cam["image"][0]
    assert path.read_bytes().startswith(b"\xff\xd8")
    # lidar (1 m up) to camera (1 m ahead, 1.5 m up) with the vehicle moving
    # 2 m/s * 0.02 s ahead between the sweep and the picture: x = -1 - 0.04.
    rt = cam["frame_extrinsics"][2]
    assert rt[0][3] == pytest.approx(-1.04) and rt[2][3] == pytest.approx(-0.5)


def test_a_static_tree_gives_no_poses_and_says_so(tmp_path):
    recording(tmp_path / "rec.mcap", tf_times=[])
    result = parse(tmp_path, cameras="none")
    assert "poses" not in result.images[0].extra["point_cloud"]
    assert any("no ego poses" in w for w in result.warnings)


def test_a_sweep_far_from_any_transform_is_left_out(tmp_path):
    # /tf only around t=10.0: the sweeps at 10.2 and 10.3 are 0.15+ s past it.
    recording(tmp_path / "rec.mcap", tf_times=[9.95, 10.05])
    result = parse(tmp_path, cameras="none")
    assert len(result.images[0].extra["point_cloud"]["frames"]) == 2
    assert any("left out 2 cloud" in w for w in result.warnings)


def test_frames_per_item_and_stride(tmp_path):
    recording(tmp_path / "rec.mcap", n=5)
    result = parse(tmp_path, frames_per_item=2, cameras="none")
    assert [len(i.extra["point_cloud"]["frames"]) for i in result.images] == [2, 2, 1]
    assert [i.instance_id for i in result.images] == ["rec_000", "rec_001", "rec_002"]
    result = MCAPImporter().parse_directory(str(tmp_path / "rec.mcap"), {
        "output_dir": str(tmp_path / "out2"), "stride": 2, "cameras": "none"})
    assert len(result.images[0].extra["point_cloud"]["frames"]) == 3


def test_padded_points_and_a_bad_cloud(tmp_path):
    from types import SimpleNamespace as NS

    def as_msg(d):
        return NS(**dict(d, fields=[NS(**f) for f in d["fields"]]))
    msg = as_msg(cloud_msg(0, [(1, 2, 3, 4), (5, 6, 7, 8)], extra_field=True))
    assert cloud_points(msg).tolist() == [[1, 2, 3, 4], [5, 6, 7, 8]]
    short = as_msg(dict(cloud_msg(0, [(1, 2, 3, 4)]), width=3, row_step=48))
    with pytest.raises(ValueError, match="shorter"):
        cloud_points(short)
    wide = as_msg(dict(cloud_msg(0, [(1, 2, 3, 4)]), point_step=8, row_step=8))
    with pytest.raises(ValueError, match="do not fit"):
        cloud_points(wide)


def test_slerp_lookup_between_two_headings():
    tree = TransformTree()
    tree.add("map", "car", 0.0, (0, 0, 0), (0, 0, 0, 1), False)
    tree.add("map", "car", 1.0, (0, 0, 0), (0, 0, math.sin(math.pi / 4), math.cos(math.pi / 4)),
             False)
    m = tree.lookup("car", "map", 0.5)
    assert math.atan2(m[1][0], m[0][0]) == pytest.approx(math.pi / 4)
    assert tree.lookup("car", "map", 1.2) is None        # past the slack


def test_the_cli_writes_a_runnable_project(tmp_path):
    recording(tmp_path / "rec.mcap")
    out = tmp_path / "proj"
    r = subprocess.run([sys.executable, "-m", "potato.importers", "--input",
                        str(tmp_path / "rec.mcap"), "--output-dir", str(out),
                        "--mcap-frames-per-item", "3"],
                       capture_output=True, text=True,
                       env=dict(os.environ, PYTHONPATH=os.getcwd()))
    assert r.returncode == 0, r.stderr + r.stdout
    text = (out / "data" / "rec.json").read_text()
    items = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert len(items) == 2
    assert items[0]["point_cloud"]["frames"][0].endswith("000000.bin")
    assert (out / "media" / items[0]["point_cloud"]["frames"][0]).is_file()
    config = (out / "config.yaml").read_text()
    assert "spatial_annotation" in config and "media" in config


RAW = """std_msgs/Header header
uint32 height
uint32 width
string encoding
uint8 is_bigendian
uint32 step
uint8[] data""" + HEADER
ODOM = """std_msgs/Header header
string child_frame_id
geometry_msgs/PoseWithCovariance pose
geometry_msgs/TwistWithCovariance twist
================================================================================
MSG: geometry_msgs/PoseWithCovariance
geometry_msgs/Pose pose
float64[36] covariance
================================================================================
MSG: geometry_msgs/Pose
geometry_msgs/Point position
geometry_msgs/Quaternion orientation
================================================================================
MSG: geometry_msgs/Point
float64 x
float64 y
float64 z
================================================================================
MSG: geometry_msgs/TwistWithCovariance
geometry_msgs/Twist twist
float64[36] covariance
================================================================================
MSG: geometry_msgs/Twist
geometry_msgs/Vector3 linear
geometry_msgs/Vector3 angular""" + HEADER + VEC


def test_a_raw_picture_is_written_as_png_and_unmatched_ones_are_not_written(tmp_path):
    pytest.importorskip("PIL")
    with open(tmp_path / "rec.mcap", "wb") as fh:
        w = writer_mod.Writer(fh)
        sc = w.register_msgdef("sensor_msgs/msg/PointCloud2", CLOUD)
        sr = w.register_msgdef("sensor_msgs/msg/Image", RAW)
        w.write_message("/points", sc, cloud_msg(10.0, [(1, 0, 0, 0)]), 10_000_000_000)
        for t in (10.01, 11.0):          # the second is 1 s from any sweep
            w.write_message("/cam/image_raw", sr, {
                "header": {"stamp": stamp(t), "frame_id": "cam"}, "height": 1, "width": 2,
                "encoding": "rgb8", "is_bigendian": 0, "step": 6,
                "data": bytes([255, 0, 0, 0, 255, 0])}, int(t * 1e9))
        w.finish()
    result = parse(tmp_path)
    pics = list((tmp_path / "out" / "media" / "rec" / "cam_image_raw").iterdir())
    assert [p.suffix for p in pics] == [".png"]
    from PIL import Image
    assert Image.open(pics[0]).getpixel((0, 0)) == (255, 0, 0)
    # No CameraInfo: the pictures cannot be placed, and the import says so.
    assert "calibration" not in result.images[0].extra
    assert any("no calibration for /cam/image_raw" in w for w in result.warnings)


def test_odometry_gives_the_poses(tmp_path):
    with open(tmp_path / "rec.mcap", "wb") as fh:
        w = writer_mod.Writer(fh)
        sc = w.register_msgdef("sensor_msgs/msg/PointCloud2", CLOUD)
        so = w.register_msgdef("nav_msgs/msg/Odometry", ODOM)
        zero = {"x": 0.0, "y": 0.0, "z": 0.0}
        for t, x in ((9.9, 0.0), (10.3, 4.0)):
            w.write_message("/odom", so, {
                "header": {"stamp": stamp(t), "frame_id": "map"}, "child_frame_id": "lidar",
                "pose": {"pose": {"position": {"x": x, "y": 0.0, "z": 0.0},
                                  "orientation": {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0}},
                         "covariance": [0.0] * 36},
                "twist": {"twist": {"linear": zero, "angular": zero},
                          "covariance": [0.0] * 36}}, int(t * 1e9))
        w.write_message("/points", sc, cloud_msg(10.1, [(1, 0, 0, 0)]), 10_100_000_000)
        w.finish()
    plain = parse(tmp_path, cameras="none")
    assert "poses" not in plain.images[0].extra["point_cloud"]     # /odom not asked for
    result = MCAPImporter().parse_directory(str(tmp_path / "rec.mcap"), {
        "output_dir": str(tmp_path / "o2"), "odometry_topic": "/odom"})
    (pose,) = result.images[0].extra["point_cloud"]["poses"]
    assert pose[0][3] == pytest.approx(2.0)          # halfway from x=0 to x=4


def test_bad_options_name_the_problem(tmp_path):
    recording(tmp_path / "rec.mcap")
    with pytest.raises(ValueError, match="Not image topics.*/tf"):
        parse(tmp_path, cameras="/tf")
    with pytest.raises(ValueError, match="nowhere is not above lidar"):
        parse(tmp_path, world_frame="nowhere")
    with pytest.raises(ValueError, match="needs --output-dir"):
        MCAPImporter().parse_directory(str(tmp_path / "rec.mcap"), {})


def test_a_bag_folder_is_read(tmp_path):
    bag = tmp_path / "bag"
    bag.mkdir()
    recording(bag / "bag_0.mcap", cameras=False)
    (bag / "metadata.yaml").write_text("rosbag2_bagfile_information: {}\n")
    result = MCAPImporter().parse_directory(str(bag), {"output_dir": str(tmp_path / "out")})
    assert [i.instance_id for i in result.images] == ["bag"]
    from potato.importers.cli import _detect_directory_format
    assert _detect_directory_format(str(bag)) == "mcap"


def _write(path, clouds=(), pictures=(), tfs=(), info=True):
    """clouds: (log order) stamps; pictures: (stamp, encoding or None for
    jpeg); tfs: stamps of odom -> base_link (vehicle at 2 m/s)."""
    with open(path, "wb") as fh:
        w = writer_mod.Writer(fh)
        sc = w.register_msgdef("sensor_msgs/msg/PointCloud2", CLOUD)
        st = w.register_msgdef("tf2_msgs/msg/TFMessage", TFMSG)
        si = w.register_msgdef("sensor_msgs/msg/CompressedImage", JPEG)
        sr = w.register_msgdef("sensor_msgs/msg/Image", RAW)
        sn = w.register_msgdef("sensor_msgs/msg/CameraInfo", INFO)
        w.write_message("/tf_static", st, {"transforms": [
            tf(0, "base_link", "lidar", (0, 0, 1)),
            tf(0, "base_link", "camera_optical", (1.0, 0, 1.5))]}, 1)
        for t in tfs:
            w.write_message("/tf", st, {"transforms": [
                tf(t, "odom", "base_link", (2.0 * (t - 10.0), 0, 0))]}, int(t * 1e9))
        for n, t in enumerate(clouds):
            t, logged = t if isinstance(t, tuple) else (t, t)
            w.write_message("/lidar/points", sc, cloud_msg(t, [(float(n), 0, 0, 0)]),
                            int(logged * 1e9))
        for t, enc in pictures:
            if enc is None:
                w.write_message("/cam/front/image_raw/compressed", si, {
                    "header": {"stamp": stamp(t), "frame_id": "camera_optical"},
                    "format": "jpeg", "data": b"\xff\xd8x\xff\xd9"}, int(t * 1e9))
            else:
                w.write_message("/cam/front/image_raw", sr, {
                    "header": {"stamp": stamp(t), "frame_id": "camera_optical"},
                    "height": 1, "width": 1, "encoding": enc, "is_bigendian": 0, "step": 3,
                    "data": bytes([10, 20, 30])}, int(t * 1e9))
        if info:
            w.write_message("/cam/front/camera_info", sn, {
                "header": {"stamp": stamp(10.0), "frame_id": "camera_optical"},
                "height": 480, "width": 640, "distortion_model": "plumb_bob",
                "d": [0.0] * 5, "k": [500.0, 0, 320, 0, 500, 240, 0, 0, 1],
                "r": [1.0, 0, 0, 0, 1, 0, 0, 0, 1], "p": [0.0] * 12, "binning_x": 0,
                "binning_y": 0, "roi": {"x_offset": 0, "y_offset": 0, "height": 0,
                                        "width": 0, "do_rectify": False}}, 2)
        w.finish()


def test_a_sweep_with_no_picture_close_enough_has_none(tmp_path):
    _write(tmp_path / "rec.mcap", clouds=(10.0, 10.5), pictures=((10.01, None),),
           tfs=(9.9, 10.6))
    (cam,) = parse(tmp_path).images[0].extra["calibration"]["cameras"]
    assert bool(cam["image"][0]) and cam["image"][1] == ""      # 0.49 s > 0.05 s


def test_clouds_logged_out_of_order_are_put_in_time_order(tmp_path):
    # Stamped 10.1 but logged first (at 10.05), then stamped 10.0, logged at
    # 10.3: a driver that publishes late. The header stamp is the sweep's time.
    _write(tmp_path / "rec.mcap", clouds=((10.1, 10.05), (10.0, 10.3)), tfs=(9.9, 10.2))
    cloud = parse(tmp_path, cameras="none").images[0].extra["point_cloud"]
    first = np.fromfile(tmp_path / "out" / "media" / cloud["frames"][0], dtype=np.float32)
    assert first[0] == 1.0                    # the second message logged, stamped 10.0
    assert cloud["poses"][0][0][3] == pytest.approx(0.0)
    assert cloud["poses"][1][0][3] == pytest.approx(0.2)


def test_a_picture_with_no_transform_at_its_time_is_not_shown(tmp_path):
    # /tf covers 9.95-10.05 (+0.1 s slack). The sweep at 10.12 is posed; its
    # nearest picture, at 10.16, is 0.11 s past the last transform, so it
    # cannot be placed.
    _write(tmp_path / "rec.mcap", clouds=(9.96, 10.12),
           pictures=((9.96, None), (10.16, None)), tfs=(9.95, 10.05))
    (cam,) = parse(tmp_path).images[0].extra["calibration"]["cameras"]
    assert cam["image"][0] and cam["image"][1] == ""


def test_bgr_pictures_are_swapped_to_rgb(tmp_path):
    pytest.importorskip("PIL")
    from PIL import Image
    _write(tmp_path / "rec.mcap", clouds=(10.0,), pictures=((10.0, "bgr8"),),
           tfs=(9.9, 10.1))
    (cam,) = parse(tmp_path).images[0].extra["calibration"]["cameras"]
    assert Image.open(tmp_path / "out" / "media" / cam["image"][0]).getpixel((0, 0)) == (30, 20, 10)


def test_the_url_prefix_goes_on_stored_paths_not_on_disk(tmp_path):
    recording(tmp_path / "rec.mcap")
    (item,) = parse(tmp_path, image_url_prefix="https://cdn.example/drive").images
    assert item.extra["point_cloud"]["frames"][0] == \
        "https://cdn.example/drive/rec/lidar_points/000000.bin"
    assert item.extra["calibration"]["cameras"][0]["image"][0].startswith("https://cdn.example/")
    assert (tmp_path / "out" / "media" / "rec" / "lidar_points" / "000000.bin").is_file()


def test_a_split_bag_is_one_recording_in_split_order(tmp_path):
    bag = tmp_path / "drive"
    bag.mkdir()
    # ROS 2 splits a long bag into drive_0, drive_1, ... drive_10: the clouds
    # continue across files, and drive_2 comes before drive_10.
    for part, t in ((0, 10.0), (2, 10.2), (10, 10.3), (1, 10.1)):
        _write(bag / ("drive_%d.mcap" % part), clouds=(t,), tfs=(t - 0.05, t + 0.05))
    result = MCAPImporter().parse_directory(str(bag), {
        "output_dir": str(tmp_path / "out"), "cameras": "none"})
    (item,) = result.images
    assert item.instance_id == "drive"
    poses = item.extra["point_cloud"]["poses"]
    assert [round(p[0][3], 3) for p in poses] == [0.0, 0.2, 0.4, 0.6]
    from potato.importers.mcap_importer import mcap_files
    assert [os.path.basename(f) for f in mcap_files(str(bag))] == [
        "drive_0.mcap", "drive_1.mcap", "drive_2.mcap", "drive_10.mcap"]


# ---- review round 1 -------------------------------------------------------

def _mini(path, write):
    """A recording with a cloud at t=10 on /points, plus whatever *write* adds."""
    with open(path, "wb") as fh:
        w = writer_mod.Writer(fh)
        sch = {"cloud": w.register_msgdef("sensor_msgs/msg/PointCloud2", CLOUD),
               "tf": w.register_msgdef("tf2_msgs/msg/TFMessage", TFMSG),
               "jpeg": w.register_msgdef("sensor_msgs/msg/CompressedImage", JPEG),
               "raw": w.register_msgdef("sensor_msgs/msg/Image", RAW),
               "info": w.register_msgdef("sensor_msgs/msg/CameraInfo", INFO),
               "odom": w.register_msgdef("nav_msgs/msg/Odometry", ODOM)}
        write(w, sch)
        w.finish()


def _info(w, sch, topic, t=10.0, **over):
    msg = {"header": {"stamp": stamp(t), "frame_id": "lidar"}, "height": 480, "width": 640,
           "distortion_model": "plumb_bob", "d": [0.1, -0.05, 0.0, 0.0, 0.0],
           "k": [500.0, 0, 320, 0, 500, 240, 0, 0, 1], "r": [1.0, 0, 0, 0, 1, 0, 0, 0, 1],
           "p": [400.0, 0, 300, 0, 0, 400, 200, 0, 0, 0, 1, 0], "binning_x": 0,
           "binning_y": 0, "roi": {"x_offset": 0, "y_offset": 0, "height": 0, "width": 0,
                                   "do_rectify": False}}
    msg.update(over)
    w.write_message(topic, sch["info"], msg, int(t * 1e9))


def _jpeg(w, sch, topic, t=10.0, frame="lidar"):
    w.write_message(topic, sch["jpeg"], {"header": {"stamp": stamp(t), "frame_id": frame},
                                         "format": "jpeg", "data": b"\xff\xd8x\xff\xd9"},
                    int(t * 1e9))


def test_a_dot_topic_cannot_write_outside_media(tmp_path):
    from potato.importers.mcap_importer import _inside, _safe_name
    assert _safe_name("/..") == "topic" and _safe_name("/../..") == "topic"
    assert _safe_name("/.hidden") == "hidden"
    with pytest.raises(ValueError, match="outside"):
        _inside(str(tmp_path / "media"), "../x.bin")

    def write(w, sch):
        w.write_message("/..", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
        _jpeg(w, sch, "/../..")
    _mini(tmp_path / "rec.mcap", write)
    result = parse(tmp_path, lidar_topic="/..")
    frame = result.images[0].extra["point_cloud"]["frames"][0]
    assert frame.startswith("rec/topic/")
    media = (tmp_path / "out" / "media").resolve()
    written = [p for p in (tmp_path).rglob("*") if p.is_file() and p.suffix in (".bin", ".jpg")]
    assert written and all(media in p.resolve().parents for p in written)


NS_ = 1_000_000_000


def test_cameras_whose_names_clash_keep_their_own_pictures(tmp_path):
    def write(w, sch):
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
        for topic in ("/cam_front", "/cam/front"):
            _jpeg(w, sch, topic)
            _info(w, sch, topic + "/camera_info")
    _mini(tmp_path / "rec.mcap", write)
    cams = parse(tmp_path).images[0].extra["calibration"]["cameras"]
    assert len({c["name"] for c in cams}) == 2
    assert len({c["image"][0] for c in cams}) == 2


def test_a_broken_raw_picture_is_left_out_not_fatal(tmp_path):
    def write(w, sch):
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
        w.write_message("/cam/image_raw", sch["raw"], {
            "header": {"stamp": stamp(10.0), "frame_id": "lidar"}, "height": 4, "width": 4,
            "encoding": "rgb8", "is_bigendian": 0, "step": 12, "data": b"\0" * 10}, 10 * NS_)
    _mini(tmp_path / "rec.mcap", write)
    result = parse(tmp_path)
    assert len(result.images) == 1
    assert any("left out (a 4x4 rgb8 picture" in w for w in result.warnings)


def test_rectified_pictures_use_p_and_no_distortion(tmp_path):
    def write(w, sch):
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
        _jpeg(w, sch, "/cam/front/image_rect_color")
        _info(w, sch, "/cam/front/camera_info")
    _mini(tmp_path / "rec.mcap", write)
    (cam,) = parse(tmp_path).images[0].extra["calibration"]["cameras"]
    assert cam["intrinsics"] == [[400.0, 0.0, 300.0], [0.0, 400.0, 200.0], [0.0, 0.0, 1.0]]
    assert cam["distortion"] == [0.0] * 5


def test_a_fisheye_model_is_not_passed_off_as_plumb_bob(tmp_path):
    def write(w, sch):
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
        _jpeg(w, sch, "/cam/image_raw/compressed")
        _info(w, sch, "/cam/camera_info", distortion_model="equidistant",
              d=[0.1, 0.01, 0.0, 0.0])
    _mini(tmp_path / "rec.mcap", write)
    result = parse(tmp_path)
    assert result.images[0].extra["calibration"]["cameras"][0]["distortion"] == [0.0] * 5
    assert any("equidistant" in w for w in result.warnings)


def test_a_second_parent_is_reported(tmp_path):
    def write(w, sch):
        w.write_message("/tf", sch["tf"], {"transforms": [
            tf(9.9, "odom", "lidar", (0, 0, 0)), tf(9.9, "map", "lidar", (5, 0, 0))]}, 1)
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
    _mini(tmp_path / "rec.mcap", write)
    result = parse(tmp_path)
    assert any("give lidar the parent map, but it already has odom" in w
               for w in result.warnings)


def test_odometry_replaces_tf_on_the_same_frame(tmp_path):
    zero = {"x": 0.0, "y": 0.0, "z": 0.0}

    def odom(w, sch, t, x):
        w.write_message("/odom", sch["odom"], {
            "header": {"stamp": stamp(t), "frame_id": "odom"}, "child_frame_id": "lidar",
            "pose": {"pose": {"position": {"x": x, "y": 0.0, "z": 0.0},
                              "orientation": {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0}},
                     "covariance": [0.0] * 36},
            "twist": {"twist": {"linear": zero, "angular": zero}, "covariance": [0.0] * 36}},
            int(t * 1e9))

    def write(w, sch):
        # /tf says x=0 at 9.9 and 10.1; /odom says x=1 at 9.95 and 10.15.
        for t in (9.9, 10.1):
            w.write_message("/tf", sch["tf"], {"transforms": [
                tf(t, "odom", "lidar", (0.0, 0, 0))]}, int(t * 1e9))
            odom(w, sch, t + 0.05, 1.0)
        for t in (9.92, 10.0):
            w.write_message("/points", sch["cloud"], cloud_msg(t, [(1, 0, 0, 0)]), int(t * 1e9))
    _mini(tmp_path / "rec.mcap", write)
    result = parse(tmp_path, odometry_topic="/odom")
    poses = result.images[0].extra["point_cloud"]["poses"]
    # Odometry only: x=1 at both sweeps. Mixed with /tf, the sweep at 9.92
    # would sit between /tf's x=0 at 9.9 and /odom's x=1 at 9.95.
    assert [p[0][3] for p in poses] == [pytest.approx(1.0)] * 2
    assert any("/odom replaces the /tf transforms of lidar" in w for w in result.warnings)


def test_a_transform_loop_is_reported_not_followed(tmp_path):
    def write(w, sch):
        w.write_message("/tf_static", sch["tf"], {"transforms": [
            tf(0, "odom", "lidar", (0, 0, 0)), tf(0, "lidar", "odom", (1, 0, 0))]}, 1)
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
    _mini(tmp_path / "rec.mcap", write)
    result = parse(tmp_path)
    assert any("give odom the parent lidar" in w and "close a loop" in w
               for w in result.warnings)


def test_a_one_sample_transform_holds_for_the_whole_recording(tmp_path):
    def write(w, sch):
        w.write_message("/tf", sch["tf"], {"transforms": [
            tf(9.0, "map", "odom", (100.0, 0, 0))]}, 9 * NS_)
        for t in (9.9, 10.6):
            w.write_message("/tf", sch["tf"], {"transforms": [
                tf(t, "odom", "lidar", (0, 0, 0))]}, int(t * 1e9))
        for t in (10.0, 10.5):
            w.write_message("/points", sch["cloud"], cloud_msg(t, [(1, 0, 0, 0)]), int(t * 1e9))
    _mini(tmp_path / "rec.mcap", write)
    poses = parse(tmp_path).images[0].extra["point_cloud"]["poses"]
    assert [p[0][3] for p in poses] == [pytest.approx(100.0)] * 2


def test_metadata_lists_the_bags_files_and_loose_files_stay_out(tmp_path):
    bag = tmp_path / "drive"
    bag.mkdir()
    _write(bag / "drive_0.mcap", clouds=(10.0,), tfs=(9.9, 10.1))
    _write(bag / "drive_1.mcap", clouds=(10.1,), tfs=(10.0, 10.2))
    _write(bag / "loose.mcap", clouds=(50.0,), tfs=(49.9, 50.1))
    (bag / "metadata.yaml").write_text(
        "rosbag2_bagfile_information:\n  relative_file_paths:\n"
        "    - drive_0.mcap\n    - drive_1.mcap\n    - ../outside.mcap\n")
    result = MCAPImporter().parse_directory(str(bag), {"output_dir": str(tmp_path / "out"),
                                                       "cameras": "none"})
    assert len(result.images[0].extra["point_cloud"]["frames"]) == 2


def test_files_from_two_folders_are_two_recordings(tmp_path):
    for d in ("a", "b"):
        (tmp_path / d / "bag").mkdir(parents=True)
        _write(tmp_path / d / "bag" / "bag_0.mcap", clouds=(10.0,), tfs=(9.9, 10.1))
        _write(tmp_path / d / "bag" / "bag_1.mcap", clouds=(10.1,), tfs=(10.0, 10.2))
    files = sorted(str(p) for p in tmp_path.rglob("*.mcap"))
    result = MCAPImporter().parse({"mcap_files": files}, {
        "output_dir": str(tmp_path / "out"), "cameras": "none"})
    ids = [i.instance_id for i in result.images]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert all(len(i.extra["point_cloud"]["frames"]) == 2 for i in result.images)


@pytest.mark.parametrize("opt,value,needle", [
    ("stride", 0, "stride"), ("stride", -3, "stride"),
    ("frames_per_item", 0, "frames per item"), ("max_skew", -1, "skew")])
def test_bad_numbers_are_refused(tmp_path, opt, value, needle):
    recording(tmp_path / "rec.mcap")
    with pytest.raises(ValueError, match=needle):
        parse(tmp_path, **{opt: value})


def test_a_picture_exactly_max_skew_away_is_used(tmp_path):
    def write(w, sch):
        for t in (10.0, 10.1):
            w.write_message("/points", sch["cloud"], cloud_msg(t, [(1, 0, 0, 0)]), int(t * 1e9))
            _jpeg(w, sch, "/cam/image_raw/compressed", t + 0.05)
        _info(w, sch, "/cam/camera_info")
    _mini(tmp_path / "rec.mcap", write)
    (cam,) = parse(tmp_path).images[0].extra["calibration"]["cameras"]
    assert all(cam["image"])


def test_an_unstamped_driver_falls_back_to_log_time(tmp_path):
    def write(w, sch):
        for t in (10.0, 10.1):
            w.write_message("/points", sch["cloud"], cloud_msg(0.0, [(1, 0, 0, 0)]),
                            int(t * 1e9))
    _mini(tmp_path / "rec.mcap", write)
    result = parse(tmp_path)
    assert "10.000 to 10.100 s" in result.images[0].extra["notes"]
    assert any("no header stamp" in w for w in result.warnings)


@pytest.mark.parametrize("enc,data,step,mode", [
    ("rgba8", bytes([1, 2, 3, 255]), 4, "RGBA"), ("mono16", bytes([0, 1]), 2, "I;16")])
def test_more_raw_encodings(tmp_path, enc, data, step, mode):
    pytest.importorskip("PIL")
    from PIL import Image

    def write(w, sch):
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
        w.write_message("/cam/image_raw", sch["raw"], {
            "header": {"stamp": stamp(10.0), "frame_id": "lidar"}, "height": 1, "width": 1,
            "encoding": enc, "is_bigendian": 0, "step": step, "data": data}, 10 * NS_)
        _info(w, sch, "/cam/camera_info")
    _mini(tmp_path / "rec.mcap", write)
    (cam,) = parse(tmp_path).images[0].extra["calibration"]["cameras"]
    img = Image.open(tmp_path / "out" / "media" / cam["image"][0])
    assert img.mode == mode
    assert img.getpixel((0, 0)) == ((1, 2, 3, 255) if enc == "rgba8" else 256)


# ---- review round 2 -------------------------------------------------------

def test_a_broken_metadata_yaml_falls_back_and_never_breaks_detection(tmp_path):
    from potato.importers.cli import _detect_directory_format
    other = tmp_path / "proj"
    other.mkdir()
    (other / "metadata.yaml").write_text("{{{:::")
    (other / "x.json").write_text("{}")
    assert _detect_directory_format(str(other)) != "mcap"    # no crash
    bag = tmp_path / "bag"
    bag.mkdir()
    _write(bag / "bag_0.mcap", clouds=(10.0,), tfs=(9.9, 10.1))
    (bag / "metadata.yaml").write_text("{{{:::")
    result = MCAPImporter().parse_directory(str(bag), {"output_dir": str(tmp_path / "out"),
                                                       "cameras": "none"})
    assert len(result.images) == 1


def test_a_link_out_of_the_folder_is_not_read(tmp_path):
    from potato.importers.mcap_importer import mcap_files
    _write(tmp_path / "outside.mcap", clouds=(10.0,), tfs=(9.9, 10.1))
    bag = tmp_path / "bag"
    bag.mkdir()
    (bag / "link.mcap").symlink_to(tmp_path / "outside.mcap")
    assert mcap_files(str(bag)) == []
    with pytest.raises(ValueError, match="No MCAP file"):
        MCAPImporter().parse_directory(str(bag), {"output_dir": str(tmp_path / "out")})


def test_metadata_naming_nothing_usable_is_an_error(tmp_path):
    bag = tmp_path / "bag"
    bag.mkdir()
    _write(bag / "stray.mcap", clouds=(10.0,), tfs=(9.9, 10.1))
    (bag / "metadata.yaml").write_text(
        "rosbag2_bagfile_information:\n  relative_file_paths: [../elsewhere.mcap]\n")
    with pytest.raises(ValueError, match="none of them is an MCAP file inside"):
        MCAPImporter().parse_directory(str(bag), {"output_dir": str(tmp_path / "out")})


def test_odometry_replacing_tf_names_both_parents(tmp_path):
    zero = {"x": 0.0, "y": 0.0, "z": 0.0}

    def write(w, sch):
        w.write_message("/tf", sch["tf"], {"transforms": [
            tf(9.9, "map", "lidar", (0.0, 0, 0))]}, int(9.9e9))
        for t in (9.95, 10.05):
            w.write_message("/odom", sch["odom"], {
                "header": {"stamp": stamp(t), "frame_id": "odom"}, "child_frame_id": "lidar",
                "pose": {"pose": {"position": zero,
                                  "orientation": {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0}},
                         "covariance": [0.0] * 36},
                "twist": {"twist": {"linear": zero, "angular": zero},
                          "covariance": [0.0] * 36}}, int(t * 1e9))
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
    _mini(tmp_path / "rec.mcap", write)
    result = parse(tmp_path, odometry_topic="/odom")
    assert any("map -> lidar on /tf becomes odom -> lidar" in w for w in result.warnings)


def test_a_right_stereo_camera_is_warned_about(tmp_path):
    def write(w, sch):
        w.write_message("/points", sch["cloud"], cloud_msg(10.0, [(1, 0, 0, 0)]), 10 * NS_)
        _jpeg(w, sch, "/stereo/right/image_rect")
        _info(w, sch, "/stereo/right/camera_info", p=[400.0, 0, 300, -48.0, 0, 400, 200, 0,
                                                       0, 0, 1, 0])
    _mini(tmp_path / "rec.mcap", write)
    assert any("second camera of a stereo pair" in w for w in parse(tmp_path).warnings)
