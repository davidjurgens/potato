"""
Points on video frames and audio-description support for video_annotation.

Covers the server half: config validation (generator and validator agree),
what the page is told, the stored-value readers, the ``video_points``
exporter, MOT saying it left points out, distance agreement, prelabels, and
the description-fit sum. The browser half is in tests/jest/video-points and
tests/jest/video-audio-description; the round trip through a real browser is
tests/selenium/test_video_points_ui.py.
"""

import csv
import json
import math

import pytest

from potato.export.base import ExportContext
from potato.export.registry import export_registry
from potato.server_utils.config_module import (
    ConfigValidationError, validate_single_annotation_scheme)
from potato.server_utils.iaa.video_points import (
    mark_distances, track_distance, video_point_report)
from potato.server_utils.prelabel_values import prelabel_values
from potato.server_utils.schemas.video_annotation import (
    description_fit, generate_video_annotation_layout, point_and_fit_options)
from potato.server_utils.video_points import point_marks, point_tracks, track_point_at


def scheme(**extra):
    base = {"annotation_type": "video_annotation", "name": "vid", "description": "Mark",
            "labels": ["blur", "warp"]}
    base.update(extra)
    return base


DESC = [{"annotation_type": "text", "name": "desc", "description": "Describe"}]


def blob(frames=None, keyframes=None, tracks=None):
    return {"_data": json.dumps({"video_metadata": {}, "segments": [],
                                 "frame_annotations": frames or {},
                                 "keyframes": keyframes or [], "tracking": {},
                                 "tracks": tracks or {}})}


def frame_point(pid, frame, x, y, label="blur"):
    return {pid: {"id": pid, "frame": frame, "time": frame / 30, "label": label,
                  "color": "#f00", "x": x, "y": y}}


def point_track(tid, label, keyframes, interpolation="linear"):
    return {tid: {"id": tid, "label": label, "interpolation": interpolation,
                  "keyframes": {str(f): {"frame": f, "time": f / 30, "type": "point",
                                         "xNorm": x, "yNorm": y}
                                for f, x, y in keyframes}}}


# ---------------------------------------------------------------- validation

class TestValidation:
    @pytest.mark.parametrize("extra, needle", [
        ({"mode": "segment", "point_marks": True}, "point_marks needs mode frame"),
        ({"mode": "tracking", "point_marks": True}, "point_marks needs mode frame"),
        ({"mode": "frame", "point_marks": "yes"}, "true or false"),
        ({"mode": "frame", "tracking_options": {"tools": ["point"]}}, "point tracks need mode"),
        ({"mode": "tracking", "tracking_options": {"tools": ["polygon"]}}, "tools must be"),
        ({"mode": "tracking", "tracking_options": {"tools": []}}, "tools must be"),
        ({"mode": "frame", "point_marks": True, "point_fade_frames": -1}, "point_fade_frames"),
        ({"mode": "frame", "speech_activity_key": "vad"}, "speech_activity_key needs mode"),
        ({"mode": "segment", "speech_activity_key": ""}, "must name an item field"),
        ({"mode": "segment", "description_fit": {"scheme": "nope"}, "segment_schemes": DESC},
         "must name one of"),
        ({"mode": "segment", "description_fit": {"scheme": "desc", "words_per_second": 0},
          "segment_schemes": DESC}, "words_per_second"),
        ({"mode": "segment", "description_fit": {"scheme": "desc", "speed": 2},
          "segment_schemes": DESC}, "unknown key"),
        ({"mode": "segment", "description_fit": {"scheme": "mood"},
          "segment_schemes": [{"annotation_type": "radio", "name": "mood",
                               "description": "m", "labels": ["a", "b"]}]},
         "counts the words of a text question"),
        ({"mode": "frame", "description_fit": {"scheme": "desc"}, "segment_schemes": DESC},
         "description_fit needs mode"),
        # Blocking is checked on required questions only, so it needs one.
        ({"mode": "segment", "description_fit": {"scheme": "desc", "block_on_overflow": True},
          "segment_schemes": DESC}, "needs label_requirement"),
    ])
    def test_refused_by_the_generator_and_the_validator(self, extra, needle):
        bad = scheme(**extra)
        with pytest.raises(ValueError, match=needle):
            point_and_fit_options(bad)
        html, _ = generate_video_annotation_layout(bad)
        assert "annotation-error" in html
        with pytest.raises(ConfigValidationError, match=needle):
            validate_single_annotation_scheme(bad, "annotation_schemes[0]")

    @pytest.mark.parametrize("extra", [
        {"mode": "frame", "point_marks": True},
        {"mode": "keyframe", "point_marks": True, "point_fade_frames": 0},
        {"mode": "combined", "point_marks": True, "tracking_options": {"tools": ["bbox", "point"]}},
        {"mode": "tracking", "tracking_options": {"tools": ["point"]}},
        {"mode": "segment", "speech_activity_key": "vad", "segment_schemes": DESC,
         "label_requirement": {"required": True},
         "description_fit": {"scheme": "desc", "words_per_second": 3, "block_on_overflow": True}},
    ])
    def test_accepted(self, extra):
        good = scheme(**extra)
        point_and_fit_options(good)
        validate_single_annotation_scheme(good, "annotation_schemes[0]")
        html, _ = generate_video_annotation_layout(good)
        assert "annotation-error" not in html

    def test_defaults(self):
        opts = point_and_fit_options(scheme(mode="tracking"))
        assert opts == {"point_marks": False, "point_fade_frames": 5, "tracking_tools": ["bbox"],
                        "speech_activity_key": None, "description_fit": None}


