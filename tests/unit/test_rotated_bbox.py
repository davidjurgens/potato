"""The rotated_bbox tool: a box with an angle.

Stored as ``{cx, cy, width, height, angle, aspect}``, the ellipse convention:
centre and size as fractions of the image's width and height, angle in degrees
clockwise, and the image's width/height so code that never sees the image can
still rebuild the true corners. Every consumer gets the four corners as
``points`` from ``normalize_annotation_object``, so polygon-aware code reads
rotated boxes with no special case, and the formats that have a rotated box of
their own (CVAT, YOLO-OBB) get the exact parameters.
"""

from __future__ import annotations

import json
import math
import os
import xml.etree.ElementTree as ET

import pytest

from potato.export.base import ExportContext
from potato.export.cv_utils import (normalize_annotation_object,
                                    rotated_box_corners,
                                    rotated_box_normalized_corners,
                                    to_client_object)
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

# A 2:1 image, so a rotation done in normalized space instead of pixels shows.
W, H = 800, 400


def rbox(cx=0.5, cy=0.5, w=0.25, h=0.125, angle=30.0, label="car"):
    """A rotated box as the browser stores it on a W x H image."""
    return {"type": "rotated_bbox", "label": label, "color": "#f00",
            "coordinates": {"cx": cx, "cy": cy, "width": w, "height": h,
                            "angle": angle, "aspect": W / H}}


@pytest.fixture
def out():
    d = create_test_directory("rotated_bbox")
    yield d
    cleanup_test_directory(d)


def context(objects, out_dir):
    return ExportContext(
        config={"annotation_task_name": "rotated"},
        schemas=[{"annotation_type": "image_annotation", "name": "objects",
                  "labels": [{"name": "car"}, {"name": "ship"}]}],
        annotations=[{"instance_id": "img_1", "user_id": "ann",
                      "image_annotations": {"objects": objects}}],
        items={"img_1": {"image_width": W, "image_height": H,
                         "file_name": "img_1.jpg"}},
        output_dir=out_dir,
    )


class TestGeometry:
    def test_corners_at_ninety_degrees(self):
        corners = rotated_box_corners(10, 10, 4, 2, 90)
        assert [[round(x, 6), round(y, 6)] for x, y in corners] == [
            [11, 8], [11, 12], [9, 12], [9, 8]]

    def test_normalize_gives_pixels_corners_extent_and_area(self):
        canon = normalize_annotation_object(rbox(angle=0), W, H)
        assert canon["obb"] == {"cx": 400.0, "cy": 200.0, "width": 200.0,
                                "height": 50.0, "angle": 0.0}
        assert canon["bbox"] == pytest.approx([300.0, 175.0, 200.0, 50.0])
        assert canon["area"] == pytest.approx(200.0 * 50.0)
        assert len(canon["points"]) == 4

    def test_extent_of_a_turned_box(self):
        canon = normalize_annotation_object(rbox(angle=90), W, H)
        # 200x50 px turned a quarter: 50 wide, 200 tall
        assert canon["bbox"][2:] == pytest.approx([50.0, 200.0])

    def test_round_trip_through_the_client_shape(self):
        obj = rbox(angle=37.5)
        canon = normalize_annotation_object(obj, W, H)
        back = to_client_object("rotated_bbox", "car", img_w=W, img_h=H, obb=canon["obb"])
        for key, value in obj["coordinates"].items():
            assert back["coordinates"][key] == pytest.approx(value), key

    def test_normalized_corners_match_the_pixel_corners(self):
        """Without the image's size, the corners must still be the true
        ones. Rotating the normalized width/height directly shears the box
        on a non-square image."""
        coords = rbox(angle=30)["coordinates"]
        pixel = normalize_annotation_object(rbox(angle=30), W, H)["points"]
        normalized = rotated_box_normalized_corners(coords)
        for (px, py), (nx, ny) in zip(pixel, normalized):
            assert nx * W == pytest.approx(px)
            assert ny * H == pytest.approx(py)

    def test_a_degenerate_box_is_unusable(self):
        assert normalize_annotation_object(rbox(w=0), W, H) is None

    @pytest.mark.parametrize("bad", [{"angle": "abc"}, {"angle": float("nan")},
                                     {"width": -0.3}, {"cx": None}, {"height": True}])
    def test_a_bad_value_makes_the_box_unusable_everywhere(self, bad):
        """A bad angle raised in all seven exporters (aborting the export) and
        in IAA; NaN wrote "0 nan nan ..." to YOLO; a negative width scored
        1.0 in IAA and 0 in grounding."""
        from potato.grounding.metrics import point_in_region
        from potato.server_utils.iaa import geometry
        from potato.server_utils.iaa.geometry_agreement import canonical_object
        obj = rbox()
        obj["coordinates"].update(bad)
        assert normalize_annotation_object(obj, W, H) is None
        assert rotated_box_normalized_corners(obj["coordinates"]) == []
        assert geometry.similarity(canonical_object(rbox()), canonical_object(obj)) == 0.0
        assert point_in_region({"x": 0.5, "y": 0.5}, obj) is False

    def test_a_negative_angle_is_normalized(self):
        assert normalize_annotation_object(rbox(angle=-45), W, H)["obb"]["angle"] == 315


