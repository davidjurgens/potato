"""DOTA, VisDrone and UAVDT import: shapes, attributes, sequences and sizes,
and DOTA's round trip through the dota export."""

import json
import math

import pytest

PIL = pytest.importorskip("PIL")
from PIL import Image  # noqa: E402

from potato.importers.drone_importers import (DOTAImporter, UAVDTImporter,  # noqa: E402
                                              VisDroneImporter, quad_to_obb)


def picture(path, w=200, h=100):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (w, h)).save(path)


def turned(cx, cy, w, h, deg):
    r = math.radians(deg)
    return [(cx + dx * math.cos(r) - dy * math.sin(r), cy + dx * math.sin(r) + dy * math.cos(r))
            for dx, dy in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))]


class TestDOTA:
    def test_a_rectangle_is_a_rotated_box_and_a_kite_a_polygon(self, tmp_path):
        picture(tmp_path / "images" / "P0001.png")
        rect = turned(100, 50, 40, 10, 30)
        kite = [(10, 10), (30, 12), (25, 40), (5, 30)]
        lines = ["imagesource:GoogleEarth", "gsd:0.146",
                 " ".join(f"{x:.2f} {y:.2f}" for x, y in rect) + " small-vehicle 1",
                 " ".join(f"{x} {y}" for x, y in kite) + " harbor 0"]
        (tmp_path / "labelTxt").mkdir()
        (tmp_path / "labelTxt" / "P0001.txt").write_text("\n".join(lines) + "\n")
        result = DOTAImporter().parse_directory(str(tmp_path), {})
        (item,) = result.images
        car, harbour = item.objects
        assert car["type"] == "rotated_bbox" and car["label"] == "small-vehicle"
        c = car["coordinates"]
        assert (c["cx"] * 200, c["cy"] * 100) == pytest.approx((100, 50), abs=0.01)
        assert c["angle"] == pytest.approx(30, abs=0.01)
        assert car["attributes"] == {"difficult": True}
        assert harbour["type"] == "polygon" and "attributes" not in harbour
        assert any("not rectangles" in w for w in result.warnings)
        # The imagesource:/gsd: headers are not unreadable lines.
        assert not any("could not be read" in w for w in result.warnings)
        assert item.extra["image_url"] == "images/P0001.png"

    def test_polygon_mode_keeps_every_shape_a_polygon(self, tmp_path):
        picture(tmp_path / "images" / "P1.png")
        (tmp_path / "labelTxt").mkdir()
        (tmp_path / "labelTxt" / "P1.txt").write_text(
            " ".join(f"{x} {y}" for x, y in turned(50, 50, 20, 10, 0)) + " plane 0\n")
        (obj,) = DOTAImporter().parse_directory(str(tmp_path), {"shapes": "polygon"}).images[0].objects
        assert obj["type"] == "polygon"

    def test_a_missing_picture_is_reported_not_sized_by_guess(self, tmp_path):
        picture(tmp_path / "images" / "A.png")
        (tmp_path / "labelTxt").mkdir()
        for name in ("A", "B"):
            (tmp_path / "labelTxt" / f"{name}.txt").write_text("0 0 10 0 10 10 0 10 ship 0\n")
        result = DOTAImporter().parse_directory(str(tmp_path), {})
        assert [i.instance_id for i in result.images] == ["A"]
        assert any("1 label file(s) were left out" in w for w in result.warnings)

    def test_quad_to_obb_rejects_skewed_shapes(self):
        assert quad_to_obb([(0, 0), (10, 0), (12, 5), (2, 5)]) is None      # parallelogram
        assert quad_to_obb([(0, 0), (10, 0), (10, 5), (0, 6)]) is None      # uneven sides
        # Right angles at both checked corners, but the far side is shorter.
        assert quad_to_obb([(0, 0), (10, 0), (10, 5), (2, 5)]) is None
        assert quad_to_obb([(0, 0), (10, 0), (10, 5), (0, 5)])["angle"] == 0

    def test_round_trip_through_the_dota_export(self, tmp_path):
        from potato.export.base import ExportContext
        from potato.export.registry import export_registry
        picture(tmp_path / "src" / "images" / "S.png")
        rect = turned(120, 40, 50, 16, 115)
        (tmp_path / "src" / "labelTxt").mkdir()
        (tmp_path / "src" / "labelTxt" / "S.txt").write_text(
            " ".join(f"{x:.3f} {y:.3f}" for x, y in rect) + " large-vehicle 0\n")
        (item,) = DOTAImporter().parse_directory(str(tmp_path / "src"), {}).images
        ctx = ExportContext(
            config={}, output_dir=str(tmp_path), schemas=[{
                "annotation_type": "image_annotation", "name": "objs",
                "labels": ["large-vehicle"], "tools": ["rotated_bbox"]}],
            items={"S": {"id": "S", "image_url": "images/S.png", "width": 200, "height": 100}},
            annotations=[{"instance_id": "S", "user_id": "a",
                          "image_annotations": {"objs": item.objects}}])
        export_registry.export("dota", ctx, str(tmp_path / "out"))
        line = (tmp_path / "out" / "labelTxt" / "S.txt").read_text().splitlines()[2].split()
        got = [(float(line[i]), float(line[i + 1])) for i in range(0, 8, 2)]
        flat = lambda pts: [v for p in sorted(pts) for v in p]
        assert flat(got) == pytest.approx(flat(rect), abs=0.1)
        assert line[8] == "large-vehicle"


