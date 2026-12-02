"""The scene_graph export: relations between video tracks."""

import csv
import json
import os

from potato.export.base import ExportContext
from potato.export.registry import export_registry
from potato.export.scene_graph_exporter import SceneGraphExporter

SCHEME = {"annotation_type": "video_annotation", "name": "scene", "description": "d",
          "mode": "tracking", "labels": ["grasper", "gallbladder"],
          "relations": [{"name": "retracts"}]}


def _blob(relations):
    tracks = {"t1": {"label": "grasper", "keyframes": {"0": {"frame": 0}, "40": {"frame": 40}}},
              "t2": {"label": "gallbladder", "keyframes": {"5": {"frame": 5}}}}
    return {"_data": json.dumps({"tracks": tracks, "relations": relations})}


def _context(relations, schemes=(SCHEME,)):
    return ExportContext(
        config={"item_properties": {"text_key": "text"}},
        annotations=[{"instance_id": "v1", "user_id": "ann",
                      "labels": {"scene": _blob(relations)}}],
        items={"v1": {"text": "clip.mp4"}}, schemas=list(schemes), output_dir="")


REL = {"id": "r1", "subject": "t1", "predicate": "retracts", "object": "t2",
       "start_frame": 10, "end_frame": 12}


def test_it_is_registered():
    assert "scene_graph" in export_registry.get_supported_formats()


def test_graphs_csv_and_frames(tmp_path):
    out = tmp_path / "out"
    result = SceneGraphExporter().export(_context([REL]), str(out), {"per_frame": "true"})
    assert result.success, result.errors
    [graph] = json.load(open(out / "scene_graphs.json"))
    assert graph["media"] == "clip.mp4"
    assert graph["objects"] == [{"id": "t1", "label": "grasper", "start_frame": 0, "end_frame": 40},
                                {"id": "t2", "label": "gallbladder", "start_frame": 5, "end_frame": 5}]
    assert graph["relations"][0]["subject_label"] == "grasper"
    [row] = list(csv.DictReader(open(out / "relations.csv")))
    assert (row["predicate"], row["start_frame"], row["object_label"]) == ("retracts", "10", "gallbladder")
    frames = [json.loads(line) for line in open(out / "scene_graph_frames.jsonl")]
    assert [f["frame"] for f in frames] == [10, 11, 12]
    assert frames[0]["relations"] == [["t1", "retracts", "t2"]]


def test_a_relation_naming_a_missing_track_is_left_out(tmp_path):
    result = SceneGraphExporter().export(_context([dict(REL, object="gone")]), str(tmp_path))
    assert not result.success


def test_without_relations_it_cannot_export():
    plain = dict(SCHEME)
    del plain["relations"]
    ok, why = SceneGraphExporter().can_export(_context([REL], (plain,)))
    assert not ok and "relations" in why


def test_per_frame_is_capped(tmp_path, monkeypatch):
    import potato.export.scene_graph_exporter as sg
    monkeypatch.setattr(sg, "MAX_FRAME_ROWS", 2)
    result = SceneGraphExporter().export(_context([REL]), str(tmp_path), {"per_frame": "1"})
    assert result.success and result.warnings
    assert not os.path.exists(tmp_path / "scene_graph_frames.jsonl")


def test_formulas_in_ids_are_not_run_by_a_spreadsheet(tmp_path):
    rel = dict(REL, id='=HYPERLINK("http://x")')
    SceneGraphExporter().export(_context([rel]), str(tmp_path))
    [row] = list(csv.DictReader(open(tmp_path / "relations.csv")))
    assert row["relation_id"] == '\'=HYPERLINK("http://x")'
    assert row["start_frame"] == "10"


def test_an_unknown_per_frame_value_is_an_error(tmp_path):
    result = SceneGraphExporter().export(_context([REL]), str(tmp_path), {"per_frame": "maybe"})
    assert not result.success and "per_frame" in result.errors[0]


def test_spreadsheet_safe_leaves_numbers_alone():
    from potato.export.csv_safety import spreadsheet_safe
    assert spreadsheet_safe("-5") == "-5" and spreadsheet_safe(-5) == -5
    assert spreadsheet_safe("@evil") == "'@evil" and spreadsheet_safe("plain") == "plain"
