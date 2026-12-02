"""affect_grid: generator, validation, agreement, export and the MCP shape.

The browser side (placing, dragging, keyboard, the trace) is in
tests/jest/affect-grid.test.js and tests/selenium/test_affect_grid_ui.py.
"""

import csv
import json
import os

import pytest
from bs4 import BeautifulSoup

from potato.item_state_management import Label
from potato.server_utils.config_module import (
    ConfigValidationError, validate_single_annotation_scheme)
from potato.server_utils.schemas.registry import schema_registry
from tests.helpers.test_utils import create_test_directory
from tests.unit.test_iaa_dispatcher_gathering import run_report

BASE = {"annotation_type": "affect_grid", "name": "affect",
        "description": "How does it feel?", "annotation_id": 0}


def scheme(**extra):
    return {**BASE, **extra}


def render(**extra):
    html, keys = schema_registry.generate(scheme(**extra))
    return BeautifulSoup(html, "html.parser"), keys


# ---------------------------------------------------------------- generator --

class TestGenerator:
    def test_one_hidden_answer_input_starting_empty(self):
        soup, keys = render()
        assert keys == []
        form = soup.find("form", attrs={"data-annotation-type": "affect_grid"})
        assert form is not None and "annotation-error" not in str(soup)
        inputs = form.find_all("input", class_="annotation-input")
        assert len(inputs) == 1
        h = inputs[0]
        assert h["type"] == "hidden"
        assert h["name"] == "affect:::affect"
        assert (h["schema"], h["label_name"]) == ("affect", "affect")
        assert h["value"] == ""
        # No trace input unless continuous is configured.
        assert form.find("input", class_="annotation-data-input") is None
        assert form.find(class_="ag-marker").has_attr("hidden")

    def test_default_axes_are_valence_by_arousal(self):
        soup, _ = render()
        cfg = json.loads(soup.find("form")["data-affect-config"])
        assert (cfg["x"]["name"], cfg["y"]["name"]) == ("valence", "arousal")
        assert (cfg["x"]["min"], cfg["x"]["max"]) == (-1, 1)
        assert cfg["x"]["step"] == pytest.approx(0.1)
        assert soup.find(class_="ag-x-min").text == "Unpleasant"
        assert soup.find(class_="ag-y-max").text == "Excited"

    def test_a_named_axis_does_not_inherit_valence_labels(self):
        soup, _ = render(x_axis={"name": "dominance", "min": 1, "max": 9})
        cfg = json.loads(soup.find("form")["data-affect-config"])
        assert cfg["x"] == {"name": "dominance", "label": "dominance", "min": 1, "max": 9,
                            "step": pytest.approx(0.4)}
        assert soup.find(class_="ag-x-min") is None

    def test_circle_grid_lines_stop_at_the_rim(self):
        soup, _ = render(shape="circle", grid_lines=4)
        assert "ag-shape-circle" in soup.find(class_="ag-pad")["class"]
        assert soup.find("circle", class_="ag-bg") is not None
        lines = soup.find_all("line", class_="ag-grid")
        assert len(lines) == 4      # 25% and 75%, both directions
        for line in lines:
            for end in (("x1", "y1"), ("x2", "y2")):
                x, y = float(line[end[0]]), float(line[end[1]])
                assert (x - 50) ** 2 + (y - 50) ** 2 == pytest.approx(2500, abs=0.01)

    def test_grid_lines_off_leaves_the_axes(self):
        soup, _ = render(grid_lines=False)
        assert soup.find_all("line", class_="ag-grid") == []
        assert len(soup.find_all("line", class_="ag-axis")) == 2

    def test_quadrant_and_centre_labels_are_escaped(self):
        soup, _ = render(quadrant_labels={"top_right": "<b>Excited</b>"}, center_marker="Calm & still")
        q = soup.find(class_="ag-q-top-right")
        assert q.text == "<b>Excited</b>" and q.find("b") is None
        assert soup.find(class_="ag-center-label").text == "Calm & still"
        assert soup.find(class_="ag-q-top-left") is None

    def test_continuous_adds_the_trace_input(self):
        soup, _ = render(continuous={"display_field": "clip", "sample_hz": 5})
        d = soup.find("input", class_="annotation-data-input")
        # name=schema plus schema/label_name, so both server restore loops
        # (item page and phase page) find it under the label "_data".
        assert (d["name"], d["schema"], d["label_name"]) == ("affect", "affect", "_data")
        cfg = json.loads(soup.find("form")["data-affect-config"])
        assert cfg["continuous"] == {"display_field": "clip", "sample_hz": 5}

    def test_required_sets_validation(self):
        soup, _ = render(label_requirement={"required": True})
        assert soup.find("input", class_="annotation-input")["validation"] == "required"

    def test_bad_config_renders_the_error_placeholder(self):
        soup, _ = render(shape="oval")
        assert "annotation-error" in str(soup)