# ---------------------------------------------------------------- the page

def page_config(html):
    start = html.index("var config = ") + len("var config = ")
    return json.loads(html[start:html.index(";\n", start)])


class TestPage:
    def test_point_marks_reach_the_page(self):
        html, _ = generate_video_annotation_layout(
            scheme(mode="frame", point_marks=True, point_fade_frames=2))
        config = page_config(html)
        assert config["pointMarks"] is True and config["pointFadeFrames"] == 2
        assert 'class="tracking-overlay point-marks"' in html

    def test_tool_toggle_only_with_two_tools(self):
        both, _ = generate_video_annotation_layout(
            scheme(mode="tracking", tracking_options={"tools": ["bbox", "point"]}))
        assert both.count('class="tracking-tool-btn') == 2
        assert page_config(both)["trackingTools"] == ["bbox", "point"]
        assert 'aria-pressed="true"' in both
        only, _ = generate_video_annotation_layout(
            scheme(mode="tracking", tracking_options={"tools": ["point"]}))
        assert 'class="tracking-tool-btn' not in only
        assert "click the object on the video" in only

    def test_segment_mode_now_renders_its_questions(self):
        # segment_schemes in segment mode used to reach the page as [] and
        # every segment was saved with no answers.
        html, _ = generate_video_annotation_layout(scheme(mode="segment", segment_schemes=DESC))
        assert page_config(html)["segmentSchemes"][0]["name"] == "desc"
        assert 'id="segment-questions-template-vid"' in html

    def test_speech_lane_and_fit_reach_the_page(self):
        html, _ = generate_video_annotation_layout(scheme(
            mode="segment", speech_activity_key="vad", segment_schemes=DESC,
            label_requirement={"required": True},
            description_fit={"scheme": "desc", "block_on_overflow": True}))
        config = page_config(html)
        assert config["speechActivityKey"] == "vad"
        assert config["descriptionFit"] == {"scheme": "desc", "wordsPerSecond": 2.5,
                                            "blockOnOverflow": True}
        assert "speech-lane-legend" in html

    def test_nothing_new_on_a_plain_scheme(self):
        html, _ = generate_video_annotation_layout(scheme(mode="segment"))
        config = page_config(html)
        assert config["pointMarks"] is False and config["descriptionFit"] is None
        assert "speech-lane-legend" not in html and "point-marks" not in html


