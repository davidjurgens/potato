"""Exports stay in their folder whatever item ids and fields say.

Item ids and fields can come from outside senders (trace webhook, MCP
add_items, data sources). The MOT, DAVIS and KITTI-3D exporters joined them
into output paths, so an id such as ``../../x`` or ``/abs/x`` wrote files
outside the export folder; PAGE XML did the same with its ``page_xml`` field
and read the source page from anywhere.
"""

import os

import pytest

from potato.export.option_safety import safe_path_part, safe_user_part
from tests.unit.test_cv_format_roundtrips import bbox, context, polygon


def _files_under(root):
    return {os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs}


def _assert_contained(tmp_path, out, result):
    out = os.path.realpath(out)
    for path in _files_under(tmp_path):
        real = os.path.realpath(path)
        assert real.startswith(out + os.sep), f"wrote outside the export folder: {path}"
    for path in result.files_written:
        assert os.path.realpath(path).startswith(out + os.sep), path


@pytest.mark.parametrize("value, expected", [
    ("MOT17-02", "MOT17-02"), ("scene_0001", "scene_0001"),
    ("..", None), ("../../x", None), ("/etc/x", None), ("", None), (".hidden", None),
])
def test_safe_path_part(value, expected):
    out = safe_path_part(value)
    if expected:
        assert out == expected
    assert "/" not in out and "\\" not in out and out not in ("", ".", "..")
    assert not out.startswith(".")


@pytest.mark.parametrize("value", ["a.b@lab.org", "ann1", "x+y"])
def test_safe_user_part_keeps_usernames(value):
    assert safe_user_part(value) == value


@pytest.mark.parametrize("value", ["..", ".", "", "../x", "/root"])
def test_safe_user_part_refuses_traversal(value):
    out = safe_user_part(value)
    assert out not in (".", "..", "") and "/" not in out


@pytest.mark.parametrize("sequence", ["../../escaped", "/tmp/potato_escape_mot"])
def test_mot_sequence_stays_in_the_export(tmp_path, sequence):
    from potato.export.mot_exporter import MOTExporter
    out = tmp_path / "a" / "b" / "out"
    ctx = context([bbox()], out, items_extra={"sequence": sequence, "frame": 1})
    result = MOTExporter().export(ctx, str(out))
    assert result.success, result.errors
    _assert_contained(tmp_path, out, result)
    assert not os.path.exists("/tmp/potato_escape_mot")


def test_davis_sequence_and_frame_name_stay_in_the_export(tmp_path):
    pytest.importorskip("PIL")
    from potato.export.davis_exporter import DAVISExporter
    out = tmp_path / "a" / "b" / "out"
    ctx = context([dict(polygon(label="bear"), instance=3)], out,
                  items_extra={"sequence": "../../../escaped"})
    # No frame: the file is named after the instance id.
    ctx.annotations[0]["instance_id"] = "../../../evil"
    ctx.items = {"../../../evil": ctx.items["img_1"]}
    result = DAVISExporter().export(ctx, str(out))
    assert result.success, result.errors
    _assert_contained(tmp_path, out, result)


def test_kitti3d_stem_and_user_stay_in_the_export(tmp_path):
    from potato.export.registry import export_registry
    from tests.unit.test_spatial_sequences import TestKitti3DExporter, box
    out = tmp_path / "a" / "b" / "out"
    frames = ["seq/000000.bin", "seq/000001.bin"]
    ctx = TestKitti3DExporter.context({"id": "../../../evil", "point_cloud": frames},
                                      [box(0, "t1", 10.0), box(1, "t1", 11.0)], tmp_path,
                                      users=("..", "ann"))
    result = export_registry.export("kitti_3d", ctx, str(out))
    assert result.files_written
    _assert_contained(tmp_path, out, result)


def test_page_xml_output_and_source_stay_in_bounds(tmp_path):
    from potato.export.page_xml_exporter import PageXMLExporter
    from potato.export.base import ExportContext
    task = tmp_path / "task"
    (task / "page_xml").mkdir(parents=True)
    page = ('<?xml version="1.0"?><PcGts xmlns="http://schema.primaresearch.org/'
            'PAGE/gts/pagecontent/2019-07-15"><Page imageFilename="a.png" '
            'imageWidth="10" imageHeight="10"><TextRegion id="r1"><TextLine id="l1">'
            '<TextEquiv><Unicode>old</Unicode></TextEquiv></TextLine></TextRegion>'
            '</Page></PcGts>')
    (task / "page_xml" / "a.xml").write_text(page)
    (tmp_path / "outside.xml").write_text(page)
    out = tmp_path / "x" / "y" / "out"
    schemes = [{"annotation_type": "text", "name": "transcription"}]
    items = {
        # The source resolves inside the project (task/page_xml/a.xml); the
        # output part "../page_xml/../../task/page_xml/a.xml" climbed out of
        # the export folder.
        "ok": {"page_xml": "page_xml/../page_xml/../../task/page_xml/a.xml", "line_id": "l1"},
        "outside": {"page_xml": str(tmp_path / "outside.xml"), "line_id": "l1"},
        "untrusted": {"page_xml": "page_xml/a.xml", "line_id": "l1",
                      "_potato_untrusted_source": "trace_ingestion"},
    }
    anns = [{"user_id": "u", "instance_id": iid, "labels": {"transcription": {"text": "new"}}}
            for iid in items]
    ctx = ExportContext(config={"task_dir": str(task)}, schemas=schemes, items=items,
                        annotations=anns, output_dir=str(out))
    result = PageXMLExporter().export(ctx, str(out))
    _assert_contained(tmp_path / "x", out, result)
    assert not (tmp_path / "escaped.xml").exists()
    assert len(result.files_written) == 1          # the in-project page was written
    # The outside page and the untrusted item's page were not read.
    assert sum("not a file Potato reads" in w for w in result.warnings) == 2


def test_names_in_any_script_are_kept():
    assert safe_path_part("über") == "über"
    assert safe_path_part("文档1") == "文档1"


def test_two_users_never_share_a_folder():
    assert safe_user_part("a/b") != safe_user_part("a_b")
    assert safe_user_part("a_b") == "a_b"


def test_davis_names_a_frame_after_the_image(tmp_path):
    pytest.importorskip("PIL")
    from potato.export.davis_exporter import DAVISExporter
    out = tmp_path / "out"
    ctx = context([dict(polygon(label="bear"), instance=3)], out,
                  items_extra={"sequence": "bear"})
    ctx.annotations[0]["instance_id"] = "bear/00007.jpg"
    ctx.items = {"bear/00007.jpg": ctx.items["img_1"]}
    result = DAVISExporter().export(ctx, str(out))
    assert any(p.endswith(os.path.join("Annotations", "bear", "00007.png"))
               for p in result.files_written), result.files_written
