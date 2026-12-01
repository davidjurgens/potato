"""Per-span attributes: a value set on each span, such as a claim's stance.

The block is the `attributes:` one image shapes use (object_attributes.py).
What is span-specific, and tested here:

- storage: attributes are values on a span, not part of its identity, so
  editing one keeps ONE span. The trap is `store[span] = value`, which keeps
  the key object already there when an equal one exists, so a new key's
  attributes vanish unless they are written onto the stored key;
- every reader that copies a span keeps them (state file, adjudication,
  parquet, Hugging Face, MCP, IAA);
- config validation and the generated markup.
"""

import json

import pytest

from potato.item_state_management import SpanAnnotation
from potato.server_utils.schemas.object_attributes import (
    clean_values, normalize_attributes, scheme_definitions)
from potato.user_state_management import InMemoryUserState, UserPhase

STANCE = {"name": "stance", "type": "select", "options": ["for", "against", "neutral"],
          "labels": ["claim"], "required": True}
HEDGED = {"name": "hedged", "type": "bool"}
SCHEME = {"annotation_type": "span", "name": "evidence", "description": "Claims",
          "labels": ["claim", "evidence"], "attributes": [STANCE, HEDGED]}


def _span(attributes=None, **kw):
    args = dict(schema="evidence", name="claim", title="claim", start=4, end=20,
                id="evidence_claim_4_20")
    args.update(kw)
    return SpanAnnotation(args.pop("schema"), args.pop("name"), args.pop("title"),
                          args.pop("start"), args.pop("end"), attributes=attributes, **args)


def _user():
    user = InMemoryUserState("u")
    user.current_phase_and_page = (UserPhase.ANNOTATION, None)
    return user


class TestIdentity:
    def test_attributes_do_not_change_which_span_it_is(self):
        a = _span({"stance": "for"})
        b = _span({"stance": "against"})
        assert a == b and hash(a) == hash(b)

    def test_to_dict_carries_attributes_only_when_set(self):
        assert _span({"stance": "for"}).to_dict()["attributes"] == {"stance": "for"}
        assert "attributes" not in _span().to_dict()
        assert "attributes" not in _span({}).to_dict()

    def test_the_dict_given_is_copied(self):
        given = {"stance": "for"}
        span = _span(given)
        given["stance"] = "against"
        assert span.get_attributes() == {"stance": "for"}


class TestEditingKeepsOneSpan:
    def test_new_attributes_replace_the_stored_ones(self):
        user = _user()
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "for"})
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "against"})

        spans = user.get_span_annotations("i1")
        assert len(spans) == 1
        assert next(iter(spans)).get_attributes() == {"stance": "against"}

    def test_a_save_that_does_not_say_keeps_what_is_stored(self):
        # Older pages, the prelabel commit and the collab layer post spans
        # without the key; that must not wipe a stance set earlier.
        user = _user()
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "for"})
        user.add_span_annotation("i1", _span(), 1)
        assert next(iter(user.get_span_annotations("i1"))).get_attributes() == {"stance": "for"}

    def test_an_empty_dict_clears(self):
        user = _user()
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "for"})
        user.add_span_annotation("i1", _span(), 1, attributes={})
        assert next(iter(user.get_span_annotations("i1"))).get_attributes() == {}

    def test_the_first_save_stores_them(self):
        user = _user()
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "neutral"})
        assert next(iter(user.get_span_annotations("i1"))).get_attributes() == {"stance": "neutral"}

    def test_a_phase_page_span_is_updated_the_same_way(self):
        user = InMemoryUserState("u")
        user.current_phase_and_page = (UserPhase.TRAINING, "t1")
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "for"})
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "against"})
        store = user.phase_to_page_to_span_to_value[UserPhase.TRAINING]["t1"]
        assert len(store) == 1
        assert next(iter(store)).get_attributes() == {"stance": "against"}


class TestStateFileRoundTrip:
    def test_attributes_survive_save_and_reload(self):
        user = _user()
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "against", "hedged": True})
        restored = InMemoryUserState.from_json_dict(json.loads(json.dumps(user.to_json())))
        span = next(iter(restored.get_span_annotations("i1")))
        assert span.get_attributes() == {"stance": "against", "hedged": True}
        assert span.get_id() == "evidence_claim_4_20"

    def test_a_span_stored_before_attributes_existed_still_loads(self):
        old = {"user_id": "u",
               "instance_id_to_span_to_value": {"i1": [[
                   {"schema": "evidence", "name": "claim", "title": "claim",
                    "start": 4, "end": 20, "id": "old"}, 1]]}}
        restored = InMemoryUserState.from_json_dict(old)
        span = next(iter(restored.get_span_annotations("i1")))
        assert span.get_attributes() == {}
        assert "attributes" not in span.to_dict()