class TestDescriptionFit:
    def test_words_over_rate_against_length(self):
        assert description_fit("a b c d e", 2.0, 2.5) == {
            "words": 5, "speaking_seconds": 2.0, "segment_seconds": 2.0,
            "overflow_seconds": 0.0, "fits": True}
        over = description_fit("a b c d e f", 2.0, 2.5)
        assert over["fits"] is False and over["overflow_seconds"] == pytest.approx(0.4)
        assert description_fit("", 1, 2.5)["words"] == 0


# ---------------------------------------------------------------- readers

class TestReaders:
    def test_marks_from_frames_and_keyframes(self):
        stored = blob(
            frames={**frame_point("f1", 12, 0.25, 0.5),
                    "40": {"id": "frame_40", "frame": 40, "label": "warp"}},   # no point
            keyframes=[{"id": "k1", "frame": 3, "label": "warp", "x": 0.9, "y": 0.1},
                       {"id": "k2", "frame": 4, "label": "warp"},              # no point
                       {"id": "k3", "frame": 5, "label": "warp", "x": 1.2, "y": 0.1}])
        marks = point_marks(stored)
        assert [(m["kind"], m["id"], m["frame"], m["x"]) for m in marks] == [
            ("keyframe", "k1", 3, 0.9), ("frame", "f1", 12, 0.25)]

    def test_point_tracks_only(self):
        stored = blob(tracks={
            **point_track("t1", "eye", [(10, 0.5, 0.5), (0, 0.1, 0.1)]),
            "t2": {"id": "t2", "label": "car", "keyframes": {
                "0": {"frame": 0, "bbox": {}, "bboxNorm": {"x": 0, "y": 0, "width": 1,
                                                           "height": 1}}}}})
        [track] = point_tracks(stored)
        assert track["id"] == "t1"
        assert [k[0] for k in track["keyframes"]] == [0, 10]
        assert track_point_at(track, 5) == pytest.approx((0.3, 0.3))
        assert track_point_at(track, 11) is None
        held = dict(track, interpolation="constant")
        assert track_point_at(held, 9) == (0.1, 0.1)


# ---------------------------------------------------------------- export

def context(annotations, schemas=None, items=None):
    return ExportContext(config={"item_properties": {"text_key": "text"}},
                         annotations=annotations, items=items or {},
                         schemas=schemas or [scheme(mode="combined", point_marks=True,
                                                    tracking_options={"tools": ["point"]})],
                         output_dir="")


class TestVideoPointsExport:
    def _record(self):
        return {"instance_id": "clip1", "user_id": "ann", "labels": {"vid": blob(
            frames=frame_point("f1", 12, 0.25, 0.5),
            keyframes=[{"id": "k1", "frame": 3, "time": 0.1, "label": "warp",
                        "x": 0.9, "y": 0.1}],
            tracks=point_track("t1", "eye", [(0, 0.1, 0.1), (4, 0.5, 0.9)]))}}

    def test_json_and_csv_rows(self, tmp_path):
        result = export_registry.export(
            "video_points", context([self._record()], items={"clip1": {"text": "/m/a.mp4"}}),
            str(tmp_path))
        assert result.success, result.errors
        rows = json.loads((tmp_path / "video_points.json").read_text())
        assert [(r["source"], r["mark_id"], r["frame"], r["x"], r["y"], r["label"])
                for r in rows] == [
            ("track", "t1", 0, 0.1, 0.1, "eye"), ("keyframe", "k1", 3, 0.9, 0.1, "warp"),
            ("track", "t1", 4, 0.5, 0.9, "eye"), ("frame", "f1", 12, 0.25, 0.5, "blur")]
        assert all(r["media"] == "/m/a.mp4" and r["keyframe"] is True for r in rows)
        with open(tmp_path / "video_points.csv", newline="") as fh:
            table = list(csv.DictReader(fh))
        assert len(table) == 4 and table[0]["schema"] == "vid"
        assert table[-1]["x"] == "0.25"

    def test_interpolate_fills_the_track(self, tmp_path):
        result = export_registry.export("video_points", context([self._record()]),
                                        str(tmp_path), {"interpolate": "true"})
        assert result.success
        track = [r for r in json.loads((tmp_path / "video_points.json").read_text())
                 if r["source"] == "track"]
        assert [r["frame"] for r in track] == [0, 1, 2, 3, 4]
        mid = track[2]
        assert (mid["x"], mid["y"], mid["keyframe"], mid["time"]) == (0.3, 0.5, False, None)

    def test_nothing_to_export_is_a_failure_that_says_where_points_come_from(self, tmp_path):
        result = export_registry.export(
            "video_points", context([{"instance_id": "a", "user_id": "u",
                                      "labels": {"vid": blob()}}]), str(tmp_path))
        assert not result.success
        assert "point_marks" in result.errors[0]