class TestAgreementAndGrading:
    def _canon(self, obj):
        from potato.server_utils.iaa.geometry_agreement import canonical_object
        return canonical_object(obj)

    def test_identical_boxes_agree(self):
        from potato.server_utils.iaa import geometry
        a = self._canon(rbox())
        assert geometry.similarity(a, self._canon(rbox())) == pytest.approx(1.0, abs=1e-6)

    def test_the_angle_matters(self):
        from potato.server_utils.iaa import geometry
        sim = geometry.similarity(self._canon(rbox(angle=0)), self._canon(rbox(angle=90)))
        assert 0 < sim < 0.5

    def test_iou_is_measured_in_pixels(self):
        """Two boxes 90 degrees apart on a 2:1 image: 200x50 vs 50x200 px
        crossing at the centre, IoU = 2500 / (10000 + 10000 - 2500)."""
        from potato.server_utils.iaa import geometry
        sim = geometry.similarity(self._canon(rbox(angle=0)), self._canon(rbox(angle=90)))
        assert sim == pytest.approx(2500 / 17500, abs=1e-6)

    def test_gold_grading_by_overlap(self):
        from potato.server_utils.training_grading import geometry_answer_is_correct
        gold = [rbox(angle=30)]
        assert geometry_answer_is_correct([rbox(angle=32)], gold, 0.5)
        assert not geometry_answer_is_correct([rbox(angle=120)], gold, 0.5)

    def test_detection_ap_indexes_rotated_boxes(self):
        from potato.server_utils.iaa.detection_ap import _AREA_TYPES
        assert "rotated_bbox" in _AREA_TYPES

    def test_a_valid_prelabel(self):
        from potato.server_utils.prelabel_values import valid_shape
        assert valid_shape(rbox())
        assert not valid_shape(rbox(w=-0.1))
        assert not valid_shape(rbox(cx=1.5))

    @pytest.mark.parametrize("aspect", [None, 0, -1, "x", True])
    def test_a_prelabel_needs_the_aspect(self, aspect):
        """Without it the corners are rebuilt as on a square image, and a
        prediction scored against an identical human box lost 25% overlap."""
        from potato.server_utils.prelabel_values import valid_shape
        obj = rbox()
        obj["coordinates"]["aspect"] = aspect
        assert not valid_shape(obj)

    def test_grounding_hit_test_follows_the_angle(self):
        from potato.grounding.metrics import point_in_region, region_center
        box = rbox(angle=90)          # 50 px wide, 200 px tall, centred
        assert region_center(box) == {"x": 0.5, "y": 0.5}
        # 60 px above the centre: inside the turned box, outside the unturned one
        assert point_in_region({"x": 0.5, "y": 0.5 - 60 / H}, box)
        # 60 px right of the centre: inside the unturned box only
        assert not point_in_region({"x": 0.5 + 60 / W, "y": 0.5}, box)


