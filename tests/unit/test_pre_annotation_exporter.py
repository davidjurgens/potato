"""
The ``pre_annotation`` export format: one study's answers as the next study's
``pre_annotation.predictions_file``.

The fixture is a real ``annotation_output`` directory with three annotators,
written in the shapes a browser save produces, and read back through the same
loader ``potato export`` uses. The round-trip tests then load the file through
``QualityControlManager``'s predictions_file loader and check the values the
form is seeded from.
"""

from __future__ import annotations

import json
import os
import shutil

import pytest

from potato.export.base import ExportContext
from potato.export.cli import load_annotations_from_output_dir
from potato.export.registry import export_registry
from tests.helpers.test_utils import create_test_directory

SCHEMES = [
    {"annotation_type": "radio", "name": "sentiment", "description": "d",
     "labels": ["positive", "negative", "neutral"]},
    {"annotation_type": "multiselect", "name": "topics", "description": "d",
     "labels": ["news", "sports", "tech"]},
    {"annotation_type": "likert", "name": "quality", "description": "d",
     "size": 5, "min_label": "bad", "max_label": "good"},
    {"annotation_type": "likert", "name": "stance", "description": "d",
     "labels": ["Disagree", "Unsure", "Agree"]},
    {"annotation_type": "slider", "name": "score", "description": "d",
     "min_value": 0, "max_value": 10, "starting_value": 5},
    {"annotation_type": "number", "name": "count", "description": "d"},
    {"annotation_type": "text", "name": "note", "description": "d"},
    {"annotation_type": "span", "name": "entities", "description": "d",
     "labels": ["ORG", "PER"]},
    # Two types this format cannot write.
    {"annotation_type": "select", "name": "pick", "description": "d",
     "labels": ["a", "b"]},
    {"annotation_type": "text", "name": "two_boxes", "description": "d",
     "labels": ["first", "second"]},
]

TEXT_1 = "Acme hired Ada Lovelace."


def _label(schema, name, value):
    return [{"schema": schema, "name": name}, value]


def _span(schema, name, start, end):
    return [{"schema": schema, "name": name, "title": name, "start": start,
             "end": end, "id": f"{schema}_{name}_{start}_{end}"}, "1"]


# user -> instance -> (labels, spans)
STATES = {
    "alice": {
        "i1": ([_label("sentiment", "positive", "positive"),
                _label("topics", "news", "news"), _label("topics", "tech", "tech"),
                _label("quality", "4", "4"), _label("stance", "Agree", "Agree"),
                _label("score", "slider", "3"), _label("count", "number", "5"),
                _label("note", "text_box", "Looks fine."),
                _label("pick", "select-one", "a")],
               [_span("entities", "ORG", 0, 4), _span("entities", "PER", 11, 23)]),
        "i2": ([_label("sentiment", "positive", "positive"),
                _label("score", "slider", "2")],
               [_span("entities", "PER", 0, 3)]),
        "i3": ([_label("sentiment", "neutral", "neutral")], []),
    },
    "bob": {
        "i1": ([_label("sentiment", "positive", "positive"),
                _label("topics", "news", "news"),
                _label("quality", "4", "4"), _label("stance", "Agree", "Agree"),
                _label("score", "slider", "7"), _label("count", "number", "5"),
                _label("note", "text_box", "Looks fine.")],
               [_span("entities", "ORG", 0, 4)]),
        "i2": ([_label("sentiment", "negative", "negative"),
                _label("score", "slider", "6")], []),
        "i3": ([_label("sentiment", "neutral", "neutral")], []),
    },
    "carol": {
        "i1": ([_label("sentiment", "negative", "negative"),
                _label("topics", "news", "news"), _label("topics", "sports", "sports"),
                _label("quality", "5", "5"), _label("stance", "Unsure", "Unsure"),
                _label("score", "slider", "8"), _label("count", "number", "5"),
                _label("note", "text_box", "Typo in line 2")],
               [_span("entities", "ORG", 0, 4), _span("entities", "PER", 11, 23)]),
        "i3": ([_label("sentiment", "neutral", "neutral")], []),
    },
}

