"""Run on curry in the Waymo toolkit env. Writes a synthetic v2 segment as
Parquet with the toolkit's own schemas, then the toolkit's point clouds and
camera projections for it, as a fixture for Potato's importer tests.

usage: python make_fixture.py OUT_DIR

Run with waymo-open-dataset-tf-2-12-0 1.6.7 on TensorFlow 2.13 (its JAX
pin is gone from PyPI; install it with --no-deps, the parts used here do
not need JAX).
"""
import io
import json
import math
import sys
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import tensorflow as tf

import waymo_open_dataset.v2 as v2
from waymo_open_dataset.v2.perception.utils import lidar_utils
from waymo_open_dataset.utils import transform_utils
from waymo_open_dataset.wdl_limited.camera.ops import py_camera_model_ops

out = Path(sys.argv[1])
SEG = "1234567890_100_000_120_000"
rng = np.random.default_rng(7)


def rot(roll, pitch, yaw):
    return transform_utils.get_rotation_matrix(
        tf.constant(roll, tf.float64), tf.constant(pitch, tf.float64),
        tf.constant(yaw, tf.float64)).numpy()


def mat(r, t):
    m = np.eye(4)
    m[:3, :3] = r
    m[:3, 3] = t
    return m


def write(tag, cls, rows):
    schema = cls.schema()
    (out / tag).mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows, schema=schema)
    pq.write_table(table, out / tag / f"{SEG}.parquet")
    return table


TS = [1_550_000_000_000_000, 1_550_000_000_100_000]
frame_pose = {TS[0]: mat(rot(0.01, -0.02, 0.9), [1200.0, -340.0, 12.0]),
              TS[1]: mat(rot(0.012, -0.018, 0.93), [1200.8, -339.2, 12.05])}

# Lidar calibration: TOP with non-uniform inclinations, the others uniform.
# SIDE_LEFT faces left and REAR backwards, so the azimuth correction (the
# mount's yaw) is exercised near pi/2 and across the wrap at pi.
H_TOP, W_TOP, H_FR, W_FR = 8, 40, 6, 30
top_inc = np.sort(rng.uniform(-0.3, 0.05, H_TOP))
ext = {1: mat(rot(0.002, 0.001, 0.0035), [1.43, 0.0, 2.18]),
       2: mat(rot(0.01, -0.2, 0.05), [4.07, 0.0, 0.69]),
       3: mat(rot(-0.15, 0.01, math.pi / 2 + 0.02), [3.24, 1.03, 0.98]),
       5: mat(rot(0.01, 0.17, -3.0), [-1.12, -0.02, 0.97])}
cal_rows = [
    {"key.segment_context_name": SEG, "key.laser_name": 1,
     "[LiDARCalibrationComponent].extrinsic.transform": ext[1].reshape(-1).tolist(),
     "[LiDARCalibrationComponent].beam_inclination.min": float(top_inc[0]),
     "[LiDARCalibrationComponent].beam_inclination.max": float(top_inc[-1]),
     "[LiDARCalibrationComponent].beam_inclination.values": top_inc.tolist()},
    {"key.segment_context_name": SEG, "key.laser_name": 2,
     "[LiDARCalibrationComponent].extrinsic.transform": ext[2].reshape(-1).tolist(),
     "[LiDARCalibrationComponent].beam_inclination.min": -1.57,
     "[LiDARCalibrationComponent].beam_inclination.max": 0.52,
     "[LiDARCalibrationComponent].beam_inclination.values": None},
] + [
    {"key.segment_context_name": SEG, "key.laser_name": laser,
     "[LiDARCalibrationComponent].extrinsic.transform": ext[laser].reshape(-1).tolist(),
     "[LiDARCalibrationComponent].beam_inclination.min": -1.57,
     "[LiDARCalibrationComponent].beam_inclination.max": 0.52,
     "[LiDARCalibrationComponent].beam_inclination.values": None}
    for laser in (3, 5)
]
write("lidar_calibration", v2.LiDARCalibrationComponent, cal_rows)


def range_image(h, w):
    ri = np.zeros((h, w, 4), np.float32)
    ri[..., 0] = rng.uniform(1.0, 70.0, (h, w))
    ri[..., 0][rng.random((h, w)) < 0.15] = -1.0
    ri[..., 0][rng.random((h, w)) < 0.05] = 0.0
    ri[..., 1] = rng.uniform(0.0, 1.5, (h, w))
    ri[..., 2] = rng.uniform(0.0, 0.3, (h, w))
    return ri