class TestMOTSaysItSkippedPoints:
    def test_point_tracks_and_marks_are_counted_not_called_boxless(self, tmp_path):
        box = {"t2": {"id": "t2", "label": "car", "interpolation": "linear", "keyframes": {
            "0": {"frame": 0, "time": 0, "bboxNorm": {"x": 0.1, "y": 0.1, "width": 0.2,
                                                      "height": 0.2}}}}}
        record = {"instance_id": "clip1", "user_id": "ann", "labels": {"vid": blob(
            frames=frame_point("f1", 2, 0.5, 0.5),
            tracks={**box, **point_track("t1", "eye", [(0, 0.1, 0.1)])})}}
        result = export_registry.export(
            "mot", context([record], items={"clip1": {"width": 640, "height": 480, "fps": 30}}),
            str(tmp_path))
        assert result.success
        joined = " ".join(result.warnings)
        assert "1 point track(s) and 1 point(s) marked on frames were not written" in joined
        assert "video_points" in joined
        assert "normalized box" not in joined
        rows = (tmp_path / "clip1" / "gt" / "gt.txt").read_text().splitlines()
        assert len(rows) == 1 and rows[0].startswith("1,1,64.00,48.00")


# ---------------------------------------------------------------- agreement

def m(frame, x, y, label="blur"):
    return {"frame": frame, "x": x, "y": y, "label": label}


class TestPointAgreement:
    def test_marks_pair_by_least_total_distance(self):
        a = [m(10, 0.10, 0.10), m(10, 0.50, 0.50)]
        b = [m(11, 0.52, 0.50), m(12, 0.10, 0.13)]
        distances, unmatched = mark_distances(a, b, tolerance_frames=5)
        assert sorted(distances) == pytest.approx([0.02, 0.03])
        assert unmatched == 0

    def test_far_frames_and_other_labels_do_not_pair(self):
        far = mark_distances([m(10, 0.1, 0.1)], [m(30, 0.1, 0.1)], tolerance_frames=5)
        assert far == ([], 2)
        other = mark_distances([m(10, 0.5, 0.5, "warp")], [m(10, 0.5, 0.5)], tolerance_frames=5)
        assert other == ([], 2)
        edge = mark_distances([m(10, 0.1, 0.1)], [m(15, 0.1, 0.1)], tolerance_frames=5)
        assert edge == ([0.0], 0)

    def test_distance_is_not_saturated(self):
        # Opposite corners: a distance, not a similarity pinned at 0.
        distances, _ = mark_distances([m(0, 0, 0)], [m(0, 1, 1)], 5)
        assert distances == [pytest.approx(math.sqrt(2))]

    def test_track_distance_over_shared_frames(self):
        a = {"label": "eye", "keyframes": [(0, None, 0.0, 0.0), (10, None, 1.0, 0.0)]}
        b = {"label": "eye", "keyframes": [(5, None, 0.5, 0.1), (20, None, 0.5, 0.1)]}
        # Frames 5..10: a runs 0.5 -> 1.0 in x, b sits at (0.5, 0.1).
        expected = sum(math.hypot(0.1 * k, 0.1) for k in range(6)) / 6
        assert track_distance(a, b) == pytest.approx(expected)
        c = {"label": "eye", "keyframes": [(11, None, 0.0, 0.0)]}
        assert track_distance(a, c) is None

    def test_report_from_stored_values(self):
        rows = {"clip1": {
            "u1": blob(frames=frame_point("p", 10, 0.2, 0.2),
                       tracks=point_track("t", "eye", [(0, 0.1, 0.1), (10, 0.3, 0.1)])),
            "u2": blob(frames={**frame_point("q", 12, 0.2, 0.24),
                               **frame_point("r", 50, 0.9, 0.9)},
                       tracks=point_track("s", "eye", [(0, 0.1, 0.2), (10, 0.3, 0.2)])),
        }}
        report = video_point_report(rows, scheme(point_fade_frames=3))
        assert report["marks"]["mean_pairwise_distance"] == pytest.approx(0.04)
        assert report["marks"]["n_pairs_compared"] == 1
        assert report["marks"]["n_unmatched"] == 1
        assert report["marks"]["tolerance_frames"] == 3
        assert report["tracks"]["mean_pairwise_distance"] == pytest.approx(0.1)
        assert video_point_report({"c": {"u1": blob(), "u2": blob()}}) is None

    def test_presented_as_lower_is_better(self):
        from potato.server_utils.iaa.presentation import metric_scale
        assert metric_scale("points.marks.mean_pairwise_distance") != \
            metric_scale("points.marks.n_unmatched")
        assert metric_scale("points.marks.n_unmatched") == metric_scale("n_items")


