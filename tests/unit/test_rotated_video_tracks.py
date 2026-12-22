"""Rotated boxes on video tracks: agreement, MOT (enclosing box), DOTA and
YOLO-OBB per frame, and the scheme's tool and keys; plus DOTA from images."""

import json
import math

import pytest

from potato.export.base import ExportContext
from potato.export.registry import export_registry


def kf(frame, x, angle=None, w=0.2, h=0.1):
    norm = {"x": x, "y": 0.45, "width": w, "height": h}
    if angle is not None:
        norm.update(angle=angle, aspect=2.0)
    out = {"frame": frame, "time": frame / 25, "bboxNorm": norm,
           "bbox": {"x": 1, "y": 1, "width": 9, "height": 9}}
    if angle is not None:
        out["type"] = "rotated_bbox"
    return out


def video_context(tmp_path, tracks, users=("a",)):
    scheme = {"annotation_type": "video_annotation", "name": "objects", "mode": "tracking",
              "video_fps": 25, "labels": ["plane"],
              "tracking_options": {"tools": ["rotated_bbox"]}}
    item = {"id": "clip", "video_url": "https://example.org/clip.mp4"}
    blob = json.dumps({"segments": [], "tracks": {t["id"]: t for t in tracks}})
    return ExportContext(config={}, items={"clip": item}, schemas=[scheme],
                         output_dir=str(tmp_path),
                         annotations=[{"instance_id": "clip", "user_id": u,
                                       "labels": {"objects": {"_data": blob}}} for u in users])


def track(tid, *keyframes, label="plane", **attributes):
    return {"id": tid, "label": label, "interpolation": "linear", "attributes": attributes,
            "keyframes": {str(k["frame"]): k for k in keyframes}}


class TestAgreement:
    def test_turned_boxes_compare_as_polygons(self):
        from potato.server_utils.iaa.attribute_agreement import _iou
        a = {"x": 0.4, "y": 0.4, "width": 0.2, "height": 0.1, "angle": 0, "aspect": 1.0}
        # Turned a quarter: the 0.2 x 0.1 box crosses itself, 0.01 shared of 0.03.
        assert _iou(a, dict(a, angle=90)) == pytest.approx(1 / 3, abs=1e-3)
        assert _iou(a, dict(a, angle=180)) == pytest.approx(1.0, abs=1e-3)

    def test_the_aspect_makes_the_turn_a_true_rotation(self):
        from potato.server_utils.iaa.attribute_agreement import _iou
        # On a 2:1 picture, normalized 0.1 x 0.2 is a 20 x 20 square in
        # pixels (per 100 px height), so turning it 90 degrees changes nothing.
        sq = {"x": 0.45, "y": 0.4, "width": 0.1, "height": 0.2, "angle": 0, "aspect": 2.0}
        assert _iou(sq, dict(sq, angle=90)) == pytest.approx(1.0, abs=1e-3)

    def test_centres_are_scaled_by_the_aspect_too(self):
        from potato.server_utils.iaa.attribute_agreement import _iou
        # On a 2:1 picture, boxes 0.1 wide centred at x 0.45 and 0.55 are
        # 20 px wide with centres 20 px apart (per 100 px height): touching,
        # not overlapping. Turned 180 degrees, A is the same shape.
        a = {"x": 0.40, "y": 0.45, "width": 0.1, "height": 0.1, "angle": 180, "aspect": 2.0}
        b = {"x": 0.50, "y": 0.45, "width": 0.1, "height": 0.1, "angle": 0, "aspect": 2.0}
        assert _iou(a, b) == pytest.approx(0.0, abs=1e-3)

    def test_the_angle_is_interpolated_the_short_way(self):
        from potato.server_utils.iaa.attribute_agreement import _box_at
        a = {"x": 0.0, "y": 0.0, "width": 0.1, "height": 0.1, "angle": 350, "aspect": 1.0}
        assert _box_at({0: a, 10: dict(a, angle=10)}, 5)["angle"] == pytest.approx(0.0)


