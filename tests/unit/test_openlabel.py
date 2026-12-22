"""OpenLABEL: Potato's export read back by its import, and other writers' shapes."""

import json
import math

import pytest

from potato.export.openlabel_exporter import openlabel_document
from potato.importers.openlabel_importer import (OpenLABELImporter, cuboid_coordinates,
                                                 euler_to_quat)


def yaw_pose(th, tx=0.0):
    return [[math.cos(th), -math.sin(th), 0, tx], [math.sin(th), math.cos(th), 0, 0],
            [0, 0, 1, 0], [0, 0, 0, 1]]


def car(frame, x, track="t1", occluded="none"):
    return {"type": "cuboid_3d", "label": "car", "frame": frame, "track_id": track,
            "attributes": {"occluded": occluded, "colour": "red"},
            "coordinates": {"center": [x, 3.0, 0.0], "size": [4.0, 1.8, 1.5],
                            "rotation": [0, 0, math.sin(0.1), math.cos(0.1)]}}


def test_a_world_frame_sequence_round_trips(tmp_path):
    frames = ["f/0.bin", "f/1.bin", "f/2.bin"]
    poses = [yaw_pose(0), yaw_pose(0.1, 5), yaw_pose(0.2, 10)]
    stored = [car(0, 20.0), car(2, 22.0, occluded="partly")]
    doc = openlabel_document(stored, frames, poses, item_id="drive",
                             per_keyframe=("occluded",))
    ol = doc["openlabel"]
    assert ol["objects"]["0"]["type"] == "car"
    assert ol["objects"]["0"]["frame_intervals"] == [{"frame_start": 0, "frame_end": 2}]
    # The track's attribute on the object, the per-keyframe one per frame.
    assert ol["objects"]["0"]["object_data"]["text"] == [{"name": "colour", "val": "red"}]
    f1 = ol["frames"]["1"]
    cub = f1["objects"]["0"]["object_data"]["cuboid"][0]
    assert cub["coordinate_system"] == "world" and len(cub["val"]) == 10
    assert cub["val"][0] == pytest.approx(21.0)                 # interpolated
    assert f1["frame_properties"]["streams"]["lidar"]["uri"] == "f/1.bin"

    path = tmp_path / "drive.json"
    path.write_text(json.dumps(doc))
    result = OpenLABELImporter().parse_directory(str(tmp_path))
    [item] = result.images
    cloud = item.extra["point_cloud"]
    assert cloud["frames"] == frames
    assert [v for row in cloud["poses"][1] for v in row] == pytest.approx(
        [v for row in yaw_pose(0.1, 5) for v in row])
    back = {o["frame"]: o for o in item.objects}
    assert set(back) == {0, 1, 2}
    assert back[2]["coordinates"]["center"] == pytest.approx([22.0, 3.0, 0.0])
    assert back[2]["coordinates"]["size"] == pytest.approx([4.0, 1.8, 1.5])
    assert back[2]["attributes"] == {"colour": "red", "occluded": "partly"}
    assert {o["track_id"] for o in item.objects} == {"t1"}


def test_a_single_cloud_has_no_frames_or_poses(tmp_path):
    obj = dict(car(0, 5.0))
    obj.pop("frame")
    doc = openlabel_document([obj], None, None, item_id="item-7", cloud="scans/scan.pcd")
    assert doc["openlabel"]["metadata"]["tagged_file"] == "item-7"
    (tmp_path / "scan.json").write_text(json.dumps(doc))
    [item] = OpenLABELImporter().parse_directory(str(tmp_path)).images
    assert item.extra["point_cloud"] == "scans/scan.pcd"
    assert item.instance_id == "item-7"
    assert "frame" not in item.objects[0]


def test_euler_cuboids_are_read():
    q = euler_to_quat(0.0, 0.0, math.pi / 2)
    assert q == pytest.approx((0, 0, math.sin(math.pi / 4), math.cos(math.pi / 4)))
    c = cuboid_coordinates([1, 2, 3, 0, 0, math.pi / 2, 4, 2, 1.5])
    assert c["size"] == [4, 2, 1.5] and c["rotation"] == pytest.approx(list(q))
    assert cuboid_coordinates([1, 2, 3]) is None
    assert cuboid_coordinates([0, 0, 0, 0, 0, 0, 0, 2, 1]) is None     # zero size


def test_the_cli_recognises_an_openlabel_folder(tmp_path):
    from potato.importers.cli import _detect_directory_format
    (tmp_path / "a.json").write_text(json.dumps(openlabel_document([], ["x.bin"], None,
                                                                     item_id="a")))
    assert _detect_directory_format(str(tmp_path)) == "openlabel"


