"""
"Nothing to mark here" on a required marking question.

A required question answered by marks needs at least one mark (an empty
structure is not an answer), and some items have nothing to mark. A required
scheme of a marking type with no "none" control of its own offers a checkbox;
ticking it answers the question. The answer is kept outside the labels
(`instance_id_to_nothing`), because label readers (exports, agreement,
adjudication) would take an extra label for a mark or a category.
"""

import json
import re
from unittest.mock import patch

import pytest

from potato.item_state_management import Label, SpanAnnotation
from potato.phase import UserPhase
from potato.server_utils.schemas.nothing_option import (
    NOTHING_OPTION_TYPES, add_nothing_option, nothing_option_text,
    offers_nothing_option)
from potato.user_state_management import InMemoryUserState

IID = "item-1"
IMAGE = {"annotation_type": "image_annotation", "name": "boxes", "description": "Box cars",
         "tools": ["bbox"], "labels": ["car"], "required": True}
SPANS = {"annotation_type": "span", "name": "ents", "description": "Mark people",
         "labels": ["PER"], "required": True}


class TestWhenItIsOffered:
    def test_required_marking_scheme(self):
        assert nothing_option_text(IMAGE) == "Nothing to mark here"

    def test_not_when_optional(self):
        assert not offers_nothing_option({**IMAGE, "required": False})
        assert not offers_nothing_option({k: v for k, v in IMAGE.items() if k != "required"})

    def test_label_requirement_forms_count_as_required(self):
        base = {k: v for k, v in IMAGE.items() if k != "required"}
        assert offers_nothing_option({**base, "label_requirement": True})
        assert offers_nothing_option({**base, "label_requirement": {"required": True}})

    def test_not_for_other_types(self):
        for kind in ("radio", "text", "grounding_eval", "rollout_evaluation", "extractive_qa"):
            assert not offers_nothing_option({"annotation_type": kind, "name": "q",
                                              "required": True})

    def test_config_can_turn_it_off_or_reword_it(self):
        assert not offers_nothing_option({**IMAGE, "nothing_option": False})
        assert nothing_option_text({**IMAGE, "nothing_option": "No cars in view"}) \
            == "No cars in view"
        # Blank text falls back to the UI string.
        assert nothing_option_text({**IMAGE, "nothing_option": "  "}) == "Nothing to mark here"

    def test_text_is_escaped(self):
        html = add_nothing_option('<form class="annotation-form"></form>',
                                  {**IMAGE, "name": 'a"b', "nothing_option": "<b>none</b>"})
        assert "<b>none</b>" not in html and "&lt;b&gt;none&lt;/b&gt;" in html
        assert 'data-schema="a&quot;b"' in html


class TestWhereItGoes:
    def test_inside_the_root_before_trailing_scripts(self):
        html = ('<div class="annotation-form" data-schema-name="boxes"><div><div></div></div>'
                '</div><script>if (a < b) { x = "</div>"; }</script>')
        out = add_nothing_option(html, IMAGE)
        root_close = out.index("</div><script>")
        assert out.index("nothing-here-checkbox") < root_close
        assert out.endswith('x = "</div>"; }</script>')

    def test_every_eligible_type_gets_it_inside_its_form(self):
        """The real generators, through the registry."""
        from potato.server_utils.schemas.registry import schema_registry
        import subprocess
        import sys
        rendered = json.loads(subprocess.run(
            [sys.executable, "tests/helpers/render_required_schemes.py"],
            capture_output=True, text=True, check=True).stdout)
        missing = []
        for kind in sorted(NOTHING_OPTION_TYPES):
            html = rendered[kind]["html"] or ""
            name = rendered[kind]["name"]
            if f'data-schema="{name}"' not in html or "nothing-here-checkbox" not in html:
                missing.append(kind)
        assert missing == []
        others = [k for k, v in rendered.items()
                  if k not in NOTHING_OPTION_TYPES and "nothing-here-checkbox" in (v["html"] or "")]
        assert others == []


def _state():
    us = InMemoryUserState("annotator")
    us.advance_to_phase(UserPhase.ANNOTATION, None)
    return us


class TestTheStore:
    def test_set_get_clear(self):
        us = _state()
        us.set_nothing_schemas(IID, ["boxes", "", None])
        assert us.get_nothing_schemas(IID) == {"boxes"}
        us.set_nothing_schemas(IID, [])
        assert us.get_nothing_schemas(IID) == set()
        assert IID not in us.instance_id_to_nothing

    def test_it_is_an_answer_for_progress_and_the_item_side(self):
        us = _state()
        us.set_nothing_schemas(IID, ["boxes"])
        assert us.has_annotated(IID) and us.has_labeled(IID)
        assert IID in us.get_annotated_instance_ids()
        assert IID in us.get_labeled_instance_ids()

    def test_phase_page_answers_are_not_items(self):
        us = _state()
        us.set_nothing_schemas("__phase_page__:survey", ["boxes"])
        assert us.get_annotated_instance_ids() == set()

    def test_survives_save_and_load(self):
        us = _state()
        us.set_nothing_schemas(IID, ["boxes", "ents"])
        data = us.to_json()
        assert data["instance_id_to_nothing"] == {IID: ["boxes", "ents"]}
        back = InMemoryUserState.from_json_dict(json.loads(json.dumps(data)))
        assert back.get_nothing_schemas(IID) == {"boxes", "ents"}

    def test_clearing_the_item_clears_it(self):
        us = _state()
        us.set_nothing_schemas(IID, ["boxes"])
        us.clear_instance_annotations(IID)
        assert us.get_nothing_schemas(IID) == set()


