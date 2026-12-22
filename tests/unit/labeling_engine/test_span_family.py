"""
The span family: text spans scored against people as the NER literature
scores them, in the engine, the validation report and the agreement report.

A span matches only where both sides marked the same characters with the
same label, on the same display field. The loss is one minus the exact span
F1 of the pair, so at tolerance 0 an item is right when the model marked
exactly the person's spans; a person who saved the item with nothing marked
answered "no spans".
"""

import json
import shutil
from types import SimpleNamespace

import pytest

from potato.item_state_management import SpanAnnotation
from potato.labeling_engine.families import Span, family_for, span_matches
from potato.labeling_engine.schemes import SchemeSpec

NER = {"annotation_type": "span", "name": "ner", "description": "d", "labels": ["PER", "LOC"]}


def fam(scheme=NER, tolerance=None):
    return family_for(SchemeSpec.from_scheme(scheme), tolerance)


def sa(start, end, label, schema="ner", **kw):
    return SpanAnnotation(schema, label, label, start, end, **kw)


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------

def test_span_schemes_get_the_span_family():
    assert isinstance(fam(), Span) and fam().kind == "span"
    # Types that keep their spans in a blob of their own are not read here.
    assert fam({**NER, "annotation_type": "error_span"}).kind != "span"


def test_a_person_s_spans_read_from_the_span_store_shape():
    stored = [sa(10, 15, "LOC"), sa(0, 5, "PER", attributes={"stance": "for"})]
    assert fam().human_value(stored) == [{"start": 0, "end": 5, "label": "PER"},
                                         {"start": 10, "end": 15, "label": "LOC"}]
    # The export record's dict shape reads the same.
    as_dicts = [s.to_dict() for s in stored]
    assert fam().human_value(as_dicts) == fam().human_value(stored)
    assert fam().human_value([]) == []
    assert fam().human_value(None) is None


@pytest.mark.parametrize("payload", [
    [{"start": 0, "end": 5, "label": "PER"}],
    [{"start_char": 0, "end_char": 5, "label": "PER"}],              # spaCy
    [{"start": 0, "end": 5, "entity_group": "PER", "score": 0.9}],   # HF pipeline
    {"spans": [{"start": 0, "end": 5, "name": "PER"}]},
    {"entities": [{"start": 0.0, "end": "5", "label": "PER"}]},
    {"start": 0, "end": 5, "label": "PER"},
    json.dumps([{"start": 0, "end": 5, "label": "PER"}]),
])
def test_prediction_shapes(payload):
    assert fam().from_payload(payload).value == [{"start": 0, "end": 5, "label": "PER"}]


def test_each_span_keeps_its_own_score_and_the_item_takes_the_lowest():
    p = fam().from_payload([{"start": 9, "end": 12, "label": "LOC", "score": 0.4},
                            {"start": 0, "end": 5, "label": "PER", "score": 0.9}])
    assert [s["start"] for s in p.value] == [0, 9]
    assert p.object_confidences == [0.9, 0.4] and p.confidence == 0.4


def test_no_spans_is_an_answer_with_the_payload_s_confidence():
    p = fam().from_payload({"spans": [], "confidence": 0.7})
    assert p.value == [] and p.confidence == 0.7


@pytest.mark.parametrize("bad", [
    [{"start": "x", "end": 5, "label": "PER"}],
    [{"start": 5, "end": 5, "label": "PER"}],        # empty
    [{"start": -1, "end": 5, "label": "PER"}],
    [{"start": 0, "end": 5}],                        # no label
    [{"start": 0.5, "end": 5, "label": "PER"}],
    [{"start": 0, "end": 5, "label": "PER"}, {"start": 0, "end": "?", "label": "LOC"}],
    "not json", 3,
])
def test_an_unreadable_span_makes_the_prediction_unreadable(bad):
    # Dropping the bad span would score the model on spans it did not give.
    assert fam().from_payload(bad).value is None


def test_coerce_maps_label_case_and_refuses_labels_outside_the_scheme():
    f = fam()
    value, why = f.coerce([{"start": 0, "end": 5, "label": "per"}])
    assert value == [{"start": 0, "end": 5, "label": "PER"}] and why is None
    value, why = f.coerce([{"start": 0, "end": 5, "label": "ORG"}])
    assert value is None and "ORG" in why


# --------------------------------------------------------------------------
# Loss
# --------------------------------------------------------------------------