# --------------------------------------------------------------- validation --

def assert_refused(fragment, **extra):
    with pytest.raises(ConfigValidationError) as e:
        validate_single_annotation_scheme(scheme(**extra), "annotation_schemes[0]")
    assert fragment in str(e.value)


class TestValidation:
    def test_full_config_is_accepted(self):
        validate_single_annotation_scheme(scheme(
            x_axis={"name": "v", "label": "V", "min": 1, "max": 9, "min_label": "a",
                    "max_label": "b", "step": 0.5},
            y_axis={"name": "a", "min": 1, "max": 9},
            shape="circle", grid_lines=6, center_marker=True, precision=2, size=400,
            show_value=False, quadrant_labels={"top_left": "x"}, instructions="i",
            continuous={"display_field": "clip", "sample_hz": 4}), "p")

    @pytest.mark.parametrize("extra,fragment", [
        ({"x_axis": {"min": 1, "max": 1}}, "must be less than"),
        ({"y_axis": {"min": "low"}}, "y_axis.min must be a number"),
        ({"x_axis": {"min": True}}, "x_axis.min must be a number"),
        ({"x_axis": {"colour": "red"}}, "unknown keys ['colour']"),
        ({"x_axis": {"step": 0}}, "step must be a number above 0"),
        ({"x_axis": {"step": 5}}, "larger than the axis range"),
        ({"x_axis": {"min_label": True}}, "must be text"),
        ({"x_axis": "valence"}, "x_axis must be a mapping"),
        ({"x_axis": {"name": "same"}, "y_axis": {"name": "same"}}, "different names"),
        ({"shape": "oval"}, "shape must be one of square, circle"),
        ({"quadrant_labels": {"north": "x"}}, "unknown keys ['north']"),
        ({"quadrant_labels": ["a", "b"]}, "quadrant_labels must be a mapping"),
        ({"grid_lines": 1}, "grid_lines must be"),
        ({"center_marker": ""}, "center_marker must be"),
        ({"precision": 9}, "precision must be"),
        ({"size": 50}, "size must be"),
        ({"show_value": "yes"}, "show_value must be true or false"),
        ({"continuous": {"sample_hz": 10}}, "continuous.display_field must name"),
        ({"continuous": {"display_field": "clip", "sample_hz": 0}}, "sample_hz must be"),
        ({"continuous": {"display_field": "clip", "rate": 3}}, "unknown keys ['rate']"),
        ({"continuous": True}, "continuous must be a mapping"),
    ])
    def test_refusals(self, extra, fragment):
        assert_refused(fragment, **extra)

    def test_display_field_must_be_audio_or_video(self):
        from potato.server_utils.displays.viewer_display import validate_viewer_config
        schemes = [scheme(continuous={"display_field": "clip"})]
        ok = {"instance_display": {"fields": [{"key": "clip", "type": "audio"}]},
              "annotation_schemes": schemes}
        assert validate_viewer_config(ok) == []
        video = {"instance_display": {"fields": [{"key": "clip", "type": "video"}]},
                 "annotation_schemes": schemes}
        assert validate_viewer_config(video) == []
        text = {"instance_display": {"fields": [{"key": "clip", "type": "text"},
                                                {"key": "song", "type": "audio"}]},
                "annotation_schemes": schemes}
        errors = validate_viewer_config(text)
        assert len(errors) == 1 and "'clip'" in errors[0] and "song" in errors[0]
        assert validate_viewer_config({"annotation_schemes": schemes})

    def test_wrong_display_field_stops_the_config_loading(self):
        from potato.server_utils.config_module import validate_instance_display_config
        with pytest.raises(ConfigValidationError, match="does not name an audio or video field"):
            validate_instance_display_config({
                "instance_display": {"fields": [{"key": "text", "type": "text"}]},
                "annotation_schemes": [scheme(continuous={"display_field": "clip"})]})


