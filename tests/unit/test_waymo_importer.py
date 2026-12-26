"""Waymo Open Dataset v2 segments as point-cloud sequences.

The fixture in tests/data/waymo_v2 was written by the Waymo toolkit itself
(waymo-open-dataset-tf-2-12-0 1.6.7, TensorFlow 2.13; make_fixture.py beside
it): the Parquet files use the toolkit's own schemas, and toolkit_points.npz
and toolkit_projection.json hold the toolkit's point clouds, camera
projections and box corners for them. These tests hold the importer, which
needs neither TensorFlow nor the toolkit, to those numbers."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")
feather = pytest.importorskip("pyarrow.feather")

from potato.export.spatial_utils import normalize_spatial_object  # noqa: E402
from potato.importers.waymo_importer import (WaymoImporter, inclinations,  # noqa: E402
                                             range_image_points)
from potato.media.calibration import parse_camera_dict, project_point  # noqa: E402
from potato.media.pointcloud import read_point_cloud  # noqa: E402
from potato.media.poses import quat_to_matrix  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[1] / "data" / "waymo_v2"
SEG = "1234567890_100_000_120_000"
GOLDEN = np.load(FIXTURE / "toolkit_points.npz")
REF = json.loads((FIXTURE / "toolkit_projection.json").read_text())
CAMERA_NUMBER = {"FRONT": 1, "SIDE_LEFT": 4}
LASERS = (1, 2, 3, 5)          # the fixture's: TOP, FRONT, SIDE_LEFT, REAR


def dataset(tmp_path, split="training"):
    """A copy of the fixture as a split folder (the toolkit's outputs left out)."""
    dest = tmp_path / "waymo" / split
    shutil.copytree(FIXTURE, dest, ignore=shutil.ignore_patterns("toolkit_*", "*.py",
                                                                 "README*"))
    return tmp_path / "waymo"


def run(tmp_path, **options):
    root = dataset(tmp_path)
    out = tmp_path / "out"
    result = WaymoImporter().parse_directory(str(root), dict(options, output_dir=str(out)))
    return result, out


def cloud(out, frame):
    t = feather.read_table(str(out / "media" / frame)).to_pydict()
    return np.stack([t["x"], t["y"], t["z"]], -1), np.asarray(t["intensity"])


def stamp(frame):
    return frame.rsplit("/", 1)[-1].split(".")[0]


def test_clouds_match_the_toolkit(tmp_path):
    result, out = run(tmp_path, returns="both")
    item = result.images[0]
    frames = item.extra["point_cloud"]["frames"]
    assert len(frames) == 2
    for frame in frames:
        xyz, intensity = cloud(out, frame)
        # TOP, FRONT, SIDE_LEFT (mounted at yaw pi/2) and REAR (at -3.0),
        # first return then second: the toolkit's polar features (range,
        # intensity, elongation) then x, y, z.
        ref = np.concatenate([GOLDEN[f"{stamp(frame)}_{laser}_{r}"]
                              for laser in LASERS for r in (1, 2)])
        assert xyz.shape == (ref.shape[0], 3)
        # The toolkit computes in float32 a kilometre from the origin.
        assert np.abs(xyz - ref[:, 3:]).max() < 1e-3
        assert np.array_equal(intensity, ref[:, 1].astype(np.float32))


def test_the_first_return_alone_by_default(tmp_path):
    result, out = run(tmp_path)
    for frame in result.images[0].extra["point_cloud"]["frames"]:
        xyz, _ = cloud(out, frame)
        ref = np.concatenate([GOLDEN[f"{stamp(frame)}_{laser}_1"] for laser in LASERS])
        assert np.abs(xyz - ref[:, 3:]).max() < 1e-3


@pytest.mark.parametrize("name,number", [("front", 2), ("SIDE_LEFT", 3), ("rear", 5)])
def test_one_lidar(tmp_path, name, number):
    result, out = run(tmp_path, lidars=name)
    frame = result.images[0].extra["point_cloud"]["frames"][0]
    xyz, _ = cloud(out, frame)
    ref = GOLDEN[f"{stamp(frame)}_{number}_1"]
    assert np.abs(xyz - ref[:, 3:]).max() < 1e-4


def test_pictures_project_where_the_toolkit_projects(tmp_path):
    result, _out = run(tmp_path)
    item = result.images[0]
    stamps = [stamp(f) for f in item.extra["point_cloud"]["frames"]]
    cams = {c["name"]: c for c in item.extra["calibration"]["cameras"]}
    assert set(cams) == {"FRONT", "SIDE_LEFT"}
    checked = 0
    for name, cam in cams.items():
        for k, ts in enumerate(stamps):
            ref = REF["projection"][f"{ts}_{CAMERA_NUMBER[name]}"]
            one = {key: v for key, v in cam.items() if key != "frame_extrinsics"}
            one["extrinsics"] = cam["frame_extrinsics"][k]
            model = parse_camera_dict(one)
            for point, uv, ok in zip(ref["vehicle"], ref["uv"], ref["ok"]):
                assert ok == 1.0
                u, v = project_point(model, point)
                assert abs(u - uv[0]) < 1e-3 and abs(v - uv[1]) < 1e-3
                checked += 1
    assert checked == 100


def test_a_picture_uses_its_own_vehicle_pose(tmp_path):
    """The fixture's pictures were taken 0.35 m (FRONT) and 1.4 m (SIDE_LEFT)
    from the sweep's pose. Projecting with the mount alone, as if the picture
    were taken at the sweep, misses by pixels."""
    from potato.importers.waymo_importer import camera_from_vehicle
    result, _out = run(tmp_path)
    item = result.images[0]
    stamps = [stamp(f) for f in item.extra["point_cloud"]["frames"]]
    cam = next(c for c in item.extra["calibration"]["cameras"] if c["name"] == "SIDE_LEFT")
    mount = pq.read_table(str(FIXTURE / "camera_calibration" / f"{SEG}.parquet")).to_pydict()
    i = mount["key.camera_name"].index(4)
    naive = camera_from_vehicle(mount["[CameraCalibrationComponent].extrinsic.transform"][i])
    one = {key: v for key, v in cam.items() if key != "frame_extrinsics"}
    one["extrinsics"] = [list(r) for r in naive[:3]]
    model = parse_camera_dict(one)
    ref = REF["projection"][f"{stamps[0]}_4"]
    misses = [np.hypot(*(np.array(project_point(model, p)) - np.array(uv)))
              for p, uv in zip(ref["vehicle"], ref["uv"])]
    assert min(misses) > 5.0


def test_pictures_are_written_and_listed_per_frame(tmp_path):
    result, out = run(tmp_path)
    cam = result.images[0].extra["calibration"]["cameras"][0]
    assert len(cam["image"]) == 2
    for rel in cam["image"]:
        assert (out / "media" / rel).read_bytes()[:2] == b"\xff\xd8"
    assert cam["width"] == 1920 and len(cam["distortion"]) == 5


def test_boxes_match_the_toolkit_corners(tmp_path):
    result, _out = run(tmp_path, cameras="none")
    item = result.images[0]
    stamps = [stamp(f) for f in item.extra["point_cloud"]["frames"]]
    assert len(item.objects) == 4
    signs = [(x, y, z) for x in (1, -1) for y in (1, -1) for z in (1, -1)]
    for obj in item.objects:
        box = normalize_spatial_object(obj)
        ref = np.array(REF["boxes_world_corners"][f"{stamps[obj['frame']]}_{obj['track_id']}"])
        c, r = np.array(box["center"]), np.array(quat_to_matrix(box["rotation"]))
        half = np.array(box["size"]) / 2
        ours = np.array([c + r @ (half * np.array(s)) for s in signs])
        for corner in ref:
            assert np.linalg.norm(ours - corner, axis=1).min() < 1e-4


def test_boxes_face_their_heading(tmp_path):
    """Matching corners as a set passes a box turned by pi, or one with
    length and width swapped and turned by pi/2; the box's own x axis has to
    point along Waymo's heading, moved into the world."""
    result, _out = run(tmp_path, cameras="none")
    item = result.images[0]
    stamps = [int(stamp(f)) for f in item.extra["point_cloud"]["frames"]]
    rows = pq.read_table(str(FIXTURE / "lidar_box" / f"{SEG}.parquet")).to_pylist()
    poses = pq.read_table(str(FIXTURE / "vehicle_pose" / f"{SEG}.parquet")).to_pylist()
    world_from = {p["key.frame_timestamp_micros"]:
                  np.array(p["[VehiclePoseComponent].world_from_vehicle.transform"]).reshape(4, 4)
                  for p in poses}
    for obj in item.objects:
        ts = stamps[obj["frame"]]
        src = next(r for r in rows if r["key.frame_timestamp_micros"] == ts
                   and r["key.laser_object_id"] == obj["track_id"])
        h = src["[LiDARBoxComponent].box.heading"]
        forward = world_from[ts][:3, :3] @ np.array([np.cos(h), np.sin(h), 0.0])
        box = normalize_spatial_object(obj)
        assert np.allclose(np.array(quat_to_matrix(box["rotation"]))[:, 0], forward,
                           atol=1e-6)
        assert box["size"] == [src[f"[LiDARBoxComponent].box.size.{a}"] for a in "xyz"]


def test_labels_tracks_and_notes(tmp_path):
    result, _out = run(tmp_path)
    item = result.images[0]
    assert [lab["name"] for lab in result.labels] == ["pedestrian", "vehicle"]
    assert {o["track_id"] for o in item.objects} == {"trk_a", "trk_b"}
    assert item.objects[0]["attributes"] == {"num_lidar_points_in_box": 57}
    assert "location_sf, Day, sunny" in item.extra["notes"]
    assert result.project["noun"] == "segment"
    # The fixture has two lidars and two cameras; the defaults name five of
    # each, and the ones a segment does not have are not worth a warning.
    assert result.warnings == []


def test_a_named_sensor_the_segment_lacks_is_reported(tmp_path):
    result, _out = run(tmp_path, lidars="TOP,SIDE_RIGHT", cameras="FRONT,FRONT_LEFT")
    text = " ".join(result.warnings)
    assert "SIDE_RIGHT" in text and "FRONT_LEFT" in text


def test_a_missing_pixel_pose_warns_and_falls_back(tmp_path):
    root = dataset(tmp_path)
    path = root / "training" / "lidar_pose" / f"{SEG}.parquet"
    table = pq.read_table(str(path))
    pq.write_table(table.slice(0, 1), str(path))       # the second frame's is gone
    out = tmp_path / "out"
    result = WaymoImporter().parse_directory(str(root), {"output_dir": str(out),
                                                         "lidars": "TOP"})
    assert any("per-pixel pose" in w for w in result.warnings)
    frames = result.images[0].extra["point_cloud"]["frames"]
    first, _ = cloud(out, frames[0])
    assert np.abs(first - GOLDEN[f"{stamp(frames[0])}_1_1"][:, 3:]).max() < 1e-3
    # Without its pixel pose the sweep is not corrected: close, not equal.
    second, _ = cloud(out, frames[1])
    corrected = GOLDEN[f"{stamp(frames[1])}_1_1"][:, 3:]
    gap = np.abs(second - corrected).max()
    assert 1e-3 < gap < 2.0


def test_a_segment_without_boxes_says_so(tmp_path):
    root = dataset(tmp_path)
    shutil.rmtree(root / "training" / "lidar_box")
    result = WaymoImporter().parse_directory(str(root), {"output_dir": str(tmp_path / "o")})
    assert result.images[0].objects == []
    assert any("no lidar_box" in w for w in result.warnings)


def test_stride_and_segment_choice(tmp_path):
    result, _ = run(tmp_path, stride=2)
    assert len(result.images[0].extra["point_cloud"]["frames"]) == 1
    assert {o["frame"] for o in result.images[0].objects} == {0}
    with pytest.raises(ValueError, match="asked for nope"):
        run(tmp_path / "b", segments="nope")


def test_bad_options_are_refused(tmp_path):
    with pytest.raises(ValueError, match="Unknown lidar 'roof'"):
        run(tmp_path / "a", lidars="roof")
    with pytest.raises(ValueError, match="returns is 1 or both"):
        run(tmp_path / "b", returns="3")
    with pytest.raises(ValueError, match="needs --output-dir"):
        WaymoImporter().parse_directory(str(dataset(tmp_path / "c")), {})
    with pytest.raises(ValueError, match="No Waymo Open Dataset v2 folder"):
        WaymoImporter().parse_directory(str(tmp_path), {"output_dir": str(tmp_path)})


def test_the_viewer_reads_a_written_cloud(tmp_path):
    result, out = run(tmp_path, lidars="FRONT")
    frame = result.images[0].extra["point_cloud"]["frames"][0]
    pc = read_point_cloud(out / "media" / frame)
    assert pc.source_format == "arrow"
    assert pc.count == GOLDEN[f"{stamp(frame)}_2_1"].shape[0]


def test_uniform_inclinations_run_bottom_to_top_reversed():
    inc = inclinations(-0.4, 0.2, None, 4)
    assert np.allclose(inc, [0.125, -0.025, -0.175, -0.325])
    assert np.allclose(inclinations(0, 0, [0.1, 0.2, 0.3], 3), [0.3, 0.2, 0.1])
    with pytest.raises(ValueError, match="3 beam inclinations"):
        inclinations(0, 0, [0.1, 0.2, 0.3], 4)


def test_a_pixel_without_a_return_is_dropped():
    ri = np.zeros((1, 4, 4))
    ri[0, :, 0] = [5.0, 0.0, -1.0, 2.0]
    pts, inten = range_image_points(ri, np.eye(4), np.array([0.0]))
    assert pts.shape == (2, 3)
    # Column 0 looks backwards past -x and the azimuth falls column by column.
    assert np.allclose(np.linalg.norm(pts, axis=1), [5.0, 2.0])


def test_the_cli_detects_and_imports_a_split(tmp_path):
    root = dataset(tmp_path)
    from potato.importers.cli import _detect_directory_format
    assert _detect_directory_format(str(root)) == "waymo"
    out = tmp_path / "proj"
    r = subprocess.run([sys.executable, "-m", "potato.importers", "--input", str(root),
                        "--output-dir", str(out), "--waymo-stride", "2",
                        "--waymo-cameras", "front"],
                       capture_output=True, text=True,
                       env=dict(os.environ, PYTHONPATH=os.getcwd()))
    assert r.returncode == 0, r.stderr + r.stdout
    assert "spatial_annotation" in (out / "config.yaml").read_text()
    clouds = list((out / "media" / SEG / "lidar").glob("*.feather"))
    assert len(clouds) == 1
    assert sorted(p.name for p in (out / "media" / SEG).iterdir()) == ["FRONT", "lidar"]
    assert [p.name for p in (out / "media").iterdir()] == [SEG]   # no staging left


# -- robustness ----------------------------------------------------------------

def component(root, name):
    return root / "training" / name / f"{SEG}.parquet"


def rewrite(path, change):
    """Rewrite one component through *change*(list of row dicts) -> rows."""
    table = pq.read_table(str(path))
    rows = change(table.to_pylist())
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), str(path))