def test_loss_is_one_minus_exact_span_f1():
    f = fam()
    gold = [{"start": 0, "end": 5, "label": "PER"}, {"start": 10, "end": 15, "label": "LOC"}]
    assert f.loss(gold, gold) == 0.0 and f.correct(gold, gold)
    # One of two found, nothing extra: P 1, R .5, F1 2/3.
    assert f.loss(gold[:1], gold) == pytest.approx(1 / 3)
    # A boundary off by one is a miss and a false alarm.
    assert f.loss([{"start": 0, "end": 4, "label": "PER"}], gold[:1]) == 1.0
    # The right characters with the wrong label are wrong.
    assert f.loss([{"start": 0, "end": 5, "label": "LOC"}], gold[:1]) == 1.0


def test_both_empty_agree_and_one_empty_does_not():
    f = fam()
    assert f.loss([], []) == 0.0 and f.correct([], [])
    assert f.loss([], [{"start": 0, "end": 5, "label": "PER"}]) == 1.0


def test_the_display_field_and_further_parts_are_part_of_the_span():
    f = fam()
    a = f.human_value([sa(0, 5, "PER", target_field="premise")])
    b = f.human_value([sa(0, 5, "PER", target_field="hypothesis")])
    assert f.loss(a, b) == 1.0
    c = f.human_value([sa(0, 3, "LOC", additional_parts=[{"start": 10, "end": 14}])])
    d = f.human_value([sa(0, 3, "LOC")])
    assert f.loss(c, d) == 1.0 and f.loss(c, c) == 0.0


def test_a_tolerance_gives_partial_credit():
    f = fam(tolerance=0.5)
    gold = [{"start": 0, "end": 5, "label": "PER"}, {"start": 10, "end": 15, "label": "LOC"}]
    assert f.correct(gold[:1], gold)            # F1 2/3


def test_overlap_matching_is_one_to_one_and_label_bound():
    pred = [{"start": 0, "end": 10, "label": "PER"}]
    gold = [{"start": 0, "end": 4, "label": "PER"}, {"start": 5, "end": 10, "label": "PER"}]
    assert span_matches(pred, gold) == 0
    assert span_matches(pred, gold, overlap=True) == 1
    assert span_matches([{"start": 0, "end": 4, "label": "LOC"}], gold, overlap=True) == 0


def test_the_page_shape_reads_back_as_the_same_spans():
    f = fam()
    value = f.human_value([sa(0, 5, "PER", target_field="t"),
                           sa(6, 8, "LOC", additional_parts=[{"start": 20, "end": 22}])])
    page = f.to_page(value)
    assert page[0]["target_field"] == "t" and page[1]["additional_parts"] == [{"start": 20, "end": 22}]
    assert f.human_value(page) == value


# --------------------------------------------------------------------------
# People's spans
# --------------------------------------------------------------------------

class SpanUser:
    def __init__(self, spans=None, saved=(), labels=None, uid="u", nothing=None):
        self.user_id = uid
        self.spans = spans or {}
        self.nothing = nothing or {}
        self.saved = set(saved) | set(self.spans) | set(labels or {}) | set(self.nothing)
        self.labels = labels or {}

    def get_nothing_schemas(self, iid):
        return set(self.nothing.get(iid) or ())

    def get_span_annotations(self, iid):
        return {s: True for s in self.spans.get(iid, [])}

    def has_annotated(self, iid):
        return iid in self.saved

    def get_annotated_instance_ids(self):
        return set(self.saved)

    def get_label_annotations(self, iid):
        return self.labels.get(iid) or {}

    def get_presentation_order(self, iid):
        return {}


def test_span_answers_reads_one_scheme():
    from potato.server_utils.annotation_values import span_answers
    u = SpanUser({"i1": [sa(0, 5, "PER"), sa(0, 2, "X", schema="other")]})
    assert [s.name for s in span_answers(u, "i1", ["ner"])["ner"]] == ["PER"]
    assert span_answers(u, "i3", ["ner"]) == {}


def test_no_spans_is_an_answer_only_when_the_person_said_so():
    """potato-skill: on a page with a radio too, saving the radio recorded
    ner: [], charging a model that marked a span with an error."""
    from potato.server_utils.annotation_values import span_answers
    radio_only = SpanUser(labels={"i1": {"s": {"a": True}}})
    assert span_answers(radio_only, "i1", ["ner"]) == {}
    ticked = SpanUser(nothing={"i1": {"ner"}}, labels={"i1": {"s": {"a": True}}})
    assert span_answers(ticked, "i1", ["ner"]) == {"ner": []}
    # The only question on the page: saving the item answers it.
    saved = SpanUser(saved={"i1"})
    assert span_answers(saved, "i1", ["ner"], only_question=True) == {"ner": []}
    assert span_answers(saved, "i1", ["ner"]) == {}


class FakeEngine:
    def __init__(self, schemes):
        self._schemes = [SchemeSpec.from_scheme(s) for s in schemes]
        self.human, self.adjudicated = [], []

    def schemes(self):
        return self._schemes

    def family(self, scheme):
        return family_for(scheme)

    def record_human_label(self, iid, scheme, value, uid):
        self.human.append((iid, scheme, value, uid))

    def record_adjudication(self, iid, scheme, value, uid):
        self.adjudicated.append((iid, scheme, value, uid))