def test_the_exporter_writes_one_file_per_item_and_annotator(tmp_path):
    from potato.export.base import ExportContext
    from potato.export.openlabel_exporter import OpenLABELExporter
    scheme = {"name": "objects", "annotation_type": "spatial_annotation",
              "attributes": [{"name": "occluded", "per_keyframe": True}]}
    item = {"id": "drive", "point_cloud": {"frames": ["f/0.bin", "f/1.bin"],
                                           "poses": [yaw_pose(0), yaw_pose(0, 3)]}}
    ctx = ExportContext(config={}, schemas=[scheme], items={"drive": item}, output_dir="",
                        annotations=[{"instance_id": "drive", "user_id": u,
                                      "labels": {"objects": json.dumps([car(0, 20.0)])}}
                                     for u in ("ann", "ben")])
    result = OpenLABELExporter().export(ctx, str(tmp_path))
    assert sorted(p.split("/")[-1] for p in result.files_written) == \
        ["drive__ann.json", "drive__ben.json"]
    doc = json.loads((tmp_path / "openlabel" / "drive__ann.json").read_text())
    assert doc["openlabel"]["metadata"]["annotator"] == "ann"
    assert "lidar_to_world" in doc["openlabel"]["frames"]["0"]["frame_properties"]["transforms"]



# --------------------------------------------------------------------------
# Review round 1
# --------------------------------------------------------------------------

def _doc(frames_props, cuboid_cs="world", streams=None, metadata=None):
    frames = {}
    for k, props in enumerate(frames_props):
        frames[str(k)] = {"frame_properties": props, "objects": {"0": {"object_data": {
            "cuboid": [{"name": "c", "coordinate_system": cuboid_cs,
                        "val": [1, 2, 3, 0, 0, 0, 1, 4, 2, 1.5]}]}}}}
    ol = {"metadata": metadata or {"schema_version": "1.0.0"},
          "streams": streams or {"lidar": {"type": "lidar"}, "cam": {"type": "camera"}},
          "coordinate_systems": {"world": {"type": "scene_cs"},
                                 "lidar": {"type": "sensor_cs", "parent": "world"},
                                 "cam": {"type": "sensor_cs", "parent": "lidar"}},
          "objects": {"0": {"name": "t", "type": "car"}}, "frames": frames}
    return {"openlabel": ol}


def _tf(src, dst, tx):
    return {"src": src, "dst": dst, "transform_src_to_dst": {
        "matrix4x4": [1, 0, 0, tx, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]}}


def _import(tmp_path, doc, name="d.json"):
    (tmp_path / name).write_text(json.dumps(doc))
    return OpenLABELImporter().parse_directory(str(tmp_path))


def test_only_the_lidar_to_box_transform_is_the_pose(tmp_path):
    props = [{"streams": {"cam": {"uri": f"c{k}.jpg"}, "lidar": {"uri": f"l{k}.bin"}},
              "transforms": {"cam_to_lidar": _tf("cam", "lidar", 99),
                             "world_to_lidar": _tf("world", "lidar", -5 * k),
                             "lidar_to_world": _tf("lidar", "world", 5 * k)}}
             for k in range(2)]
    result = _import(tmp_path, _doc(props))
    cloud = result.images[0].extra["point_cloud"]
    # The lidar's file, not the camera picture listed first.
    assert cloud["frames"] == ["l0.bin", "l1.bin"]
    assert cloud["poses"][1][0][3] == 5.0


def test_no_matching_transform_means_no_poses_and_says_so(tmp_path):
    props = [{"streams": {"lidar": {"uri": f"l{k}.bin"}},
              "transforms": {"cam_to_lidar": _tf("cam", "lidar", 99)}} for k in range(2)]
    result = _import(tmp_path, _doc(props))
    assert result.images[0].extra["point_cloud"] == ["l0.bin", "l1.bin"]
    assert any("without poses" in w for w in result.warnings)


def test_a_file_without_tagged_file_is_named_after_the_file(tmp_path):
    props = [{"streams": {"lidar": {"uri": "a.bin"}}}]
    result = _import(tmp_path, _doc(props, metadata={"schema_version": "1.0.0"}), "scan9.json")
    assert result.images[0].instance_id == "scan9"


@pytest.mark.parametrize("uri", ["/etc/passwd", "../outside.bin", "a/../../b.bin"])
def test_a_path_out_of_the_dataset_is_refused(tmp_path, uri):
    with pytest.raises(ValueError, match="No OpenLABEL"):
        _import(tmp_path, _doc([{"streams": {"lidar": {"uri": uri}}}]))


@pytest.mark.parametrize("val", [["a"] * 10, [float("nan")] + [0] * 6 + [1, 1, 1],
                                 [0, 0, 0, 0, 0, 0, 0, 1, 1, 1], [1] * 8])
