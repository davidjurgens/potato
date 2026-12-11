""""Nothing to mark here" answers in the adjudication queue.

The answer is kept apart from labels and spans (schemas/nothing_option.py).
The queue read only labels and spans, so an item every annotator answered that
way was never queued, and on a mixed item the adjudicator saw the annotator who
said "nothing" as having left the question blank.
"""

from __future__ import annotations

import json
import tempfile
from unittest.mock import patch

from potato.adjudication import AdjudicationManager, annotator_aliases, blind_item_dict
from potato.item_state_management import Label

BOX = json.dumps([{"type": "bbox", "label": "car",
                   "coordinates": {"x": 0.1, "y": 0.2, "width": 0.3, "height": 0.4}}])


class FakeUserState:
    def __init__(self, labels=None, nothing=None):
        self.instance_id_to_label_to_value = {
            "i1": {Label(schema, name): value
                   for (schema, name), value in (labels or {}).items()}}
        self.instance_id_to_span_to_value = {}
        self.instance_id_to_behavioral_data = {}
        self._nothing = {"i1": set(nothing or ())}

    def get_nothing_schemas(self, instance_id):
        return set(self._nothing.get(instance_id, ()))


class FakeUSM:
    def __init__(self, states):
        self.states = states

    def get_user_state(self, uid):
        return self.states.get(uid)


class FakeItem:
    def get_data(self):
        return {"id": "i1", "text": "t"}


class FakeISM:
    def __init__(self, annotators):
        self._items = {"i1": FakeItem()}
        self.instance_annotators = {"i1": set(annotators)}

    def iter_items(self):
        return iter(self._items.items())

    def find_item(self, iid):
        return self._items.get(iid)


def _config(show_all=False):
    return {
        "adjudication": {"enabled": True, "adjudicator_users": ["adj"],
                         "min_annotations": 2, "show_all_items": show_all,
                         "agreement_threshold": 0.75},
        "annotation_schemes": [
            {"name": "cars", "annotation_type": "image_annotation",
             "required": True, "tools": ["bbox"], "labels": ["car"]},
            {"name": "entities", "annotation_type": "span", "required": True,
             "labels": ["PER"]},
            {"name": "tone", "annotation_type": "radio", "labels": ["calm", "tense"]},
        ],
        "output_annotation_dir": tempfile.mkdtemp(),
        "item_properties": {"id_key": "id", "text_key": "text"},
    }


def _run(config, states, enqueue=False):
    usm, ism = FakeUSM(states), FakeISM(list(states))
    with patch("potato.user_state_management.get_user_state_manager", return_value=usm), \
         patch("potato.item_state_management.get_item_state_manager", return_value=ism):
        mgr = AdjudicationManager(config)
        if enqueue:
            mgr.try_enqueue_item("i1")
        else:
            mgr.build_queue()
        return mgr


class FakeSpan:
    def __init__(self, schema):
        self._schema = schema

    def get_schema(self):
        return self._schema

    def to_dict(self):
        return {"schema": self._schema, "name": "PER", "start": 0, "end": 3, "id": "s1"}


def test_span_ticks_agree_and_a_tick_against_a_span_does_not():
    # Spans have no distance, so an item with only a span scheme had no
    # score. Two ticks agree and stay out of the queue (as the item did when
    # nobody's answer was seen); a tick against a span is queued at 0.
    both = {"alice": FakeUserState(nothing=["entities"]),
            "bob": FakeUserState(nothing=["entities"])}
    mixed_bob = FakeUserState()
    mixed_bob.instance_id_to_span_to_value = {"i1": {FakeSpan("entities"): True}}
    mixed = {"alice": FakeUserState(nothing=["entities"]), "bob": mixed_bob}
    for enqueue in (False, True):
        assert "i1" not in _run(_config(), both, enqueue=enqueue).queue, enqueue
        item = _run(_config(), mixed, enqueue=enqueue).queue["i1"]
        assert item.agreement_scores["entities"] == 0.0
        assert item.nothing_here == {"alice": ["entities"]}
    shown = _run(_config(show_all=True), both).queue["i1"]
    assert shown.agreement_scores["entities"] == 1.0
    assert shown.nothing_here == {"alice": ["entities"], "bob": ["entities"]}


def test_nothing_here_against_boxes_is_disagreement():
    states = {"alice": FakeUserState(nothing=["cars"]),
              "bob": FakeUserState(labels={("cars", "_data"): BOX})}
    for enqueue in (False, True):
        mgr = _run(_config(), states, enqueue=enqueue)
        item = mgr.queue["i1"]
        assert item.agreement_scores["cars"] == 0.0
        assert item.to_dict()["nothing_here"] == {"alice": ["cars"]}