class TestCleanValues:
    DEFS = normalize_attributes([STANCE, HEDGED, {"name": "strength", "type": "number",
                                                  "min": 0, "max": 1}],
                                ["claim", "evidence"], "evidence")

    def test_values_that_fit_are_kept(self):
        cleaned, problems = clean_values(self.DEFS, "claim",
                                         {"stance": "for", "hedged": False, "strength": 0.5})
        assert cleaned == {"stance": "for", "hedged": False, "strength": 0.5}
        assert problems == []

    def test_each_misfit_is_named_and_dropped(self):
        cleaned, problems = clean_values(self.DEFS, "evidence", {
            "stance": "for",            # applies to claim only
            "mood": "x",                # not declared
            "hedged": "yes",            # not a bool
            "strength": 3,              # out of range
        })
        assert cleaned == {}
        text = " ".join(problems)
        for part in ("stance", "mood", "hedged", "strength"):
            assert part in text, text

    def test_an_option_not_listed_is_refused(self):
        cleaned, problems = clean_values(self.DEFS, "claim", {"stance": "maybe"})
        assert cleaned == {} and "maybe" in problems[0]

    def test_blank_means_unset(self):
        cleaned, problems = clean_values(self.DEFS, "claim", {"stance": "", "hedged": None})
        assert cleaned == {} and problems == []

    def test_not_an_object(self):
        assert clean_values(self.DEFS, "claim", ["for"])[1]

    def test_scheme_definitions_of_a_scheme_without_any(self):
        assert scheme_definitions({"name": "x", "labels": ["a"]}) == []
        assert [d["name"] for d in scheme_definitions(SCHEME)] == ["stance", "hedged"]


class TestConfigValidation:
    def _validate(self, scheme):
        from potato.server_utils.config_module import validate_single_annotation_scheme
        validate_single_annotation_scheme(scheme, "annotation_schemes[0]")

    def test_a_valid_block_is_accepted(self):
        self._validate(dict(SCHEME))

    def test_an_attribute_scoped_to_a_label_the_scheme_lacks_is_refused(self):
        from potato.server_utils.config_module import ConfigValidationError
        bad = dict(SCHEME, attributes=[dict(STANCE, labels=["premise"])])
        with pytest.raises(ConfigValidationError, match="premise"):
            self._validate(bad)

    def test_a_misspelled_key_is_refused(self):
        from potato.server_utils.config_module import ConfigValidationError
        bad = dict(SCHEME, attributes=[{"name": "stance", "type": "select",
                                        "option": ["for"]}])
        with pytest.raises(ConfigValidationError, match="option"):
            self._validate(bad)


class TestGeneratedMarkup:
    def test_the_form_carries_the_definitions_and_the_panel(self):
        from html import unescape
        import re
        from potato.server_utils.schemas.registry import schema_registry

        html, _ = schema_registry.generate(dict(SCHEME))
        raw = re.search(r'data-span-attributes="([^"]*)"', html).group(1)
        defs = json.loads(unescape(raw))
        assert [d["name"] for d in defs] == ["stance", "hedged"]
        assert defs[0]["labels"] == ["claim"]
        assert 'id="attributes-evidence"' in html
        # A required attribute joins the form's required check.
        assert 'id="attribute-requirement-evidence"' in html

    def test_a_scheme_without_attributes_has_neither(self):
        from potato.server_utils.schemas.registry import schema_registry
        scheme = {k: v for k, v in SCHEME.items() if k != "attributes"}
        html, _ = schema_registry.generate(scheme)
        assert "data-span-attributes" not in html
        assert "object-attribute-panel" not in html

    def test_the_page_loads_the_span_attribute_script(self):
        from potato.flask_server import FRONTEND_ASSET_MARKERS
        from potato.server_utils.schemas.registry import schema_registry

        html, _ = schema_registry.generate(dict(SCHEME))
        assert any(m in html for m in FRONTEND_ASSET_MARKERS["span_attributes"])
        plain, _ = schema_registry.generate(
            {k: v for k, v in SCHEME.items() if k != "attributes"})
        assert not any(m in plain for m in FRONTEND_ASSET_MARKERS["span_attributes"])


class TestReaders:
    def test_adjudication_keeps_attributes_parts_and_entity_links(self):
        from potato.adjudication import AdjudicationManager

        span = _span({"stance": "for"}, additional_parts=[{"start": 30, "end": 34}],
                     kb_id="Q42", kb_source="wikidata", kb_label="Douglas Adams")
        mgr = AdjudicationManager.__new__(AdjudicationManager)
        out = AdjudicationManager._serialize_spans(mgr, {span: 1})[0]
        assert out["attributes"] == {"stance": "for"}
        assert out["additional_parts"] == [{"start": 30, "end": 34}]
        assert (out["kb_id"], out["kb_source"], out["kb_label"]) == (
            "Q42", "wikidata", "Douglas Adams")
        assert out["target_field"] is None

    def test_huggingface_rows_carry_the_label_and_attributes(self):
        from potato.export.huggingface_exporter import HuggingFaceExporter

        rows = HuggingFaceExporter()._build_span_rows([{
            "instance_id": "i1", "user_id": "u",
            "spans": {"evidence": [
                {"name": "claim", "start": 0, "end": 4, "attributes": {"stance": "for"}},
                {"name": "evidence", "start": 5, "end": 9}]}}])
        assert [r["label"] for r in rows] == ["claim", "evidence"]
        assert json.loads(rows[0]["attributes"]) == {"stance": "for"}
        assert rows[1]["attributes"] == ""