@pytest.fixture
def engine(monkeypatch):
    from potato.labeling_engine.integration import hooks
    eng = FakeEngine([NER, {"annotation_type": "radio", "name": "s", "labels": ["a", "b"]}])
    monkeypatch.setattr(hooks, "_ENGINE", eng)
    monkeypatch.setattr(hooks, "is_quality_control_item", lambda iid: False)
    return eng


def test_the_engine_records_a_person_s_spans_on_save(engine):
    """Before the span family the engine read only the label store, so a
    span scheme's people never reached it."""
    from potato.labeling_engine.integration import hooks
    hooks.on_human_save(SpanUser({"i1": [sa(0, 5, "PER")]}, uid="p1"), "i1")
    hooks.on_human_save(SpanUser(nothing={"i2": {"ner"}}, uid="p2"), "i2")
    hooks.on_human_save(SpanUser(labels={"i3": {"s": {"a": True}}}, uid="p3"), "i3")
    assert engine.human == [("i1", "ner", [{"start": 0, "end": 5, "label": "PER"}], "p1"),
                            ("i2", "ner", [], "p2"), ("i3", "s", "a", "p3")]


def test_adjudicated_spans_settle_the_item(engine):
    from potato.labeling_engine.integration import hooks
    decision = SimpleNamespace(instance_id="i1", adjudicator_id="adj", label_decisions={},
                               span_decisions=[{"schema": "ner", "name": "LOC",
                                                "start": 3, "end": 7}])
    hooks.on_adjudication(decision)
    assert engine.adjudicated == [("i1", "ner", [{"start": 3, "end": 7, "label": "LOC"}], "adj")]


def test_adjudicated_spans_with_a_label_the_scheme_lacks_are_not_recorded(engine, caplog):
    """potato-skill: label "BOGUS" was stored as the settled answer."""
    from potato.labeling_engine.integration import hooks
    decision = SimpleNamespace(instance_id="i1", adjudicator_id="adj", label_decisions={},
                               span_decisions=[{"schema": "ner", "name": "BOGUS",
                                                "start": 3, "end": 7}])
    hooks.on_adjudication(decision)
    assert engine.adjudicated == [] and "BOGUS" in caplog.text


# --------------------------------------------------------------------------
# The engine's static source on a span scheme
# --------------------------------------------------------------------------

def test_a_static_source_predicts_spans_and_refuses_unknown_labels():
    from potato.labeling_engine.config import parse_engine_config
    from potato.labeling_engine.items import ItemView
    from potato.labeling_engine.runtime import Runner
    from potato.labeling_engine.sources import build_source
    from potato.labeling_engine.store import EngineStore
    from potato.persistence import clear_db_cache
    from tests.helpers.test_utils import create_test_directory
    root = create_test_directory("span_family_static")
    clear_db_cache()
    try:
        app = {"annotation_schemes": [NER], "task_dir": root, "annotation_task_name": "spans",
               "labeling_engine": {"enabled": True, "sources": [
                   {"id": "ner_model", "kind": "static", "field": "predictions"}],
                   "cascade": ["ner_model"]}}
        eng = parse_engine_config(app)
        views = [ItemView("i1", "Ada in Paris", data={"predictions": {"ner": [
                     {"start": 0, "end": 3, "label": "per", "score": 0.8}]}}),
                 ItemView("i2", "Bob", data={"predictions": {"ner": [
                     {"start": 0, "end": 3, "label": "ORG"}]}})]
        run = Runner(EngineStore(root), app, eng).predict(
            build_source(eng.source("ner_model"), app, eng), SchemeSpec.from_scheme(NER), views)
        assert run.status != "failed", run.message
        got = EngineStore(root).current_predictions("ner", run.source_version_id)
        assert got["i1"].value == [{"start": 0, "end": 3, "label": "PER"}]
        # The engine's way with any answer outside the scheme.
        assert got["i2"].status == "error" and "ORG" in got["i2"].reasoning
    finally:
        clear_db_cache()
        shutil.rmtree(root, ignore_errors=True)


# --------------------------------------------------------------------------
# The agreement report (iaa/span.py)
# --------------------------------------------------------------------------