def test_two_nothing_here_answers_agree():
    states = {"alice": FakeUserState(nothing=["cars"]),
              "bob": FakeUserState(nothing=["cars"])}
    assert "i1" not in _run(_config(), states).queue
    item = _run(_config(show_all=True), states).queue["i1"]
    assert item.agreement_scores["cars"] == 1.0


def test_marks_beside_a_tick_are_the_answer():
    # The tick counts only where the annotator stored nothing for the scheme.
    states = {"alice": FakeUserState(labels={("cars", "_data"): BOX}, nothing=["cars"]),
              "bob": FakeUserState(labels={("cars", "_data"): BOX})}
    item = _run(_config(show_all=True), states).queue["i1"]
    assert item.agreement_scores["cars"] == 1.0


def test_blinding_rekeys_nothing_here():
    states = {"alice": FakeUserState(nothing=["cars"]),
              "bob": FakeUserState(labels={("cars", "_data"): BOX})}
    payload = _run(_config(), states).queue["i1"].to_dict()
    aliases = annotator_aliases("i1", ["alice", "bob"])
    blinded = blind_item_dict(payload, aliases)
    assert set(blinded["nothing_here"]) == {aliases["alice"]}
    assert "alice" not in json.dumps(blinded)


def test_a_timeline_reads_nothing_here_as_no_segments():
    config = _config(show_all=True)
    config["annotation_schemes"].append(
        {"name": "calls", "annotation_type": "audio_annotation", "required": True,
         "labels": ["call"]})
    segment = json.dumps({"segments": [{"start_time": 1, "end_time": 2, "label": "call"}]})
    mixed = {"alice": FakeUserState(nothing=["calls"]),
             "bob": FakeUserState(labels={("calls", "_data"): segment})}
    same = {"alice": FakeUserState(nothing=["calls"]),
            "bob": FakeUserState(nothing=["calls"])}
    assert _run(config, mixed).queue["i1"].agreement_scores["calls"] == 0.0
    assert _run(config, same).queue["i1"].agreement_scores["calls"] == 1.0


# --------------------------------------------------------------------------
# Deciding "Nothing to mark here"
# --------------------------------------------------------------------------

def _decision(**extra):
    from potato.adjudication import AdjudicationDecision
    return AdjudicationDecision(
        instance_id="i1", adjudicator_id="adj", timestamp="T",
        label_decisions={}, span_decisions=[], source={"entities": "adjudicator"},
        confidence="high", notes="", error_taxonomy=[], **extra)


def test_a_decision_keeps_its_nothing_here_ruling():
    from potato.adjudication import AdjudicationDecision
    stored = _decision(nothing_here=["entities"]).to_dict()
    assert stored["nothing_here"] == ["entities"]
    assert AdjudicationDecision.from_dict(stored).nothing_here == ["entities"]
    # A decision without one keeps the stored shape it had.
    assert "nothing_here" not in _decision().to_dict()
    assert AdjudicationDecision.from_dict(_decision().to_dict()).nothing_here == []


def _final(states, decision=None):
    usm, ism = FakeUSM(states), FakeISM(list(states))
    with patch("potato.user_state_management.get_user_state_manager", return_value=usm), \
         patch("potato.item_state_management.get_item_state_manager", return_value=ism):
        mgr = AdjudicationManager(_config())
        if decision is not None:
            mgr.decisions["i1"] = decision
        return {r["instance_id"]: r for r in mgr.generate_final_dataset()}["i1"]


def test_the_final_dataset_carries_the_ruling():
    states = {"alice": FakeUserState(nothing=["cars"]),
              "bob": FakeUserState(labels={("cars", "_data"): BOX})}
    row = _final(states, _decision(nothing_here=["cars"]))
    assert row["source"] == "adjudicated" and row["nothing_here"] == ["cars"]


def test_unanimity_counts_nothing_here_as_an_answer():
    # A tick against a box is a disagreement, so the item is not unanimous on
    # the strength of its other schemes; two ticks are agreement on no marks.
    mixed = {"alice": FakeUserState(labels={("tone", "calm"): True}, nothing=["cars"]),
             "bob": FakeUserState(labels={("tone", "calm"): True, ("cars", "_data"): BOX})}
    assert _final(mixed)["source"] == "unresolved"
    both = {"alice": FakeUserState(nothing=["cars"]),
            "bob": FakeUserState(nothing=["cars"])}
    row = _final(both)
    assert row["source"] == "unanimous" and row["nothing_here"] == ["cars"]
    assert row["labels"] == {}