# ---------------------------------------------------------------- prelabels

class TestPrelabels:
    def test_point_track_keyframes_are_kept(self):
        payload = {"tracks": {
            **point_track("t1", "blur", [(0, 0.1, 0.2), (5, 0.4, 0.5)]),
            **point_track("t2", "blur", [(0, 1.5, 0.2)]),          # off the picture
        }}
        out = prelabel_values(scheme(mode="tracking", tracking_options={"tools": ["point"]}),
                              payload)
        tracks = json.loads(out["_data"])["tracks"]
        assert list(tracks) == ["t1"]
        assert tracks["t1"]["keyframes"]["5"] == {"frame": 5, "time": 5 / 30, "type": "point",
                                                  "xNorm": 0.4, "yNorm": 0.5}
        assert (tracks["t1"]["startFrame"], tracks["t1"]["endFrame"]) == (0, 5)

    def test_a_track_mixing_boxes_and_points_is_dropped(self):
        track = point_track("t1", "blur", [(0, 0.1, 0.2)])
        track["t1"]["keyframes"]["9"] = {"frame": 9, "bboxNorm": {
            "x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}}
        assert prelabel_values(scheme(mode="tracking"), {"tracks": track}) is None

    def test_frame_and_keyframe_points_with_point_marks(self):
        payload = {"frame_annotations": [m(4, 0.3, 0.4), m(5, 0.3, 2.0), m(6, 0.3, 0.4, "nope")],
                   "keyframes": [dict(m(7, 0.6, 0.6), label="warp")]}
        out = json.loads(prelabel_values(scheme(mode="combined", point_marks=True),
                                         payload)["_data"])
        [frame] = out["frame_annotations"].values()
        assert (frame["frame"], frame["x"], frame["y"], frame["label"]) == (4, 0.3, 0.4, "blur")
        assert frame["id"] in out["frame_annotations"]
        assert out["keyframes"][0]["x"] == 0.6
        # Reads back through the same reader the exporter uses.
        assert [p["kind"] for p in point_marks(out)] == ["frame", "keyframe"]

    def test_points_need_point_marks(self):
        payload = {"frame_annotations": [m(4, 0.3, 0.4)]}
        assert prelabel_values(scheme(mode="frame"), payload) is None
        # And a mode that does not make keyframes takes no keyframe points.
        out = prelabel_values(scheme(mode="frame", point_marks=True),
                              {"keyframes": [m(4, 0.3, 0.4)]})
        assert out is None