def importing(root, tmp_path, **options):
    return WaymoImporter().parse_directory(
        str(root), dict(options, output_dir=str(tmp_path / "out")))


def test_a_segment_missing_a_required_component_is_reported(tmp_path):
    root = dataset(tmp_path)
    for comp in ("lidar", "lidar_calibration", "vehicle_pose"):
        shutil.copy(component(root, comp), component(root, comp).with_name("other.parquet"))
    result = importing(root, tmp_path)
    assert [i.instance_id for i in result.images] == [SEG]
    assert any("Segment other: no lidar_pose/other.parquet" in w for w in result.warnings)
    with pytest.raises(ValueError, match="no lidar_pose/other.parquet"):
        importing(root, tmp_path / "b", segments="other")


def test_boxes_at_no_lidar_frame_are_reported(tmp_path):
    root = dataset(tmp_path)
    rewrite(component(root, "lidar_box"), lambda rows: [
        dict(r, **{"key.frame_timestamp_micros": r["key.frame_timestamp_micros"] + 7})
        for r in rows])
    result = importing(root, tmp_path)
    assert result.images[0].objects == []
    assert any("4 box(es) at times with no lidar frame" in w for w in result.warnings)


def test_boxes_left_out_by_the_stride_are_not_reported(tmp_path):
    result, _out = run(tmp_path, stride=2)
    assert not any("no lidar frame" in w for w in result.warnings)