def _unsatisfied(schemes, user_state):
    from potato import flask_server
    with patch.object(flask_server, "config", {"annotation_schemes": schemes}):
        return flask_server._instance_meets_required_annotation_rules(user_state, IID)


class TestTheGate:
    def test_nothing_here_answers_a_required_image(self):
        us = _state()
        assert _unsatisfied([IMAGE], us) == ["boxes"]
        us.set_nothing_schemas(IID, ["boxes"])
        assert _unsatisfied([IMAGE], us) == []

    def test_and_a_required_span(self):
        us = _state()
        us.set_nothing_schemas(IID, ["ents"])
        assert _unsatisfied([SPANS], us) == []

    def test_not_for_a_scheme_that_does_not_offer_it(self):
        """A crafted save cannot answer another question this way."""
        radio = {"annotation_type": "radio", "name": "stance", "labels": ["a", "b"],
                 "required": True}
        us = _state()
        us.set_nothing_schemas(IID, ["stance", "boxes"])
        assert _unsatisfied([radio, {**IMAGE, "nothing_option": False}], us) \
            == ["stance", "boxes"]

    def test_marks_answer_it_too(self):
        us = _state()
        us.add_label_annotation(IID, Label("boxes", "_data"),
                                json.dumps([{"type": "bbox", "x": 1, "label": "car"}]))
        us.set_nothing_schemas(IID, ["boxes"])
        assert _unsatisfied([IMAGE], us) == []

    def test_phase_page(self):
        from potato import routes
        us = InMemoryUserState("participant")
        us.advance_to_phase(UserPhase.PRESTUDY, "survey")
        with patch.object(routes, "config", {"_phase_page_schemes": {"survey": [IMAGE]}}):
            assert routes._unmet_required_labels(us) == ["boxes"]
            us.set_nothing_schemas("__phase_page__:survey", ["boxes"])
            assert routes._unmet_required_labels(us) == []


class TestTheExport:
    def test_record_lists_it_and_an_item_with_only_it_is_exported(self):
        from potato.export import cli as export_cli
        state = {"user_id": "u1", "instance_id_to_label_to_value": {},
                 "instance_id_to_span_to_value": {},
                 "instance_id_to_nothing": {"i9": ["boxes"], "__phase_page__:s": ["x"]}}
        from potato.server_utils import stored_states
        from tests.helpers.test_utils import cleanup_test_directory, create_test_directory
        out_dir = create_test_directory("nothing_option_export")
        try:
            with patch.object(stored_states, "iter_stored_states",
                              lambda *a, **k: [("u1", state)]):
                records = export_cli.load_annotations_from_output_dir(out_dir, [IMAGE])
        finally:
            cleanup_test_directory(out_dir)
        by_item = {r.get("instance_id"): r for r in records}
        assert set(by_item) == {"i9"}
        assert by_item["i9"]["_nothing_here"] == ["boxes"]