class TestSchema:
    def test_tool_is_valid_and_bound_in_both_profiles(self):
        from potato.server_utils.schemas.image_annotation import (
            KEYBINDING_PROFILES, VALID_TOOLS)
        assert "rotated_bbox" in VALID_TOOLS
        assert all(p["rotated_bbox"] == "o" for p in KEYBINDING_PROFILES.values())

    def test_a_label_on_a_rotate_key_is_warned_about(self, caplog):
        from potato.server_utils.schemas.image_annotation import (
            generate_image_annotation_layout)
        with caplog.at_level("WARNING"):
            generate_image_annotation_layout({
                "annotation_type": "image_annotation", "name": "objects",
                "description": "Boxes", "tools": ["rotated_bbox"],
                "labels": [{"name": "ship", "key_value": "."}]})
        assert "Keybinding conflict" in caplog.text and "'.'" in caplog.text

    def test_rotate_keys_are_reserved_only_with_the_tool(self):
        from potato.server_utils.schemas.image_annotation import page_keys
        assert {",", "."} <= set(page_keys({"tools": ["rotated_bbox"]}))
        assert not {",", "."} & set(page_keys({"tools": ["bbox"]}))

    def test_renders_the_button_and_the_shortcut_help(self):
        from potato.server_utils.schemas.image_annotation import (
            generate_image_annotation_layout)
        html, keys = generate_image_annotation_layout({
            "annotation_type": "image_annotation", "name": "objects",
            "description": "Boxes", "tools": ["bbox", "rotated_bbox"],
            "labels": ["car"]})
        assert 'data-tool="rotated_bbox"' in html
        assert any(k == ",/." for k, _ in keys)