ITEMS = {"i1": {"id": "i1", "text": TEXT_1},
         "i2": {"id": "i2", "text": "Bob wrote it."},
         "i3": {"id": "i3", "text": "Nothing here."}}


def write_annotation_output(out_dir, states=STATES):
    for user, per_item in states.items():
        user_dir = os.path.join(out_dir, user)
        os.makedirs(user_dir, exist_ok=True)
        state = {
            "user_id": user,
            "instance_id_to_label_to_value": {
                iid: labels for iid, (labels, _spans) in per_item.items()},
            "instance_id_to_span_to_value": {
                iid: spans for iid, (_labels, spans) in per_item.items() if spans},
        }
        with open(os.path.join(user_dir, "user_state.json"), "w") as f:
            json.dump(state, f)


@pytest.fixture
def project():
    root = create_test_directory("pre_annotation_export")
    out_dir = os.path.join(root, "annotation_output")
    write_annotation_output(out_dir)
    config = {"annotation_schemes": SCHEMES, "task_dir": root,
              "item_properties": {"id_key": "id", "text_key": "text"}}
    annotations = load_annotations_from_output_dir(out_dir, SCHEMES, config)
    context = ExportContext(config=config, annotations=annotations, items=dict(ITEMS),
                            schemas=SCHEMES, output_dir=out_dir)
    yield root, context
    shutil.rmtree(root, ignore_errors=True)


def run(project, **options):
    root, context = project
    out = os.path.join(root, "export")
    result = export_registry.export("pre_annotation", context, out,
                                    {k: str(v) for k, v in options.items()})
    predictions = None
    if result.success:
        with open(os.path.join(out, "predictions.json")) as f:
            predictions = json.load(f)
    return result, predictions


# --------------------------------------------------------------------- majority

class TestMajority:
    def test_every_supported_type_gets_the_seeding_shape(self, project):
        result, predictions = run(project)
        assert result.success, result.errors
        assert predictions["i1"] == {
            "sentiment": "positive",                # 2 of 3
            "topics": ["news"],                     # ticked by 3; tech, sports by 1
            "quality": "4",                         # unlabelled likert: the point
            "stance": "Agree",
            "score": 7,                             # median of 3, 7, 8
            "count": 5,                             # a number, not "5.0"
            "note": "Looks fine.",
            "entities": [{"start": 0, "end": 4, "name": "ORG"},
                         {"start": 11, "end": 23, "name": "PER"}],
        }
        assert predictions["i3"] == {"sentiment": "neutral"}

    def test_ties_are_left_out_and_counted(self, project):
        result, predictions = run(project)
        # i2: alice positive, bob negative; slider 2 vs 6; one of two marked PER.
        assert "i2" not in predictions
        assert result.stats["answers_left_out"] == 3
        joined = "\n".join(result.warnings)
        assert "sentiment: 1 item(s) left out (tie)" in joined
        assert "score: 1 item(s) left out (tie (no single median))" in joined
        assert "entities: 1 item(s) left out (tie (a span marked by exactly half))" in joined

    def test_ties_first_takes_the_first_in_label_order(self, project):
        result, predictions = run(project, ties="first")
        assert result.success
        assert predictions["i2"] == {
            "sentiment": "positive",        # declared before negative
            "score": 2,                     # the lower middle value
            "entities": [{"start": 0, "end": 3, "name": "PER"}],
        }
        assert result.stats["answers_left_out"] == 0

    def test_a_scheme_nobody_answered_on_an_item_is_not_a_skip(self, project):
        result, predictions = run(project)
        # i3 has no topics, spans or numbers from anyone: nothing to seed and
        # nothing to report.
        assert set(predictions["i3"]) == {"sentiment"}
        assert not any("i3" in w for w in result.warnings)