lidar_rows, pose_rows, vp_rows = [], [], []
ris = {}
for ts in TS:
    vp_rows.append({"key.segment_context_name": SEG, "key.frame_timestamp_micros": ts,
                    "[VehiclePoseComponent].world_from_vehicle.transform":
                        frame_pose[ts].reshape(-1).tolist()})
    for laser, (h, w) in ((1, (H_TOP, W_TOP)), (2, (H_FR, W_FR)), (3, (5, 24)),
                          (5, (5, 24))):
        r1, r2 = range_image(h, w), range_image(h, w)
        ris[(ts, laser)] = (r1, r2)
        lidar_rows.append({
            "key.segment_context_name": SEG, "key.frame_timestamp_micros": ts,
            "key.laser_name": laser,
            "[LiDARComponent].range_image_return1.values": r1.reshape(-1).tolist(),
            "[LiDARComponent].range_image_return1.shape": [h, w, 4],
            "[LiDARComponent].range_image_return2.values": r2.reshape(-1).tolist(),
            "[LiDARComponent].range_image_return2.shape": [h, w, 4]})
    # TOP per-pixel pose: the frame pose, drifting across the sweep.
    fp = frame_pose[ts]
    yaw0 = math.atan2(fp[1, 0], fp[0, 0])
    pp = np.zeros((H_TOP, W_TOP, 6), np.float32)
    drift = np.linspace(-0.05, 0.05, W_TOP)
    pp[..., 0] = 0.01
    pp[..., 1] = -0.02
    pp[..., 2] = yaw0 + 0.01 * drift[None, :]
    pp[..., 3] = fp[0, 3] + 0.8 * drift[None, :]
    pp[..., 4] = fp[1, 3] + 0.6 * drift[None, :]
    pp[..., 5] = fp[2, 3]
    pose_rows.append({
        "key.segment_context_name": SEG, "key.frame_timestamp_micros": ts,
        "key.laser_name": 1,
        "[LiDARPoseComponent].range_image_return1.values": pp.reshape(-1).tolist(),
        "[LiDARPoseComponent].range_image_return1.shape": [H_TOP, W_TOP, 6]})
write("lidar", v2.LiDARComponent, lidar_rows)
write("lidar_pose", v2.LiDARPoseComponent, pose_rows)
write("vehicle_pose", v2.VehiclePoseComponent, vp_rows)

# The toolkit's clouds, per frame, lasers TOP then FRONT, return 1 then 2.
cal_by = {r["key.laser_name"]: v2.LiDARCalibrationComponent.from_dict(r) for r in cal_rows}
pose_by = {r["key.frame_timestamp_micros"]: v2.LiDARPoseComponent.from_dict(r)
           for r in pose_rows}
vp_by = {r["key.frame_timestamp_micros"]: v2.VehiclePoseComponent.from_dict(r)
         for r in vp_rows}
golden = {}
for row in lidar_rows:
    comp = v2.LiDARComponent.from_dict(row)
    ts, laser = row["key.frame_timestamp_micros"], row["key.laser_name"]
    for r, ri in ((1, comp.range_image_return1), (2, comp.range_image_return2)):
        if laser == 1:
            pts = lidar_utils.convert_range_image_to_point_cloud(
                ri, cal_by[laser], pose_by[ts].range_image_return1, vp_by[ts],
                keep_polar_features=True)
        else:
            pts = lidar_utils.convert_range_image_to_point_cloud(
                ri, cal_by[laser], keep_polar_features=True)
        golden[f"{ts}_{laser}_{r}"] = pts.numpy()

# Boxes (vehicle frame): two tracks over both frames.
box_rows = []
for ts in TS:
    for oid, typ, c, s, hd in (("trk_a", 1, [12.0, 3.0, 0.9], [4.5, 1.9, 1.6], 0.4),
                               ("trk_b", 2, [-6.0, -2.5, 0.8], [0.8, 0.7, 1.8], -2.9)):
        box_rows.append({
            "key.segment_context_name": SEG, "key.frame_timestamp_micros": ts,
            "key.laser_object_id": oid,
            "[LiDARBoxComponent].box.center.x": c[0],
            "[LiDARBoxComponent].box.center.y": c[1],
            "[LiDARBoxComponent].box.center.z": c[2],
            "[LiDARBoxComponent].box.size.x": s[0],
            "[LiDARBoxComponent].box.size.y": s[1],
            "[LiDARBoxComponent].box.size.z": s[2],
            "[LiDARBoxComponent].box.heading": hd,
            "[LiDARBoxComponent].type": typ,
            "[LiDARBoxComponent].num_lidar_points_in_box": 57,
            "[LiDARBoxComponent].num_top_lidar_points_in_box": 50})
write("lidar_box", v2.LiDARBoxComponent, box_rows)

# Box corners in the world frame via the toolkit's own box utilities.
from waymo_open_dataset.utils import box_utils
corners = {}
for b in box_rows:
    v = [b[f"[LiDARBoxComponent].box.{k}"] for k in
         ("center.x", "center.y", "center.z", "size.x", "size.y", "size.z", "heading")]
    cv = box_utils.get_upright_3d_box_corners(tf.constant([v], tf.float64)).numpy()[0]
    fp = frame_pose[b["key.frame_timestamp_micros"]]
    corners[f"{b['key.frame_timestamp_micros']}_{b['key.laser_object_id']}"] = \
        cv @ fp[:3, :3].T + fp[:3, 3]

# Camera FRONT and SIDE_LEFT, distorted, global shutter.
cam_ext = {1: mat(rot(-0.004, 0.012, -0.006), [1.54, -0.02, 2.11]),
           4: mat(rot(0.003, 0.01, 1.62), [1.25, 0.93, 2.06])}