def test_non_finite_returns_are_left_out(tmp_path):
    root = dataset(tmp_path)
    col = "[LiDARComponent].range_image_return1.values"

    def poison(rows):
        for r in rows:
            if r["key.laser_name"] == 2:
                v = list(r[col])
                v[0], v[4], v[9] = float("inf"), float("nan"), 30.0   # range, range, intensity
                v[8] = 25.0
                r[col] = v
        return rows
    rewrite(component(root, "lidar"), poison)
    result = importing(root, tmp_path, lidars="FRONT")
    xyz, intensity = cloud(tmp_path / "out", result.images[0].extra["point_cloud"]["frames"][0])
    assert np.isfinite(xyz).all() and np.isfinite(intensity).all()
    assert any("non-finite range, intensity or pose" in w for w in result.warnings)


def test_a_frame_with_no_returns_is_left_out(tmp_path):
    root = dataset(tmp_path)
    col = "[LiDARComponent].range_image_return1.values"
    first = int(GOLDEN.files[0].split("_")[0])

    def blank(rows):
        for r in rows:
            if r["key.frame_timestamp_micros"] == first:
                r[col] = [float("nan")] * len(r[col])
        return rows
    rewrite(component(root, "lidar"), blank)
    result = importing(root, tmp_path, lidars="FRONT")
    frames = result.images[0].extra["point_cloud"]["frames"]
    assert [stamp(f) for f in frames] == [str(first + 100_000)]
    assert any("1 frame(s) with no returns" in w for w in result.warnings)
    assert not (tmp_path / "out" / "media" / SEG / "lidar" / f"{first}.feather").exists()