# -------------------------------------------------------------------- consensus

class TestConsensus:
    def test_only_answers_over_the_threshold(self, project):
        result, predictions = run(project, source="consensus")
        assert result.success, result.errors
        # Defaults: agreement_threshold 0.8, min_classifiers 2. On i1 only the
        # unanimous answers pass: count 5, and every annotator's ORG span
        # (PER: 2 of 3 is undecided, so the whole span answer is left out;
        # on i2, 1 of 2).
        assert predictions["i1"] == {"count": 5}
        assert predictions["i3"] == {"sentiment": "neutral"}
        joined = "\n".join(result.warnings)
        assert "below agreement_threshold (0.8)" in joined
        assert "entities: 2 item(s) left out (no agreement_threshold (0.8) " \
               "agreement on every span)" in joined

    def test_threshold_option(self, project):
        result, predictions = run(project, source="consensus", agreement_threshold="0.6")
        assert predictions["i1"]["sentiment"] == "positive"
        assert predictions["i1"]["topics"] == ["news"]
        assert predictions["i1"]["entities"] == [
            {"start": 0, "end": 4, "name": "ORG"}, {"start": 11, "end": 23, "name": "PER"}]

    def test_min_classifiers_from_the_config_block(self, project):
        root, context = project
        context.config["consensus_aggregation"] = {"min_classifiers": 3,
                                                   "agreement_threshold": 0.6}
        result, predictions = run(project, source="consensus")
        # i3 has three annotators; i2 only two.
        assert predictions["i3"] == {"sentiment": "neutral"}
        assert "i2" not in predictions
        assert any("fewer than min_classifiers (3)" in w for w in result.warnings)

    def test_consensus_options_need_source_consensus(self, project):
        result, _ = run(project, agreement_threshold="0.6")
        assert not result.success
        assert "only applies with source=consensus" in result.errors[0]


# -------------------------------------------------------------------- annotator

class TestOneAnnotator:
    def test_copies_that_annotators_answers(self, project):
        result, predictions = run(project, source="annotator:bob")
        assert result.success, result.errors
        assert predictions["i1"] == {
            "sentiment": "positive", "topics": ["news"], "quality": "4",
            "stance": "Agree", "score": 7, "count": 5, "note": "Looks fine.",
            "entities": [{"start": 0, "end": 4, "name": "ORG"}]}
        # Bob marked no span on i2, so it carries no entities key.
        assert predictions["i2"] == {"sentiment": "negative", "score": 6}

    def test_ties_do_not_apply(self, project):
        result, predictions = run(project, source="annotator:alice")
        assert predictions["i2"]["entities"] == [{"start": 0, "end": 3, "name": "PER"}]
        assert result.stats["answers_left_out"] == 0

    def test_an_unknown_annotator_is_refused_and_the_real_ones_named(self, project):
        result, _ = run(project, source="annotator:dave")
        assert not result.success
        assert "No annotations by 'dave'" in result.errors[0]
        assert "alice, bob, carol" in result.errors[0]


# ---------------------------------------------------------------------- options