def test_the_export_has_a_row_for_the_ruling():
    import csv
    import os
    from potato.export.adjudication_exporter import AdjudicationExporter
    from potato.export.base import ExportContext
    from tests.helpers.test_utils import cleanup_test_directory, create_test_directory
    root = create_test_directory("adjudication_nothing_export")
    try:
        os.makedirs(os.path.join(root, "adjudication"))
        with open(os.path.join(root, "adjudication", "decisions.json"), "w") as handle:
            json.dump({"decisions": [_decision(nothing_here=["entities"]).to_dict()]}, handle)
        ctx = ExportContext(config={"output_annotation_dir": root,
                                    "adjudication": {"enabled": True}},
                            annotations=[], items={},
                            schemas=[{"name": "entities"}], output_dir=root)
        out = os.path.join(root, "out")
        result = AdjudicationExporter().export(ctx, out)
        assert result.success and not result.warnings
        with open(os.path.join(out, "adjudicated.csv")) as handle:
            rows = list(csv.DictReader(handle))
        assert rows == [{"instance_id": "i1", "schema": "entities", "value": "",
                         "nothing_here": "true", "source": "adjudicator",
                         "adjudicator_id": "adj", "confidence": "high",
                         "timestamp": "T"}]
    finally:
        cleanup_test_directory(root)


def test_iaa_reads_a_bare_tick_as_no_shapes():
    # The agreement report kept an empty stored blob as "nothing here" but
    # skipped an annotator who ticked the box with no blob stored, so a box
    # against a tick left one annotator and no score.
    from potato.server_utils.iaa.dispatcher import _gather_blobs
    scheme = {"name": "cars", "annotation_type": "image_annotation"}

    class State(FakeUserState):
        def get_label_annotations(self, iid):
            return self.instance_id_to_label_to_value.get(iid, {})

    rows = _gather_blobs(["i1"], {"alice": State(nothing=["cars"]),
                                  "bob": State(labels={("cars", "_data"): BOX})},
                         "cars", scheme)
    assert rows["i1"]["alice"] == [] and len(rows["i1"]["bob"]) == 1


def _with_span(state, schema="entities"):
    state.instance_id_to_span_to_value = {"i1": {FakeSpan(schema): True}}
    return state


def test_unanimity_sees_a_span_against_a_tick():
    # Spans are kept apart from labels, so the unanimous path saw only the
    # tick and called the item unanimous on its other scheme.
    states = {"alice": _with_span(FakeUserState(labels={("tone", "calm"): True})),
              "bob": FakeUserState(labels={("tone", "calm"): True}, nothing=["entities"])}
    assert _final(states)["source"] == "unresolved"


def test_unanimity_reads_spans_beside_a_tick_as_marks():
    # Bob ticked and also marked a span: the span is his answer, so two ticks
    # are not unanimous "nothing".
    states = {"alice": FakeUserState(labels={("tone", "calm"): True}, nothing=["entities"]),
              "bob": _with_span(FakeUserState(labels={("tone", "calm"): True},
                                              nothing=["entities"]))}
    row = _final(states)
    assert row["source"] == "unresolved" and "nothing_here" not in row
    # Spans against spans stay uncompared, as before: unanimous on tone.
    both = {"alice": _with_span(FakeUserState(labels={("tone", "calm"): True})),
            "bob": _with_span(FakeUserState(labels={("tone", "calm"): True}))}
    row = _final(both)
    assert row["source"] == "unanimous" and row["labels"] == {"tone": {"calm": True}}


def test_the_similar_item_consensus_counts_ticks():
    # The consensus shown beside similar items read labels only: an item every
    # annotator ticked had none, and a tick did not count against a label.
    from potato.adjudication import AdjudicationItem, NOTHING_HERE_LABEL
    mgr = AdjudicationManager(_config())

    def item(annotations, nothing, spans=None):
        return AdjudicationItem(instance_id="i1", annotations=annotations,
                                span_annotations=spans or {}, behavioral_data={},
                                agreement_scores={}, overall_agreement=None,
                                num_annotators=3, nothing_here=nothing)

    ticks = item({}, {"a": ["entities"], "b": ["entities"]})
    assert mgr._get_consensus_label(ticks) == NOTHING_HERE_LABEL
    two_to_one = item({"c": {"cars": BOX}}, {"a": ["cars"], "b": ["cars"]})
    assert mgr._get_consensus_label(two_to_one, "cars") == NOTHING_HERE_LABEL
    # A span beside the tick is that annotator's answer, so 1 tick vs 1 span ties.
    tied = item({}, {"a": ["entities"], "b": ["entities"]},
                spans={"b": [{"schema": "entities", "name": "PER", "start": 0, "end": 3}]})
    assert mgr._get_consensus_label(tied, "entities") is None