def test_a_bad_cuboid_is_left_out_with_a_warning(tmp_path, val):
    doc = _doc([{"streams": {"lidar": {"uri": "a.bin"}}}])
    doc["openlabel"]["frames"]["0"]["objects"]["0"]["object_data"]["cuboid"][0]["val"] = val
    result = _import(tmp_path, doc)
    assert result.images[0].objects == []
    assert any("left out 1 cuboid" in w for w in result.warnings)


def test_a_quaternion_is_normalised():
    c = cuboid_coordinates([0, 0, 0, 0, 0, 0, 2, 1, 1, 1])
    assert c["rotation"] == [0, 0, 0, 1]


def test_attributes_that_change_within_a_track_round_trip(tmp_path):
    frames = ["f/0.bin", "f/1.bin", "f/2.bin"]
    stored = [car(0, 20.0), car(2, 22.0)]
    stored[0]["attributes"]["k"] = 1
    stored[1]["attributes"]["k"] = 2
    stored[1]["attributes"]["late"] = False
    stored[0]["attributes"]["bad"] = float("nan")
    doc = openlabel_document(stored, frames, None, item_id="d")
    json.dumps(doc, allow_nan=False)                  # valid JSON: no NaN
    (tmp_path / "d.json").write_text(json.dumps(doc))
    [item] = OpenLABELImporter().parse_directory(str(tmp_path)).images
    back = {o["frame"]: o["attributes"] for o in item.objects}
    assert back[0]["k"] == 1 and back[2]["k"] == 2
    assert back[2]["late"] is False and "late" not in back[0]
    assert "bad" not in back[0]


# --------------------------------------------------------------------------
# Review round 2
# --------------------------------------------------------------------------

def test_one_item_from_three_annotators_is_three_named_items(tmp_path):
    obj = dict(car(0, 5.0))
    obj.pop("frame")
    for who in ("ann", "ben", "cy"):
        doc = openlabel_document([obj], None, None, item_id="a/b", annotator=who,
                                 cloud="x/1.pcd")
        (tmp_path / f"b__{who}.json").write_text(json.dumps(doc))
    result = OpenLABELImporter().parse_directory(str(tmp_path))
    assert sorted(i.instance_id for i in result.images) == ["a/b__ann", "a/b__ben", "a/b__cy"]
    assert any("more than one file" in w for w in result.warnings)


@pytest.mark.parametrize("first", ["world", "lidar"])
def test_mixed_coordinate_systems_do_not_depend_on_order(tmp_path, first):
    """A box in world and one in lidar each frame, with lidar->world poses."""
    frames = {}
    for k in range(2):
        world_box = {"name": "c", "coordinate_system": "world",
                     "val": [20, 3, 0, 0, 0, 0, 1, 4, 2, 1.5]}
        lidar_box = {"name": "c", "coordinate_system": "lidar",
                     "val": [10, 0, 0, 0, 0, 0, 1, 1, 1, 1]}
        objs = {"0": {"object_data": {"cuboid": [world_box]}},
                "1": {"object_data": {"cuboid": [lidar_box]}}}
        if first == "lidar":
            objs = {"1": objs["1"], "0": objs["0"]}
        frames[str(k)] = {"objects": objs, "frame_properties": {
            "streams": {"lidar": {"uri": f"l{k}.bin"}},
            "transforms": {"lidar_to_world": _tf("lidar", "world", 5 * k)}}}
    doc = {"openlabel": {"metadata": {}, "streams": {"lidar": {"type": "lidar"}},
                         "coordinate_systems": {"world": {}, "lidar": {}},
                         "objects": {"0": {"name": "car", "type": "car"},
                                     "1": {"name": "post", "type": "post"}},
                         "frames": frames}}
    [item] = _import(tmp_path, doc).images
    posts = sorted((o["frame"], o["coordinates"]["center"][0]) for o in item.objects
                   if o["label"] == "post")
    # The lidar box carried into world by its frame's pose: 10, then 15.
    assert posts == [(0, 10.0), (1, 15.0)]
    assert item.extra["point_cloud"]["poses"]


def test_boxes_in_the_lidar_frame_need_no_transform(tmp_path):
    props = [{"streams": {"lidar": {"uri": f"l{k}.bin"}},
              "transforms": {"cam_to_lidar": _tf("cam", "lidar", 99)}} for k in range(2)]
    result = _import(tmp_path, _doc(props, cuboid_cs="lidar"))
    assert result.images[0].extra["point_cloud"] == ["l0.bin", "l1.bin"]
    assert not any("without poses" in w for w in result.warnings)


def test_a_file_url_is_not_a_dataset_path(tmp_path):
    with pytest.raises(ValueError, match="leaves the dataset folder"):
        _import(tmp_path, _doc([{"streams": {"lidar": {"uri": "file:///etc/hosts"}}}]))