intr = {1: [2055.6, 2055.6, 939.7, 641.1, 0.044, -0.33, 0.0007, -0.0004, 0.0],
        4: [2045.0, 2045.0, 960.3, 445.2, 0.031, -0.31, -0.0012, 0.0009, 0.02]}
size = {1: (1920, 1280), 4: (1920, 886)}
cc_rows = []
for cam in (1, 4):
    f_u, f_v, c_u, c_v, k1, k2, p1, p2, k3 = intr[cam]
    cc_rows.append({
        "key.segment_context_name": SEG, "key.camera_name": cam,
        **{f"[CameraCalibrationComponent].intrinsic.{k}": v for k, v in
           zip(("f_u", "f_v", "c_u", "c_v", "k1", "k2", "p1", "p2", "k3"), intr[cam])},
        "[CameraCalibrationComponent].extrinsic.transform": cam_ext[cam].reshape(-1).tolist(),
        "[CameraCalibrationComponent].width": size[cam][0],
        "[CameraCalibrationComponent].height": size[cam][1],
        "[CameraCalibrationComponent].rolling_shutter_direction": 5})
write("camera_calibration", v2.CameraCalibrationComponent, cc_rows)

from PIL import Image
buf = io.BytesIO()
Image.new("RGB", (16, 8), (90, 120, 150)).save(buf, format="JPEG")
jpeg = buf.getvalue()
ci_rows = []
pic_pose = {}
for ts in TS:
    for cam in (1, 4):
        # The vehicle moved a little between sweep and exposure.
        pp = frame_pose[ts] @ mat(rot(0.0, 0.0, 0.004 * cam), [0.35 * cam, 0.05, 0.0])
        pic_pose[(ts, cam)] = pp
        ci_rows.append({
            "key.segment_context_name": SEG, "key.frame_timestamp_micros": ts,
            "key.camera_name": cam,
            "[CameraImageComponent].image": jpeg,
            "[CameraImageComponent].pose.transform": pp.reshape(-1).tolist(),
            "[CameraImageComponent].velocity.linear_velocity.x": 0.0,
            "[CameraImageComponent].velocity.linear_velocity.y": 0.0,
            "[CameraImageComponent].velocity.linear_velocity.z": 0.0,
            "[CameraImageComponent].velocity.angular_velocity.x": 0.0,
            "[CameraImageComponent].velocity.angular_velocity.y": 0.0,
            "[CameraImageComponent].velocity.angular_velocity.z": 0.0,
            "[CameraImageComponent].pose_timestamp": ts * 1e-6,
            "[CameraImageComponent].rolling_shutter_params.shutter": 0.0,
            "[CameraImageComponent].rolling_shutter_params.camera_trigger_time": ts * 1e-6,
            "[CameraImageComponent].rolling_shutter_params.camera_readout_done_time":
                ts * 1e-6})
write("camera_image", v2.CameraImageComponent, ci_rows)

write("stats", v2.StatsComponent, [{
    "key.segment_context_name": SEG, "key.frame_timestamp_micros": TS[0],
    "[StatsComponent].time_of_day": "Day", "[StatsComponent].location": "location_sf",
    "[StatsComponent].weather": "sunny"}])

# Points in each camera's view, in the frame's vehicle frame, and the
# toolkit's pixel for each.
proj = {}
for ts in TS:
    for cam in (1, 4):
        n = 25
        # points along the camera's optical axis, spread across the view
        d = rng.uniform(8.0, 40.0, n)
        lat = rng.uniform(-0.35, 0.35, n) * d
        up = rng.uniform(-0.2, 0.2, n) * d
        in_cam = np.stack([d, lat, up], -1)
        cam_in_frame = np.linalg.inv(frame_pose[ts]) @ pic_pose[(ts, cam)] @ cam_ext[cam]
        veh = in_cam @ cam_in_frame[:3, :3].T + cam_in_frame[:3, 3]
        world = veh @ frame_pose[ts][:3, :3].T + frame_pose[ts][:3, 3]
        meta = list(pic_pose[(ts, cam)].reshape(-1)) + [0.0] * 6 + [ts * 1e-6, 0.0,
                                                                     ts * 1e-6, ts * 1e-6]
        uvok = py_camera_model_ops.world_to_image(
            tf.constant(cam_ext[cam], tf.float64), tf.constant(intr[cam], tf.float64),
            tf.constant([size[cam][0], size[cam][1], 5], tf.int32),
            tf.constant(meta, tf.float64), tf.constant(world, tf.float64)).numpy()
        proj[f"{ts}_{cam}"] = {"vehicle": veh.tolist(), "uv": uvok[:, :2].tolist(),
                               "ok": uvok[:, 2].tolist()}

np.savez_compressed(out / "toolkit_points.npz", **golden)
(out / "toolkit_projection.json").write_text(json.dumps(
    {"boxes_world_corners": {k: v.tolist() for k, v in corners.items()},
     "projection": proj}, indent=0))
print("ok", {k: v.shape for k, v in golden.items()})
print("projected ok:", {k: sum(v["ok"]) for k, v in proj.items()})