@pytest.mark.parametrize("options,message", [
    ({"stride": 0}, "at least 1, not 0"),
    ({"lidars": ""}, "--waymo-lidars '' names no lidar"),
    ({"lidars": ","}, "--waymo-lidars ',' names no lidar"),
    ({"cameras": ","}, "--waymo-cameras ',' names no camera"),
    ({"segments": " , "}, "--waymo-segments ' , ' names no segment"),
])
def test_an_option_that_names_nothing_is_refused(tmp_path, options, message):
    with pytest.raises(ValueError, match=message):
        run(tmp_path, **options)


@pytest.mark.parametrize("gone", ["vehicle_pose", "lidar", "lidar_pose", "lidar_calibration"])
def test_a_missing_component_folder_is_named(tmp_path, gone):
    root = dataset(tmp_path)
    shutil.rmtree(root / "training" / gone)
    from potato.importers.cli import _detect_directory_format
    assert _detect_directory_format(str(root)) == "waymo"
    with pytest.raises(ValueError, match=f"no {gone}/ folder"):
        importing(root, tmp_path)


def test_an_unrelated_folder_is_not_taken_for_waymo(tmp_path):
    (tmp_path / "d" / "lidar").mkdir(parents=True)
    (tmp_path / "d" / "stats").mkdir()
    from potato.importers.waymo_importer import find_datasets
    assert find_datasets(tmp_path / "d") == []