class TestCollab:
    """A team save that only ticks or unticks the box is a change; the tick is
    in the snapshot the edit log and undo work from (found by potato-skill:
    such a save returned "unchanged" and never reached the store)."""

    def _merge(self, payload, current, base=None):
        from potato.collab.state import merge_payload
        return merge_payload(payload, dict(current if base is None else base), dict(current),
                             split_key=lambda k: tuple(k.split(":", 1)),
                             is_single_select=lambda s: False,
                             is_multiselect=lambda s: False)

    def test_a_stale_page_does_not_untick_a_teammate(self):
        """Every save carries the page's full list: a page loaded before a
        teammate ticked sends [] with an unrelated edit (found by potato-skill)."""
        result = self._merge({"instance_id": IID, "annotations": {"note:::x": "hello"},
                              "nothing_schemas": []},
                             current={"N:ents": True}, base={})
        assert result.payload["nothing_schemas"] == ["ents"]
        assert result.conflicts == []

    def test_my_own_untick_goes_in(self):
        result = self._merge({"instance_id": IID, "annotations": {},
                              "nothing_schemas": []},
                             current={"N:ents": True}, base={"N:ents": True})
        assert result.payload["nothing_schemas"] == []
        assert result.changed is True

    def test_my_tick_goes_in_beside_a_teammates(self):
        result = self._merge({"instance_id": IID, "annotations": {},
                              "nothing_schemas": ["boxes"]},
                             current={"N:ents": True}, base={})
        assert result.payload["nothing_schemas"] == ["boxes", "ents"]
        assert result.changed is True

    def test_the_same_change_from_both_is_no_conflict(self):
        """Yes/no from one base: two changes always agree."""
        result = self._merge({"instance_id": IID, "annotations": {},
                              "nothing_schemas": ["ents"]},
                             current={"N:ents": True}, base={})
        assert result.payload["nothing_schemas"] == ["ents"]
        assert result.conflicts == [] and result.changed is False

    def test_a_tick_alone_is_a_change(self):
        result = self._merge({"instance_id": IID, "annotations": {},
                              "nothing_schemas": ["ents"]}, {})
        assert result.changed is True
        assert result.payload["nothing_schemas"] == ["ents"]

    def test_the_same_ticks_are_not(self):
        result = self._merge({"instance_id": IID, "annotations": {},
                              "nothing_schemas": ["ents"]}, {"N:ents": True})
        assert result.changed is False

    def test_an_untick_is(self):
        result = self._merge({"instance_id": IID, "annotations": {},
                              "nothing_schemas": []}, {"N:ents": True})
        assert result.changed is True

    def test_snapshot_and_write_back(self):
        from potato.collab.state import item_snapshot, write_values
        us = _state()
        us.set_nothing_schemas(IID, ["ents"])
        assert item_snapshot(us, IID) == {"N:ents": True}
        write_values(us, IID, {"N:ents": None, "N:boxes": True})
        assert us.get_nothing_schemas(IID) == {"boxes"}

    def test_the_edit_log_says_what_happened(self):
        from potato.collab.describe import describe_ops
        lines = describe_ops([{"key": "N:ents", "before": None, "after": True}], {})
        assert lines == ["ticked Nothing to mark here on ents"]


class TestPhasePages:
    def test_the_next_training_question_does_not_inherit_a_tick(self):
        """Every training question shares one page key."""
        us = InMemoryUserState("trainee")
        us.advance_to_phase(UserPhase.TRAINING, "training")
        us.set_nothing_schemas("__phase_page__:training", ["ents"])
        us.clear_phase_page_annotations()
        assert us.get_nothing_schemas("__phase_page__:training") == set()

    def test_a_tick_on_a_hidden_question_is_dropped(self):
        from potato import routes
        gate = {"annotation_type": "radio", "name": "has_people", "labels": ["yes", "no"]}
        people = {**SPANS, "name": "people",
                  "display_logic": {"show_when": [{"schema": "has_people",
                                                   "operator": "equals", "value": "yes"}]}}
        us = InMemoryUserState("participant")
        us.advance_to_phase(UserPhase.PRESTUDY, "survey")
        us.add_label_annotation(None, Label("has_people", "no"), "no")
        us.set_nothing_schemas("__phase_page__:survey", ["people"])
        with patch.object(routes, "config",
                          {"_phase_page_schemes": {"survey": [gate, people]}}):
            routes._drop_hidden_phase_answers(us)
        assert us.get_nothing_schemas("__phase_page__:survey") == set()


class TestSegmentQuestions:
    def test_a_required_segment_question_gets_no_box(self):
        """Its answers live in the parent's blob, where a tick would be lost."""
        from potato.server_utils.schemas.registry import schema_registry
        html, _ = schema_registry.generate({
            "annotation_type": "audio_annotation", "name": "clips",
            "description": "Segment it", "mode": "questions", "required": True,
            "segment_schemes": [{**SPANS, "name": "who"}]})
        boxes = re.findall(r'class="nothing-here-checkbox"[^>]*data-schema="([^"]*)"', html)
        assert boxes == ["clips"]


class TestTabularExport:
    def test_csv_column_and_jsonl_field(self):
        from potato.export.tabular_exporter import _flatten_annotation
        ann = {"instance_id": "i9", "user_id": "u1", "labels": {}, "spans": {},
               "_nothing_here": ["calls"]}
        row = _flatten_annotation(ann)
        assert row.get("calls.nothing_here") is True
        assert "ents.nothing_here" not in row

    def test_jsonl_field(self):
        from potato.export.base import ExportContext
        from potato.export.tabular_exporter import JSONLExporter
        from tests.helpers.test_utils import cleanup_test_directory, create_test_directory
        out_dir = create_test_directory("nothing_option_jsonl")
        try:
            ctx = ExportContext(config={}, items={}, schemas=[], output_dir=out_dir,
                                annotations=[{"instance_id": "i9", "user_id": "u1",
                                              "labels": {}, "spans": {},
                                              "_nothing_here": ["calls"]}])
            JSONLExporter().export(ctx, out_dir)
            import os
            with open(os.path.join(out_dir, "annotations.jsonl"), encoding="utf-8") as fh:
                record = json.loads(fh.readline())
        finally:
            cleanup_test_directory(out_dir)
        assert record["nothing_here"] == ["calls"]