# ---------------------------------------------------------------- agreement --

def point(x, y):
    return json.dumps({"x": x, "y": y})


class TestAgreement:
    def test_each_axis_is_scored_as_interval(self):
        s = scheme(x_axis={"name": "valence"}, y_axis={"name": "arousal"})
        # Same valence everywhere, arousal reversed: the axes must not be pooled
        # into one number that hides the split.
        alice = {"i1": {("affect", "affect"): point(-0.8, 0.9)},
                 "i2": {("affect", "affect"): point(0.1, 0.0)},
                 "i3": {("affect", "affect"): point(0.7, -0.6)}}
        bob = {"i1": {("affect", "affect"): point(-0.8, -0.6)},
               "i2": {("affect", "affect"): point(0.1, 0.0)},
               "i3": {("affect", "affect"): point(0.7, 0.9)},
               # A trace is not an answer to compare.
               }
        bob["i1"][("affect", "_data")] = json.dumps({"trace": [[0, 1, 1]]})
        m = run_report({"alice": alice, "bob": bob}, s)
        assert m["scale"] == "interval"
        assert m["n_items"] == 3 and m["n_annotators"] == 2
        assert m["valence"]["alpha_interval"] == pytest.approx(1.0)
        assert m["arousal"]["alpha_interval"] < 0
        assert "_data" not in m

    def test_unreadable_answers_are_skipped(self):
        alice = {"i1": {("affect", "affect"): "not json"}}
        bob = {"i1": {("affect", "affect"): point(0, 0)}}
        m = run_report({"alice": alice, "bob": bob}, scheme())
        assert m["n_items"] == 0


# ------------------------------------------------------------------- export --