class TestExport:
    def test_coco_writes_corners_extent_and_the_exact_box(self, out):
        from potato.export.coco_exporter import COCOExporter
        res = COCOExporter().export(context([rbox(angle=30)], out), out)
        assert res.success, res.errors
        doc = json.load(open(os.path.join(out, "annotations.json")))
        [ann] = doc["annotations"]
        assert len(ann["segmentation"][0]) == 8
        assert ann["rotated_bbox"]["angle"] == pytest.approx(30.0)
        assert any("rotated box" in w for w in res.warnings)

    def test_coco_round_trip_keeps_it_a_rotated_box(self, out):
        from potato.export.coco_exporter import COCOExporter
        from potato.importers.coco_importer import COCOImporter
        COCOExporter().export(context([rbox(angle=30)], out), out)
        doc = json.load(open(os.path.join(out, "annotations.json")))
        [image] = COCOImporter().parse(doc).images
        [obj] = image.objects
        assert obj["type"] == "rotated_bbox"
        assert obj["coordinates"]["angle"] == pytest.approx(30.0)
        assert obj["coordinates"]["width"] == pytest.approx(0.25)

    def test_yolo_switches_to_obb_for_every_line(self, out):
        from potato.export.yolo_exporter import YOLOExporter
        plain = {"type": "bbox", "label": "ship",
                 "coordinates": {"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}}
        res = YOLOExporter().export(context([rbox(angle=30), plain], out), out)
        assert res.success, res.errors
        label_file = next(f for f in res.files_written if f.endswith("img_1.txt"))
        lines = open(label_file).read().split("\n")
        lines = [ln for ln in lines if ln]
        assert len(lines) == 2
        assert all(len(ln.split()) == 9 for ln in lines), lines
        assert any("YOLO-OBB" in w for w in res.warnings)

    def test_yolo_warns_when_it_clamps_a_box_at_the_edge(self, out):
        from potato.export.yolo_exporter import YOLOExporter
        res = YOLOExporter().export(context([rbox(cx=0.98, w=0.3, h=0.1)], out), out)
        assert res.success
        assert any("clamped" in w for w in res.warnings), res.warnings

    def test_an_unusable_box_does_not_abort_an_export(self, out):
        from potato.export.yolo_exporter import YOLOExporter
        bad = rbox()
        bad["coordinates"]["angle"] = "abc"
        res = YOLOExporter().export(context([bad, rbox()], out), out)
        assert res.success, res.errors
        label_file = next(f for f in res.files_written if f.endswith("img_1.txt"))
        lines = [ln for ln in open(label_file).read().split("\n") if ln]
        assert len(lines) == 1 and "nan" not in lines[0]

    def test_yolo_without_rotated_boxes_is_unchanged(self, out):
        from potato.export.yolo_exporter import YOLOExporter
        plain = {"type": "bbox", "label": "ship",
                 "coordinates": {"x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}}
        res = YOLOExporter().export(context([plain], out), out)
        label_file = next(f for f in res.files_written if f.endswith("img_1.txt"))
        assert len(open(label_file).read().split()) == 5

    def test_cvat_box_with_rotation_round_trips(self, out):
        from potato.export.cvat_exporter import CVATExporter
        from potato.importers.cvat_importer import CVATImporter
        res = CVATExporter().export(context([rbox(angle=30)], out), out)
        assert res.success, res.errors
        doc = ET.parse(res.files_written[0]).getroot()
        box = doc.find(".//box")
        assert float(box.get("rotation")) == pytest.approx(30.0)
        assert float(box.get("xbr")) - float(box.get("xtl")) == pytest.approx(200.0, abs=0.01)
        [image] = CVATImporter().parse(doc).images
        [obj] = image.objects
        assert obj["type"] == "rotated_bbox"
        assert obj["coordinates"]["angle"] == pytest.approx(30.0)

    def test_cvat_import_of_a_rotated_box_is_not_flattened(self):
        """The importer dropped `rotation` and imported the unrotated box."""
        from potato.importers.cvat_importer import CVATImporter
        doc = ET.fromstring(
            '<annotations><version>1.1</version>'
            f'<image id="0" name="a.jpg" width="{W}" height="{H}">'
            '<box label="car" xtl="300" ytl="175" xbr="500" ybr="225" rotation="45"/>'
            '<box label="car" xtl="10" ytl="10" xbr="50" ybr="50"/>'
            '</image></annotations>')
        result = CVATImporter().parse(doc)
        [image] = result.images
        assert [o["type"] for o in image.objects] == ["rotated_bbox", "bbox"]
        assert "rotated_bbox" in result.tools

    @pytest.mark.parametrize("exporter_path, cls", [
        ("potato.export.pascal_voc_exporter", "PascalVOCExporter"),
        ("potato.export.labelme_exporter", "LabelMeExporter"),
        ("potato.export.cityscapes_exporter", "CityscapesExporter"),
        ("potato.export.darwin_exporter", "DarwinExporter"),
    ])
    def test_other_formats_write_something(self, out, exporter_path, cls):
        import importlib
        exporter = getattr(importlib.import_module(exporter_path), cls)()
        res = exporter.export(context([rbox(angle=30)], out), out)
        assert res.success, res.errors
        text = "".join(open(f).read() for f in res.files_written
                       if f.endswith((".json", ".xml")))
        assert "car" in text, f"{cls} dropped the rotated box"
        assert not any("Unknown type" in w for w in res.warnings), res.warnings

    @pytest.mark.parametrize("exporter_path, cls", [
        ("potato.export.coco_exporter", "COCOExporter"),
        ("potato.export.yolo_exporter", "YOLOExporter"),
        ("potato.export.cvat_exporter", "CVATExporter"),
        ("potato.export.pascal_voc_exporter", "PascalVOCExporter"),
        ("potato.export.labelme_exporter", "LabelMeExporter"),
        ("potato.export.cityscapes_exporter", "CityscapesExporter"),
        ("potato.export.darwin_exporter", "DarwinExporter"),
    ])
    def test_every_exporter_says_it_skipped_an_unusable_box(self, out, exporter_path, cls):
        import importlib
        bad = rbox()
        bad["coordinates"]["angle"] = "abc"
        exporter = getattr(importlib.import_module(exporter_path), cls)()
        res = exporter.export(context([bad, rbox()], out), out)
        assert res.success, res.errors
        assert any("nusable" in w for w in res.warnings), (cls, res.warnings)