def test_iaa_spans_on_different_fields_do_not_agree():
    """Offsets are into each field's own text. Read as (start, end, label)
    alone, two people who marked characters 0-5 of different fields scored
    F1 1.0 and gamma 1.0."""
    from potato.server_utils.iaa import span
    a = [sa(0, 5, "PER", target_field="premise")]
    b = [sa(0, 5, "PER", target_field="hypothesis")]
    assert span.pairwise_span_f1({"u1": a, "u2": b}, partial=False) == 0.0
    assert span.pairwise_span_f1({"u1": a, "u2": b}, partial=True) == 0.0
    assert span.gamma({"u1": a, "u2": b}, length=40) < 1.0
    same = [sa(0, 5, "PER", target_field="premise")]
    assert span.pairwise_span_f1({"u1": a, "u2": same}, partial=False) == 1.0


# --------------------------------------------------------------------------
# Review fixes (potato-skill, 3b)
# --------------------------------------------------------------------------

def test_a_span_with_no_field_is_on_the_scheme_s_target_field():
    """The page stores the scheme's target_field on every span; a model gives
    none. Read as different fields, the model was wrong on every item."""
    f = fam({**NER, "target_field": "text"})
    person = f.human_value([sa(0, 5, "PER", target_field="text")])
    model = f.from_payload([{"start": 0, "end": 5, "label": "PER"}])
    assert f.loss(model.value, person) == 0.0
    assert f.to_page(model.value)[0]["target_field"] == "text"
    # Another field is still another field.
    other = f.human_value([sa(0, 5, "PER", target_field="title")])
    assert f.loss(model.value, other) == 1.0


def test_numpy_offsets_and_scores_are_read():
    np = pytest.importorskip("numpy")
    p = fam().from_payload([{"entity_group": "PER", "score": np.float32(0.99),
                             "start": np.int64(0), "end": np.int64(5)}])
    assert p.value == [{"start": 0, "end": 5, "label": "PER"}]
    assert p.confidence == pytest.approx(0.99)
    from potato.labeling_engine.families import _conf
    assert _conf(np.float64(0.25)) == 0.25


def test_token_tags_from_an_unaggregated_pipeline_merge_into_spans():
    tokens = [{"entity": "B-PER", "start": 0, "end": 3, "score": 0.9},
              {"entity": "I-PER", "start": 4, "end": 9, "score": 0.7},
              {"entity": "B-LOC", "start": 13, "end": 18, "score": 0.8},
              {"entity": "B-LOC", "start": 19, "end": 22, "score": 0.6}]
    p = fam().from_payload(tokens)
    assert p.value == [{"start": 0, "end": 9, "label": "PER"},
                       {"start": 13, "end": 18, "label": "LOC"},
                       {"start": 19, "end": 22, "label": "LOC"}]
    assert p.object_confidences == [0.7, 0.8, 0.6]
    # A scheme whose own labels look tagged is left alone.
    tagged = fam({**NER, "labels": ["B-PER", "I-PER"]})
    assert len(tagged.from_payload(tokens[:2]).value) == 2


def test_spacy_label_underscore_is_read():
    p = fam().from_payload([{"start_char": 0, "end_char": 5, "label_": "PER"}])
    assert p.value == [{"start": 0, "end": 5, "label": "PER"}]


def test_an_unreadable_prediction_names_the_span():
    p = fam().from_payload([{"start": 0, "end": 5, "label": "PER"}, {"start": 9, "label": "LOC"}])
    assert p.value is None and "span 2 of 2" in p.problem and "LOC" in p.problem


def test_outside_tokens_close_a_span_and_are_not_spans():
    """potato-skill: one "O" token left every label raw and the item unresolved."""
    tokens = [{"entity": "B-PER", "start": 0, "end": 4}, {"entity": "O", "start": 5, "end": 6},
              {"entity": "I-PER", "start": 7, "end": 10}, {"entity": "I-PER", "start": 11, "end": 13}]
    assert fam().from_payload(tokens).value == [{"start": 0, "end": 4, "label": "PER"},
                                                {"start": 7, "end": 13, "label": "PER"}]


def test_a_schema_less_adjudicated_span_is_logged_once(engine, caplog):
    from potato.labeling_engine.integration import hooks
    engine._schemes.append(SchemeSpec.from_scheme({**NER, "name": "ner2"}))
    decision = SimpleNamespace(instance_id="i1", adjudicator_id="adj", label_decisions={},
                               span_decisions=[{"name": "PER", "start": 0, "end": 3}])
    hooks.on_adjudication(decision)
    assert engine.adjudicated == [] and caplog.text.count("name no scheme") == 1


def test_a_tagger_that_found_nothing_predicts_no_spans():
    """potato-skill: all-O output read as one span labelled "O", refused."""
    p = fam().from_payload([{"entity": "O", "start": 0, "end": 1, "score": 0.9},
                            {"entity": "O", "start": 2, "end": 5, "score": 0.8}])
    assert p.value == [] and fam().coerce(p.value) == ([], None)
    assert fam().coerce([{"entity": "O", "start": 0, "end": 1}]) == ([], None)