def test_an_unreadable_component_is_named(tmp_path):
    root = dataset(tmp_path)
    component(root, "lidar").write_bytes(b"")
    with pytest.raises(ValueError, match=f"lidar/{SEG}.parquet is not a readable Parquet"):
        importing(root, tmp_path)


def test_a_missing_column_is_named(tmp_path):
    root = dataset(tmp_path)
    path = component(root, "lidar")
    table = pq.read_table(str(path))
    pq.write_table(table.drop(["[LiDARComponent].range_image_return1.shape"]), str(path))
    with pytest.raises(ValueError, match="has no \\[LiDARComponent\\].range_image_return1.shape"):
        importing(root, tmp_path)


def test_both_returns_without_a_second_says_so(tmp_path):
    root = dataset(tmp_path)
    path = component(root, "lidar")
    table = pq.read_table(str(path))
    pq.write_table(table.drop(["[LiDARComponent].range_image_return2.values",
                               "[LiDARComponent].range_image_return2.shape"]), str(path))
    result = importing(root, tmp_path, returns="both")
    assert any("no second return" in w for w in result.warnings)


def test_a_failure_after_the_clouds_leaves_no_files(tmp_path):
    root = dataset(tmp_path)
    path = component(root, "lidar_box")
    pq.write_table(pq.read_table(str(path)).drop(["key.laser_object_id"]), str(path))
    with pytest.raises(ValueError, match="laser_object_id"):
        importing(root, tmp_path)
    media = tmp_path / "out" / "media"
    assert not media.exists() or not any(p.is_file() for p in media.rglob("*"))