class TestVisDrone:
    def test_det_boxes_with_their_attributes(self, tmp_path):
        picture(tmp_path / "images" / "0000001_00000_d_0000001.jpg", 400, 300)
        (tmp_path / "annotations").mkdir()
        (tmp_path / "annotations" / "0000001_00000_d_0000001.txt").write_text(
            "10,20,40,30,1,4,0,1\n100,100,20,20,0,0,0,0\n50,50,10,10,0,4,0,0\n")
        result = VisDroneImporter().parse_directory(str(tmp_path), {})
        (item,) = result.images
        car, region, left_out = item.objects
        assert item.instance_id == "0000001_00000_d_0000001" and "frame" not in item.extra
        assert car["label"] == "car" and car["coordinates"]["x"] == pytest.approx(10 / 400)
        assert car["attributes"] == {"truncation": 0, "occlusion": "partial"}
        assert region["label"] == "ignored_region" and region["attributes"]["ignore"] is True
        # A car with a ground-truth score of 0 is left out of evaluation too.
        assert left_out["label"] == "car" and left_out["attributes"]["ignore"] is True
        assert any("leaves out of evaluation" in w for w in result.warnings)

    def test_vid_frames_keep_their_tracks(self, tmp_path):
        for f in (1, 2):
            picture(tmp_path / "sequences" / "uav0000013" / f"{f:07d}.jpg", 400, 300)
        (tmp_path / "annotations").mkdir()
        (tmp_path / "annotations" / "uav0000013.txt").write_text(
            "1,7,10,20,40,30,1,4,0,0\n2,7,14,20,40,30,1,4,0,0\n")
        result = VisDroneImporter().parse_directory(str(tmp_path), {})
        assert [i.instance_id for i in result.images] == ["uav0000013_000001",
                                                          "uav0000013_000002"]
        assert all(i.objects[0]["attributes"]["track_id"] == 7 for i in result.images)
        assert result.images[1].extra == {"image_url": "sequences/uav0000013/0000002.jpg",
                                          "sequence": "uav0000013", "frame": 2}


class TestUAVDT:
    def test_gt_whole_frames_and_attributes(self, tmp_path):
        for f in (1, 2):
            picture(tmp_path / "UAV-benchmark-M" / "M0101" / f"img{f:06d}.jpg", 1024, 540)
        (tmp_path / "GT").mkdir()
        (tmp_path / "GT" / "M0101_gt_whole.txt").write_text(
            "1,3,100,200,50,30,1,2,1\n2,3,104,200,50,30,2,1,2\n")
        result = UAVDTImporter().parse_directory(str(tmp_path), {})
        first, second = result.images
        assert first.objects[0]["label"] == "car" and second.objects[0]["label"] == "truck"
        assert first.objects[0]["attributes"] == {"track_id": 3, "out_of_view": "none",
                                                  "out_of_view_code": 1,
                                                  "occlusion": "large", "occlusion_code": 2}
        assert first.extra["image_url"] == "UAV-benchmark-M/M0101/img000001.jpg"