class TestVideoExports:
    def test_mot_writes_the_enclosing_upright_box_and_says_so(self, tmp_path):
        ctx = video_context(tmp_path, [track("t1", kf(0, 0.4, angle=90), kf(1, 0.4, angle=90))])
        result = export_registry.export("mot", ctx, str(tmp_path / "out"),
                                        {"width": "1000", "height": "500"})
        row = (tmp_path / "out" / "clip" / "gt" / "gt.txt").read_text().splitlines()[0].split(",")
        # 200 x 50 px turned 90 about its centre (500, 250): 50 x 200 at (475, 150).
        assert [float(v) for v in row[2:6]] == pytest.approx([475, 150, 50, 200])
        assert any("enclosing them" in w for w in result.warnings)

    def test_mot_turns_the_box_between_keyframes(self, tmp_path):
        ctx = video_context(tmp_path, [track("t1", kf(0, 0.4, angle=0), kf(2, 0.4, angle=90))])
        export_registry.export("mot", ctx, str(tmp_path / "out"),
                               {"width": "1000", "height": "500"})
        rows = (tmp_path / "out" / "clip" / "gt" / "gt.txt").read_text().splitlines()
        # Frame 2 of 3 is at 45 degrees: a 200 x 50 px box encloses in a
        # square 250 / sqrt(2) on a side.
        w, h = (float(v) for v in rows[1].split(",")[4:6])
        assert (w, h) == pytest.approx((250 / 2 ** 0.5, 250 / 2 ** 0.5), abs=0.01)   # 2 decimals

    def test_dota_frames_hold_the_turned_corners(self, tmp_path):
        ctx = video_context(tmp_path, [track("t1", kf(0, 0.4, angle=90), kf(2, 0.6, angle=90),
                                             difficult=True)])
        result = export_registry.export("dota", ctx, str(tmp_path / "out"),
                                        {"width": "1000", "height": "500"})
        assert result.success
        lines = (tmp_path / "out" / "labelTxt" / "clip" / "000002.txt").read_text().splitlines()
        assert lines[:2] == ["imagesource:Potato", "gsd:null"]
        fields = lines[2].split()
        # Frame 2 of 3 (index 1): x interpolated to 0.5, centre (600, 250);
        # the unturned top-left (500, 225) turns 90 to (625, 150).
        assert [float(v) for v in fields[:2]] == pytest.approx([625, 150])
        assert fields[8:] == ["plane", "1"]
        assert sorted(p.name for p in (tmp_path / "out" / "labelTxt" / "clip").iterdir()) == [
            "000001.txt", "000002.txt", "000003.txt"]

    def test_yolo_obb_video_writes_fractions_per_frame(self, tmp_path):
        ctx = video_context(tmp_path, [track("t1", kf(0, 0.4, angle=0))])
        export_registry.export("yolo_obb_video", ctx, str(tmp_path / "out"),
                               {"width": "1000", "height": "500"})
        line = (tmp_path / "out" / "labels" / "clip" / "000001.txt").read_text().split()
        assert line[0] == "0"
        assert [float(v) for v in line[1:]] == pytest.approx(
            [0.4, 0.45, 0.6, 0.45, 0.6, 0.55, 0.4, 0.55])
        assert 'names: ["plane"]' in (tmp_path / "out" / "data.yaml").read_text()

    def test_an_unknown_size_is_reported_not_guessed(self, tmp_path):
        ctx = video_context(tmp_path, [track("t1", kf(0, 0.4, angle=10))])
        result = export_registry.export("dota", ctx, str(tmp_path / "out"), {})
        assert any("pixel size is unknown" in w for w in result.warnings)


class TestDOTAImages:
    def test_rotated_upright_and_four_point_shapes(self, tmp_path):
        scheme = {"annotation_type": "image_annotation", "name": "objs",
                  "labels": ["small vehicle"], "tools": ["bbox", "rotated_bbox", "polygon"]}
        objects = [
            {"type": "rotated_bbox", "label": "small vehicle",
             "coordinates": {"cx": 0.5, "cy": 0.5, "width": 0.2, "height": 0.1, "angle": 90,
                             "aspect": 1.0}},
            {"type": "bbox", "label": "small vehicle",
             "coordinates": {"x": 0.1, "y": 0.1, "width": 0.1, "height": 0.1}},
            {"type": "polygon", "label": "small vehicle",
             "coordinates": [{"x": 0.0, "y": 0.0}, {"x": 0.1, "y": 0.0}, {"x": 0.1, "y": 0.1},
                             {"x": 0.0, "y": 0.1}, {"x": 0.05, "y": 0.15}]},
        ]
        ctx = ExportContext(
            config={}, schemas=[scheme], output_dir=str(tmp_path),
            items={"img": {"id": "img", "image_url": "pics/harbour.png", "width": 100,
                           "height": 100}},
            annotations=[{"instance_id": "img", "user_id": "a",
                          "image_annotations": {"objs": objects}}])
        result = export_registry.export("dota", ctx, str(tmp_path / "out"))
        lines = (tmp_path / "out" / "labelTxt" / "harbour.txt").read_text().splitlines()
        rotated, upright, polygon = (l.split() for l in lines[2:])
        # 20 x 10 centred at (50, 50), turned 90: top-left (40, 45) -> (55, 40).
        assert [float(v) for v in rotated[:2]] == pytest.approx([55, 40])
        assert rotated[8:] == ["small-vehicle", "0"]
        assert [float(v) for v in upright[:8]] == pytest.approx([10, 10, 20, 10, 20, 20, 10, 20])
        assert any("1 polygon shape(s) were written as the upright box" in w
                   for w in result.warnings)
        assert len(polygon) == 10