MAKE_SEGMENT = """
import shutil, sys
import numpy as np, pyarrow as pa, pyarrow.parquet as pq
from pathlib import Path
src, root, n, layout = Path(sys.argv[1]), Path(sys.argv[2]) / "training", int(sys.argv[3]), sys.argv[4]
SEG = "1234567890_100_000_120_000"
for comp in ("lidar_calibration", "vehicle_pose", "lidar", "lidar_pose"):
    (root / comp).mkdir(parents=True)
schema = {c: pq.read_schema(str(src / c / f"{SEG}.parquet"))
          for c in ("lidar_calibration", "vehicle_pose", "lidar", "lidar_pose")}
cal = [r for r in pq.read_table(str(src / "lidar_calibration" / f"{SEG}.parquet")).to_pylist()
       if r["key.laser_name"] == 1]
cal[0]["[LiDARCalibrationComponent].beam_inclination.values"] = None
pq.write_table(pa.Table.from_pylist(cal, schema=schema["lidar_calibration"]),
               str(root / "lidar_calibration" / f"{SEG}.parquet"))
vp = pq.read_table(str(src / "vehicle_pose" / f"{SEG}.parquet")).to_pylist()[0]
stamps = [vp["key.frame_timestamp_micros"] + 100_000 * k for k in range(n)]
pq.write_table(pa.Table.from_pylist([dict(vp, **{"key.frame_timestamp_micros": t})
                                     for t in stamps], schema=schema["vehicle_pose"]),
               str(root / "vehicle_pose" / f"{SEG}.parquet"))
h, w = 64, 400
rng = np.random.default_rng(1)
def lidar(t):
    ri = np.zeros((h, w, 4), np.float32)
    ri[..., 0] = rng.uniform(1, 70, (h, w))
    ri[..., 1] = rng.uniform(0, 1, (h, w))
    return {"key.segment_context_name": SEG, "key.frame_timestamp_micros": t,
            "key.laser_name": 1, "[LiDARComponent].range_image_return1.values": ri.ravel(),
            "[LiDARComponent].range_image_return1.shape": [h, w, 4],
            "[LiDARComponent].range_image_return2.values": None,
            "[LiDARComponent].range_image_return2.shape": None}
def pose(t):
    pp = rng.uniform(-1e-3, 1e-3, (h, w, 6)).astype(np.float32)
    return {"key.segment_context_name": SEG, "key.frame_timestamp_micros": t,
            "key.laser_name": 1, "[LiDARPoseComponent].range_image_return1.values": pp.ravel(),
            "[LiDARPoseComponent].range_image_return1.shape": [h, w, 6]}
for comp, make in (("lidar", lidar), ("lidar_pose", pose)):
    path = str(root / comp / f"{SEG}.parquet")
    if layout == "one":
        pq.write_table(pa.Table.from_pylist([make(t) for t in stamps], schema=schema[comp]),
                       path, row_group_size=10**9)
    else:
        with pq.ParquetWriter(path, schema[comp]) as out:
            for t in stamps:
                out.write_table(pa.Table.from_pylist([make(t)], schema=schema[comp]))
"""

MEASURE = """
import resource, sys
from potato.importers.waymo_importer import WaymoImporter
root = sys.argv[1]
result = WaymoImporter().parse_directory(root, {"output_dir": root + "/out", "cameras": "none"})
assert len(result.images[0].extra["point_cloud"]["frames"]) == int(sys.argv[2])
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(peak if sys.platform == "darwin" else peak * 1024)
"""


@pytest.mark.parametrize("layout", ["per_frame", "one"])
def test_memory_does_not_grow_with_the_segment(tmp_path, layout):
    """A real segment's lidar and pose files are about a gigabyte each.
    pyarrow's defaults hold them: pre-buffering reads a file of small row
    groups ahead, and an unbuffered read decodes a single row group whole.
    Peak memory for 88 frames has to stay near that for 8. Holding the files
    adds about 1.3 MB a frame here (100-130 MB apart, measured with pyarrow's
    defaults put back); without them the two peaks differ by up to about
    40 MB of run-to-run noise on macOS, which a 40-frame gap and a 12 MB
    limit could not tell apart. If this flakes again, take the lower of two
    runs per size rather than raising the limit: a file held again on its
    own would add about half the full amount."""
    env = dict(os.environ, PYTHONPATH=os.getcwd())
    peaks = []
    for n in (8, 88):
        root = tmp_path / f"{layout}_{n}"
        made = subprocess.run([sys.executable, "-c", MAKE_SEGMENT, str(FIXTURE), str(root), str(n),
                               layout], capture_output=True, text=True, env=env)
        assert made.returncode == 0, made.stderr
        r = subprocess.run([sys.executable, "-c", MEASURE, str(root), str(n)],
                           capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        peaks.append(int(r.stdout.split()[-1]))
    assert peaks[1] - peaks[0] < 60 * 2**20, [p / 2**20 for p in peaks]


def test_both_returns_with_an_empty_second_says_so(tmp_path):
    root = dataset(tmp_path)
    col = "[LiDARComponent].range_image_return2.values"
    rewrite(component(root, "lidar"), lambda rows: [dict(r, **{col: None}) for r in rows])
    result = importing(root, tmp_path, returns="both")
    assert any("no second-return values" in w for w in result.warnings)
    first = importing(root, tmp_path / "b")
    assert not any("second" in w for w in first.warnings)