def test_the_cli_detects_each_layout(tmp_path):
    from potato.importers.cli import _detect_directory_format
    (tmp_path / "d" / "labelTxt").mkdir(parents=True)
    assert _detect_directory_format(str(tmp_path / "d")) != "dota"      # empty: not DOTA
    (tmp_path / "d" / "labelTxt" / "P1.txt").write_text("")
    assert _detect_directory_format(str(tmp_path / "d")) == "dota"
    v = tmp_path / "v"
    (v / "annotations").mkdir(parents=True)
    (v / "images").mkdir()
    (v / "annotations" / "a.txt").write_text("1,2,3,4,1,4,0,0\n")
    assert _detect_directory_format(str(v)) == "visdrone"
    u = tmp_path / "u"
    (u / "GT").mkdir(parents=True)
    (u / "GT" / "M0101_gt_whole.txt").write_text("1,1,1,1,1,1,1,1,1\n")
    assert _detect_directory_format(str(u)) == "uavdt"



# ---- review round 1 -------------------------------------------------------

def test_a_counter_clockwise_quad_is_not_mirrored():
    from potato.export.cv_utils import rotated_box_corners
    cw = turned(100, 50, 40, 10, 30)
    ccw = [cw[0], cw[3], cw[2], cw[1]]
    a, b = quad_to_obb(cw), quad_to_obb(ccw)
    assert (b["width"], b["height"], b["angle"]) == pytest.approx(
        (a["width"], a["height"], a["angle"]))
    back = rotated_box_corners(b["cx"], b["cy"], b["width"], b["height"], b["angle"])
    assert [v for p in back for v in p] == pytest.approx([v for p in cw for v in p], abs=1e-6)


def test_a_huge_aerial_tile_is_measured_not_refused(tmp_path, monkeypatch):
    from potato.importers._common import probe_image_size
    picture(tmp_path / "big.png", 300, 200)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)     # 300 x 200 counts as a bomb
    assert probe_image_size(tmp_path / "big.png") == (300, 200)
    assert Image.MAX_IMAGE_PIXELS == 1000                    # the limit is put back


def test_a_byte_order_mark_does_not_eat_the_first_object(tmp_path):
    picture(tmp_path / "images" / "P2.png")
    (tmp_path / "labelTxt").mkdir()
    (tmp_path / "labelTxt" / "P2.txt").write_bytes(
        "\ufeff0 0 10 0 10 10 0 10 ship 0\n".encode("utf-8"))
    (obj,) = DOTAImporter().parse_directory(str(tmp_path), {}).images[0].objects
    assert obj["label"] == "ship"


def test_visdrone_layout_reads_past_an_empty_first_file(tmp_path):
    (tmp_path / "annotations").mkdir()
    (tmp_path / "images").mkdir()
    (tmp_path / "annotations" / "a.txt").write_text("")
    (tmp_path / "annotations" / "b.txt").write_text("1,2,3,4,1,4,0,0\n")
    assert VisDroneImporter.layout(tmp_path) == "det"
    words = tmp_path / "w"
    (words / "annotations").mkdir(parents=True)
    (words / "images").mkdir()
    (words / "annotations" / "x.txt").write_text("a,b,c,d,e,f,g,h\n")
    assert VisDroneImporter.layout(words) is None


def test_an_ignored_region_in_a_video_has_no_track(tmp_path):
    picture(tmp_path / "sequences" / "uav1" / "0000001.jpg", 400, 300)
    (tmp_path / "annotations").mkdir()
    (tmp_path / "annotations" / "uav1.txt").write_text(
        "1,0,10,20,40,30,0,0,0,0\n1,5,100,20,40,30,1,4,0,0\n")
    result = VisDroneImporter().parse_directory(str(tmp_path), {})
    region, car = result.images[0].objects
    assert "track_id" not in region["attributes"] and region.get("instance") is None
    assert car["attributes"]["track_id"] == 5
    assert any("1 track(s)" in w for w in result.warnings)


def test_a_dota_name_with_a_space_keeps_its_difficult_flag(tmp_path):
    picture(tmp_path / "images" / "P3.png")
    (tmp_path / "labelTxt").mkdir()
    (tmp_path / "labelTxt" / "P3.txt").write_text("0 0 10 0 10 10 0 10 large vehicle 1\n")
    (obj,) = DOTAImporter().parse_directory(str(tmp_path), {}).images[0].objects
    assert obj["label"] == "large vehicle" and obj["attributes"] == {"difficult": True}