class TestExport:
    def context(self, out):
        from potato.export.base import ExportContext
        trace = {"display_field": "clip", "sample_hz": 10,
                 "trace": [[0.2, 0.1, 0.1], [0.0, 0.0, 0.0], [0.1, 0.05, 0.02]],
                 "final": {"x": 0.1, "y": 0.1}}
        annotations = [
            {"instance_id": "i1", "user_id": "alice",
             "labels": {"affect": {"affect": point(0.1, 0.1), "_data": json.dumps(trace)}}},
            {"instance_id": "i1", "user_id": "bob", "labels": {"affect": {"affect": point(-0.5, 0.25)}}},
            {"instance_id": "i2", "user_id": "bob", "labels": {"other": {"x": "1"}}},
        ]
        phase = [{"user_id": "carol", "phase": "prestudy", "page": "mood", "schema": "affect",
                  "label_name": "affect", "value": point(0.3, -0.3)}]
        return ExportContext(config={}, annotations=annotations, items={},
                             schemas=[scheme(), {"annotation_type": "text", "name": "other"}],
                             output_dir=out, phase_responses=phase)

    def test_points_and_trace_csv(self):
        from potato.export.registry import export_registry
        out = create_test_directory("affect_trace_export")
        exporter = export_registry.get("affect_trace")
        ctx = self.context(out)
        assert exporter.can_export(ctx) == (True, "")
        result = exporter.export(ctx, out)
        assert result.success, result.errors
        with open(os.path.join(out, "affect_points.csv")) as f:
            points = list(csv.DictReader(f))
        assert [(r["user_id"], r["instance_id"], r["page"], r["x"], r["y"]) for r in points] == [
            ("carol", "", "mood", "0.3", "-0.3"),
            ("alice", "i1", "", "0.1", "0.1"),
            ("bob", "i1", "", "-0.5", "0.25"),
        ]
        assert {(r["x_axis"], r["y_axis"]) for r in points} == {("valence", "arousal")}
        with open(os.path.join(out, "affect_trace.csv")) as f:
            rows = list(csv.DictReader(f))
        assert [(r["user_id"], r["t"], r["x"], r["y"]) for r in rows] == [
            ("alice", "0.0", "0.0", "0.0"), ("alice", "0.1", "0.05", "0.02"),
            ("alice", "0.2", "0.1", "0.1")]

    def test_no_trace_file_without_a_trace(self):
        from potato.export.affect_trace_exporter import AffectTraceExporter
        from potato.export.base import ExportContext
        out = create_test_directory("affect_trace_export_points_only")
        for name in ("affect_trace.csv", "affect_points.csv"):
            if os.path.exists(os.path.join(out, name)):
                os.remove(os.path.join(out, name))
        ctx = ExportContext(config={}, items={}, schemas=[scheme()], output_dir=out,
                            annotations=[{"instance_id": "i1", "user_id": "a",
                                          "labels": {"affect": {"affect": point(0, 1)}}}])
        result = AffectTraceExporter().export(ctx, out)
        assert result.files_written == [os.path.join(out, "affect_points.csv")]
        assert not os.path.exists(os.path.join(out, "affect_trace.csv"))

    def test_cannot_export_without_the_type(self):
        from potato.export.affect_trace_exporter import AffectTraceExporter
        from potato.export.base import ExportContext
        ctx = ExportContext(config={}, annotations=[], items={},
                            schemas=[{"annotation_type": "radio", "name": "r"}], output_dir=".")
        ok, why = AffectTraceExporter().can_export(ctx)
        assert not ok and "affect_grid" in why


# ---------------------------------------------------------------------- MCP --

class TestMcpShape:
    def test_spec_describes_the_axes(self):
        from potato.mcp_server.answer_shapes import scheme_spec
        spec = scheme_spec(scheme(shape="circle", y_axis={"name": "arousal", "min": 1, "max": 9}))
        assert spec["writable"] is True
        a = spec["answer"]
        assert a["kind"] == "point" and a["shape"] == "circle"
        assert (a["x"]["name"], a["x"]["min"], a["x"]["max"]) == ("valence", -1, 1)
        assert (a["y"]["name"], a["y"]["min"], a["y"]["max"]) == ("arousal", 1, 9)
        assert a["example"] == {"x": 0, "y": 5}

    def test_payload_matches_the_page(self):
        from potato.mcp_server.answer_shapes import answer_to_payload
        # The page writes JSON.stringify({x, y}): compact, 1.0 as 1.
        assert answer_to_payload(scheme(), {"x": 0.25, "y": -1.0}) == {
            "affect:::affect": '{"x":0.25,"y":-1}'}
        assert answer_to_payload(scheme(), {"valence": 0.123456, "arousal": 0}) == {
            "affect:::affect": '{"x":0.123,"y":0}'}

    @pytest.mark.parametrize("value,fragment", [
        ({"x": 2, "y": 0}, "outside -1.0 to 1.0"),
        ({"x": 0}, "needs both x"),
        ({"x": 0, "y": 0, "z": 1}, "keys ['z']"),
        ({"x": "nan", "y": 0}, "finite"),
        ([0, 0], "must be an object"),
    ])
    def test_refusals(self, value, fragment):
        from potato.mcp_server.answer_shapes import AnswerError, answer_to_payload
        with pytest.raises(AnswerError, match=None) as e:
            answer_to_payload(scheme(), value)
        assert fragment in str(e.value)

    def test_circle_refuses_the_corner(self):
        from potato.mcp_server.answer_shapes import AnswerError, answer_to_payload
        assert answer_to_payload(scheme(shape="circle"), {"x": 0.7, "y": 0.7})
        with pytest.raises(AnswerError, match="outside the circle"):
            answer_to_payload(scheme(shape="circle"), {"x": 0.9, "y": 0.9})
        assert answer_to_payload(scheme(), {"x": 0.9, "y": 0.9})

    def test_read_back_is_the_written_shape(self):
        from potato.mcp_server.answer_shapes import stored_to_answers
        stored = {Label("affect", "affect"): '{"x":0.25,"y":-1}',
                  Label("affect", "_data"): '{"trace":[]}'}
        assert stored_to_answers({"affect": scheme()}, stored) == {"affect": {"x": 0.25, "y": -1.0}}