class TestAgreement:
    def test_stance_agreement_over_matched_spans(self):
        from potato.server_utils.iaa.attribute_agreement import span_attribute_report

        def s(start, end, stance, label="claim"):
            return _span({"stance": stance} if stance else None,
                         name=label, start=start, end=end, id=f"{start}")

        rows = {
            "i1": {"a": [s(0, 20, "for"), s(30, 50, "against")],
                   "b": [s(2, 20, "for"), s(30, 48, "for")]},
            "i2": {"a": [s(0, 10, "neutral")],
                   "b": [s(0, 10, "neutral"),
                         s(60, 70, "against")]},         # only b marked it
        }
        report = span_attribute_report(SCHEME, rows)
        stance = report["stance"]
        assert stance["n_objects"] == 3          # three spans both marked
        assert stance["percent_agreement"] == pytest.approx(2 / 3)
        assert stance["level"] == "nominal"

    def test_spans_in_different_fields_are_not_matched(self):
        from potato.server_utils.iaa.attribute_agreement import span_attribute_report

        rows = {"i1": {"a": [_span({"stance": "for"}, target_field="head")],
                       "b": [_span({"stance": "against"}, target_field="body")]}}
        assert span_attribute_report(SCHEME, rows)["stance"]["n_objects"] == 0

    def test_the_dispatcher_reports_it_for_a_span_scheme(self, monkeypatch):
        from potato.server_utils.iaa import dispatcher

        rows = {"i1": {"a": [_span({"stance": "for"})], "b": [_span({"stance": "for"})]}}
        monkeypatch.setattr(dispatcher, "_gather_spans", lambda *a, **k: rows)
        monkeypatch.setattr(dispatcher, "_aggregate_span", lambda *a, **k: {"n_items": 1})

        class Ism:
            instance_annotators = {"i1": {"a", "b"}}

            def find_item(self, iid):
                return None

            def _get_annotator_cap_for_item(self, iid):
                return 2

        schema_report, _ = dispatcher._schema_reports(["i1"], {}, [SCHEME], Ism())
        stance = schema_report["evidence"]["metrics"]["attributes"]["stance"]
        assert stance["n_objects"] == 1
        assert stance["percent_agreement"] == 1.0


class TestMcp:
    SCHEMES = {"evidence": SCHEME}

    def test_a_span_with_attributes_comes_through(self):
        from potato.mcp_server.answer_shapes import spans_to_payload

        out = spans_to_payload(self.SCHEMES, [
            {"label": "claim", "start": 0, "end": 3, "attributes": {"stance": "for"}}],
            "Ada Lovelace")
        assert out[0]["attributes"] == {"stance": "for"}

    def test_a_span_without_attributes_sends_no_key(self):
        # No key means "keep what is stored" on the server.
        from potato.mcp_server.answer_shapes import spans_to_payload
        out = spans_to_payload(self.SCHEMES, [{"label": "claim", "start": 0, "end": 3}], "Ada")
        assert "attributes" not in out[0]

    def test_bad_attributes_are_refused_with_every_reason(self):
        from potato.mcp_server.answer_shapes import AnswerError, spans_to_payload

        with pytest.raises(AnswerError) as e:
            spans_to_payload(self.SCHEMES, [
                {"label": "claim", "start": 0, "end": 3, "attributes": {"stance": "maybe"}},
                {"label": "evidence", "start": 4, "end": 6, "attributes": {"stance": "for"}},
            ], "Ada Lovelace")
        message = str(e.value)
        assert "spans[0].attributes.stance" in message and "maybe" in message
        assert "spans[1].attributes.stance" in message and "claim" in message

    def test_the_task_spec_describes_them(self):
        from potato.mcp_server.answer_shapes import scheme_spec

        answer = scheme_spec(SCHEME)["answer"]
        assert [d["name"] for d in answer["attributes"]] == ["stance", "hedged"]
        assert answer["example"][0] == {"label": "claim", "start": 0, "end": 5,
                                        "attributes": {"stance": "for"}}

    def test_reading_answers_back_returns_them(self, monkeypatch):
        from potato.mcp_server import live_handlers

        user = _user()
        user.add_span_annotation("i1", _span(), 1, attributes={"stance": "against"})

        class Usm:
            def get_user_state(self, name):
                return user

        monkeypatch.setattr(live_handlers, "_usm", lambda: Usm())
        monkeypatch.setattr(live_handlers, "_schemes", lambda: self.SCHEMES)
        spans = live_handlers._answers_of("u", "i1")["spans"]
        assert spans == [{"schema": "evidence", "label": "claim", "start": 4, "end": 20,
                          "attributes": {"stance": "against"}}]