class TestOptions:
    def test_schemas_restricts(self, project):
        result, predictions = run(project, schemas="sentiment,count")
        assert predictions["i1"] == {"sentiment": "positive", "count": 5}
        # Nothing about the schemes that were not asked for.
        assert not any("pick" in w for w in result.warnings)

    def test_schemes_spelling_is_accepted(self, project):
        _, predictions = run(project, schemes="score")
        assert predictions == {"i1": {"score": 7}}

    def test_an_undeclared_scheme_is_refused(self, project):
        result, _ = run(project, schemas="sentiment,sentimnet")
        assert not result.success
        assert "sentimnet" in result.errors[0]

    def test_naming_an_unwritable_scheme_is_refused(self, project):
        result, _ = run(project, schemas="sentiment,pick")
        assert not result.success
        assert "pick (select)" in result.errors[0]

    def test_unwritable_schemes_are_reported_not_dropped_silently(self, project):
        result, predictions = run(project)
        assert result.success
        assert "pick" not in predictions["i1"]
        joined = "\n".join(result.warnings)
        assert "pick (select)" in joined
        assert "two_boxes (text with several boxes)" in joined

    @pytest.mark.parametrize("options, needle", [
        ({"source": "everyone"}, "source must be"),
        ({"source": "annotator:"}, "needs a user id"),
        ({"ties": "random"}, "ties must be skip or first"),
        ({"sauce": "majority"}, "unknown pre_annotation option(s) sauce"),
        ({"source": "consensus", "agreement_threshold": "2"}, "agreement_threshold"),
    ])
    def test_bad_options_are_refused(self, project, options, needle):
        result, _ = run(project, **options)
        assert not result.success
        assert needle in result.errors[0]

    def test_readme_and_stats_say_how_to_use_it(self, project):
        root, _ = project
        result, _ = run(project)
        readme = open(os.path.join(root, "export", "README.txt")).read()
        assert "predictions_file: data/predictions.json" in readme
        assert "sentiment: 1 item(s) left out (tie)" in readme
        assert "predictions_file" in result.stats["stage_2_config"]
        assert result.stats["items"] == 2
        assert result.stats["written.sentiment"] == 2

    def test_cannot_export_a_project_with_no_writable_scheme(self):
        context = ExportContext(config={}, annotations=[{"instance_id": "x"}], items={},
                                schemas=[{"annotation_type": "image_annotation",
                                          "name": "boxes"}], output_dir="")
        ok, reason = export_registry.get("pre_annotation").can_export(context)
        assert not ok and "radio, likert" in reason


# ------------------------------------------------------------------- round trip

class TestRoundTrip:
    """Export, load through the predictions_file loader, check the seeds."""

    def _manager(self, root, rel_path):
        from potato.quality_control import QualityControlManager
        config = {"annotation_schemes": SCHEMES,
                  "pre_annotation": {"enabled": True, "predictions_file": rel_path}}
        return QualityControlManager(config, root)

    def test_the_loader_hands_back_every_exported_value(self, project):
        root, _ = project
        _, predictions = run(project)
        manager = self._manager(root, "export/predictions.json")
        for item_id, expected in predictions.items():
            # The stage-2 item carries no predictions field of its own.
            assert manager.extract_pre_annotations(item_id, dict(ITEMS[item_id])) == expected

    def test_the_seeded_values_match_what_the_form_reads(self, project):
        from potato.flask_server import (_prelabel_names,
                                         _span_annotations_from_pre_annotations)
        root, _ = project
        run(project)
        manager = self._manager(root, "export/predictions.json")
        seeds = manager.extract_pre_annotations("i1", dict(ITEMS["i1"]))

        # radio / likert-with-labels / multiselect: the names the page checks.
        assert _prelabel_names(seeds["sentiment"]) == ["positive"]
        assert _prelabel_names(seeds["stance"]) == ["Agree"]
        assert _prelabel_names(seeds["topics"]) == ["news"]
        # slider / number: str() of the value is what goes into the input.
        assert str(seeds["score"]) == "7" and str(seeds["count"]) == "5"

        spans = _span_annotations_from_pre_annotations(
            seeds, {"annotation_schemes": SCHEMES})
        assert [(s.schema, s.name, s.start, s.end) for s in spans] == [
            ("entities", "ORG", 0, 4), ("entities", "PER", 11, 23)]
        assert [TEXT_1[s.start:s.end] for s in spans] == ["Acme", "Ada Lovelace"]

    def test_span_target_field_and_parts_survive(self, tmp_path_factory):
        root = create_test_directory("pre_annotation_export_fields")
        try:
            out_dir = os.path.join(root, "annotation_output")
            span = {"schema": "entities", "name": "PER", "title": "PER", "start": 2,
                    "end": 5, "id": "x", "target_field": "right",
                    "additional_parts": [{"start": 8, "end": 9}]}
            write_annotation_output(out_dir, {"u": {"i9": ([], [[span, "1"]])}})
            schemes = [s for s in SCHEMES if s["name"] == "entities"]
            config = {"annotation_schemes": schemes}
            context = ExportContext(
                config=config, items={},
                annotations=load_annotations_from_output_dir(out_dir, schemes, config),
                schemas=schemes, output_dir=out_dir)
            out = os.path.join(root, "export")
            assert export_registry.export("pre_annotation", context, out, {}).success
            with open(os.path.join(out, "predictions.json")) as f:
                entry = json.load(f)["i9"]["entities"][0]
            assert entry == {"start": 2, "end": 5, "name": "PER", "target_field": "right",
                             "additional_parts": [{"start": 8, "end": 9}]}

            from potato.flask_server import _span_annotations_from_pre_annotations
            [seeded] = _span_annotations_from_pre_annotations(
                {"entities": [entry]}, config)
            assert seeded.target_field == "right"
        finally:
            shutil.rmtree(root, ignore_errors=True)