class TestRoundingStaysOnThePad:
    """A point that passes the answer check must still pass it after rounding
    to `precision`: the save path checks the stored point. Rounding carried
    rim points out of a circle whose centre is off the precision grid."""

    @staticmethod
    def _scheme(lo, hi, precision, shape="circle"):
        return {"annotation_type": "affect_grid", "name": "a", "description": "d",
                "shape": shape, "precision": precision,
                "x_axis": {"name": "valence", "min": lo[0], "max": hi[0],
                           "min_label": "l", "max_label": "h"},
                "y_axis": {"name": "arousal", "min": lo[1], "max": hi[1],
                           "min_label": "l", "max_label": "h"}}

    def test_the_reported_point_on_a_1_to_10_circle(self):
        from potato.server_utils.schemas.affect_grid import answer_problem, round_on_pad
        scheme = self._scheme((1, 1), (10, 10), 0)
        point = round_on_pad(scheme, {"x": 9.896427716905862, "y": 5.296270050197778})
        assert point == {"x": 9.0, "y": 5.0}
        assert answer_problem(scheme, "a", point) is None

    @pytest.mark.parametrize("lo, hi, precision", [
        ((-1, -1), (1, 1), 3), ((1, 1), (10, 10), 0), ((0, 0), (0.5, 0.5), 1),
        ((-3, 0), (4, 7), 0), ((1, 1), (10, 10), 1), ((0.05, 0), (0.95, 1), 1)])
    @pytest.mark.parametrize("shape", ["circle", "square"])
    def test_points_near_the_rim_round_onto_the_pad(self, lo, hi, precision, shape):
        import math
        from potato.server_utils.schemas.affect_grid import answer_problem, round_on_pad
        scheme = self._scheme(lo, hi, precision, shape)
        cx, cy = (lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2
        ax, ay = (hi[0] - lo[0]) / 2, (hi[1] - lo[1]) / 2
        for i in range(720):
            a = 2 * math.pi * i / 720
            r = 1 if shape == "circle" else 1 / max(abs(math.cos(a)), abs(math.sin(a)))
            point = {"x": cx + ax * r * math.cos(a), "y": cy + ay * r * math.sin(a)}
            point = {k: min(max(v, lo[0] if k == "x" else lo[1]), hi[0] if k == "x" else hi[1])
                     for k, v in point.items()}
            assert answer_problem(scheme, "a", round_on_pad(scheme, point)) is None, point

    def test_a_circle_with_no_grid_point_near_its_centre_is_refused(self):
        from potato.server_utils.schemas.affect_grid import validate_scheme
        with pytest.raises(ValueError, match="precision 0"):
            validate_scheme(self._scheme((0, 0), (1, 1), 0))
        validate_scheme(self._scheme((0, 0), (1, 1), 0, shape="square"))
        validate_scheme(self._scheme((0, 0), (1, 1), 1))