class TestScheme:
    def test_rotated_boxes_are_a_tracking_tool_with_their_keys(self):
        from potato.server_utils.schemas.video_annotation import page_keys
        scheme = {"annotation_type": "video_annotation", "name": "v", "mode": "tracking",
                  "tracking_options": {"tools": ["bbox", "rotated_bbox"]}}
        assert {"q", "e"} <= set(page_keys(scheme))
        assert "q" not in page_keys(dict(scheme, tracking_options={"tools": ["bbox"]}))

    def test_the_layout_offers_the_tool(self):
        from potato.server_utils.schemas.video_annotation import generate_video_annotation_layout
        html, _keys = generate_video_annotation_layout({
            "annotation_type": "video_annotation", "name": "v", "description": "d",
            "mode": "tracking", "labels": ["plane"],
            "tracking_options": {"tools": ["bbox", "rotated_bbox"]}})
        assert 'data-tool="rotated_bbox"' in html and "Rotated box" in html


class TestReviewFixes:
    def test_exactly_opposite_turns_clockwise_as_the_page_does(self):
        from potato.export.mot_exporter import _box_between
        from potato.server_utils.iaa.attribute_agreement import _box_at
        a = {"x": 0.0, "y": 0.0, "width": 0.1, "height": 0.1, "angle": 0, "aspect": 1.0}
        b = dict(a, angle=180)
        # tracking-interpolation.js: 0 -> 180 passes 36, 90, 144 (turn in (-180, 180]).
        for frame, want in ((2, 36.0), (5, 90.0), (8, 144.0)):
            assert _box_at({0: a, 10: b}, frame)["angle"] == pytest.approx(want)
            assert _box_between([(0, a), (10, b)], frame)["angle"] == pytest.approx(want)

    @pytest.mark.parametrize("fmt", ["yolo_obb_video"])
    def test_data_yaml_survives_awkward_labels(self, tmp_path, fmt):
        yaml = pytest.importorskip("yaml")
        tricky = ["it's \"q\"", "back\\slash", "a: b # c"]
        ctx = video_context(tmp_path, [track("t%d" % n, kf(0, 0.4, angle=0), label=label)
                                       for n, label in enumerate(tricky)])
        ctx.schemas[0]["labels"] = []
        out = tmp_path / "o:ut #1"
        export_registry.export(fmt, ctx, str(out), {"width": "1000", "height": "500"})
        data = yaml.safe_load((out / "data.yaml").read_text())
        assert data["names"] == sorted(tricky) and data["path"] == str(out)


def test_image_yolo_data_yaml_survives_awkward_labels(tmp_path):
    yaml = pytest.importorskip("yaml")
    label = "it's \"q\" \\ x"
    scheme = {"annotation_type": "image_annotation", "name": "objs", "labels": [label],
              "tools": ["bbox"]}
    ctx = ExportContext(
        config={}, schemas=[scheme], output_dir=str(tmp_path),
        items={"img": {"id": "img", "image_url": "a.png", "width": 100, "height": 100}},
        annotations=[{"instance_id": "img", "user_id": "a", "image_annotations": {"objs": [
            {"type": "bbox", "label": label,
             "coordinates": {"x": 0.1, "y": 0.1, "width": 0.1, "height": 0.1}}]}}])
    export_registry.export("yolo", ctx, str(tmp_path / "out"))
    assert yaml.safe_load((tmp_path / "out" / "data.yaml").read_text())["names"] == [label]