# ------------------------------------------------------------ span attributes

def _claim(start, end, **attributes):
    span, value = _span("args", "claim", start, end)
    if attributes:
        span["attributes"] = attributes
    return [span, value]


@pytest.fixture
def attributed():
    """Three annotators mark the same claim; two say `for`, one `against`."""
    schemes = [{"annotation_type": "span", "name": "args", "description": "d",
                "labels": ["claim"],
                "attributes": [{"name": "stance", "type": "select",
                                "options": ["for", "against"]},
                               {"name": "hedged", "type": "bool"}]}]
    root = create_test_directory("pre_annotation_export_attrs")
    out_dir = os.path.join(root, "annotation_output")
    write_annotation_output(out_dir, {
        "alice": {"i1": ([], [_claim(0, 4, stance="for", hedged=True)])},
        "bob": {"i1": ([], [_claim(0, 4, stance="for", hedged=False)])},
        "carol": {"i1": ([], [_claim(0, 4, stance="against")])},
    })
    config = {"annotation_schemes": schemes, "task_dir": root,
              "item_properties": {"id_key": "id", "text_key": "text"}}
    annotations = load_annotations_from_output_dir(out_dir, schemes, config)
    context = ExportContext(config=config, annotations=annotations, items=dict(ITEMS),
                            schemas=schemes, output_dir=out_dir)
    yield root, context
    shutil.rmtree(root, ignore_errors=True)


class TestSpanAttributes:
    def test_the_majority_value_of_each_attribute_rides_on_the_span(self, attributed):
        result, predictions = run(attributed)
        assert result.success, result.errors
        # stance: 2 of 3 say for. hedged: one true, one false, one unset --
        # no majority, so it is left off.
        assert predictions["i1"]["args"] == [
            {"start": 0, "end": 4, "name": "claim", "attributes": {"stance": "for"}}]

    def test_consensus_needs_the_threshold(self, attributed):
        _, predictions = run(attributed, source="consensus", agreement_threshold=1.0,
                             min_classifiers=1)
        assert predictions["i1"]["args"] == [{"start": 0, "end": 4, "name": "claim"}]

    def test_one_annotator_keeps_their_values(self, attributed):
        _, predictions = run(attributed, source="annotator:carol")
        assert predictions["i1"]["args"][0]["attributes"] == {"stance": "against"}

    def test_the_stage_two_page_seeds_them(self, attributed):
        from potato.flask_server import _span_annotations_from_pre_annotations
        root, context = attributed
        _, predictions = run(attributed)
        spans = _span_annotations_from_pre_annotations(
            predictions["i1"], {"annotation_schemes": context.schemas})
        assert [s.get_attributes() for s in spans] == [{"stance": "for"}]
