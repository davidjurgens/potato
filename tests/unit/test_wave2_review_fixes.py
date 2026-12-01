"""
Fixes from the review of the span-attribute, ranking top_k and pre_annotation
work, at the unit level. The /updateinstance behaviour is covered in
tests/server (test_span_attributes_server, test_multi_span_api,
test_selection_caps_and_top_k_server).
"""

import json

import pytest

from potato.collab import state as collab
from potato.item_state_management import SpanAnnotation
from potato.phase import UserPhase
from potato.server_utils.prelabel_values import prelabel_values
from potato.server_utils.schemas.object_attributes import (
    MAX_TEXT_LENGTH, clean_values, missing_required, normalize_attributes)
from potato.server_utils.selection_caps import ranking_problem
from potato.user_state_management import InMemoryUserState


def _state(user, attributes):
    us = InMemoryUserState(user)
    us.current_phase_and_page = (UserPhase.ANNOTATION, "p")
    us.add_span_annotation("d1", SpanAnnotation(
        "arg", "claim", "claim", 0, 15, id="arg_claim_0_15",
        attributes=attributes), "claim")
    return us


# -- collab: attributes are part of a span's answer --------------------------

def _merge(base, attributes):
    payload = {"instance_id": "d1", "annotations": {}, "span_annotations": [
        {"schema": "arg", "name": "claim", "title": "claim", "start": 0, "end": 15,
         "id": "arg_claim_0_15", "value": "claim",
         **({} if attributes is ... else {"attributes": attributes})}]}
    return collab.merge_payload(json.loads(json.dumps(payload)), base, base,
                                split_key=lambda k: k.split(":::"),
                                is_single_select=lambda s: False,
                                is_multiselect=lambda s: False)


def test_an_attribute_only_edit_survives_the_collab_merge():
    base = collab.item_snapshot(_state("a", {"stance": "for"}), "d1")
    result = _merge(base, {"stance": "against"})
    assert result.changed
    assert result.payload["span_annotations"][0]["attributes"] == {"stance": "against"}


@pytest.mark.parametrize("attributes", [..., None, {"stance": "for"}])
def test_resending_the_stored_attributes_or_none_is_no_change(attributes):
    base = collab.item_snapshot(_state("a", {"stance": "for"}), "d1")
    result = _merge(base, attributes)
    assert not result.changed
    assert result.payload["span_annotations"] == []


def test_members_who_differ_only_in_stance_disagree():
    answers = {"a": collab.item_snapshot(_state("a", {"stance": "for"}), "d1"),
               "b": collab.item_snapshot(_state("b", {"stance": "against"}), "d1")}
    result = collab.compare_answers(answers)
    assert result["agreement"] == 0.0
    same = {"a": answers["a"],
            "b": collab.item_snapshot(_state("b", {"stance": "for"}), "d1")}
    assert collab.compare_answers(same)["agreement"] == 1.0


# -- to_dict copies attributes ------------------------------------------------

def test_a_serialized_span_does_not_share_its_attribute_lists():
    span = SpanAnnotation("arg", "claim", "claim", 0, 15, id="i",
                          attributes={"tags": ["a"]})
    span.to_dict()["attributes"]["tags"].append("changed")
    assert span.get_attributes() == {"tags": ["a"]}


# -- attribute validation -----------------------------------------------------

DEFS = normalize_attributes([
    {"name": "kind", "type": "select", "options": ["claim", "evidence"], "required": True},
    {"name": "source", "type": "text", "required": True,
     "show_if": {"attribute": "kind", "equals": "evidence"}},
    {"name": "note", "type": "text"},
], ["claim"], "arg")


def test_a_value_show_if_hides_is_not_stored():
    cleaned, problems = clean_values(DEFS, "claim", {"kind": "claim", "source": "x"})
    assert cleaned == {"kind": "claim"}
    assert any("hidden" in p for p in problems)
    cleaned, problems = clean_values(DEFS, "claim", {"kind": "evidence", "source": "x"})
    assert cleaned == {"kind": "evidence", "source": "x"} and problems == []


@pytest.mark.parametrize("value", [{"a": 1}, ["a"], "x" * (MAX_TEXT_LENGTH + 1)])
def test_a_text_attribute_takes_text_of_bounded_length(value):
    cleaned, problems = clean_values(DEFS, "claim", {"note": value})
    assert cleaned == {} and problems


def test_required_follows_show_if_like_the_page():
    assert missing_required(DEFS, "claim", {}) == ["kind"]
    assert missing_required(DEFS, "claim", {"kind": "claim"}) == []
    assert missing_required(DEFS, "claim", {"kind": "evidence"}) == ["source"]
    assert missing_required(DEFS, "claim", {"kind": "evidence", "source": "s"}) == []


# -- ranking orders -----------------------------------------------------------

RANKING = {"annotation_type": "ranking", "name": "r", "labels": list("ABCDEFG"),
           "top_k": 3, "allow_ties": True}


@pytest.mark.parametrize("order", ["Z,Y,X", "A,A,A", "A,B,C,D,E,F,G", "C,,A,",
                                   "A,B=C,D", "=A"])
def test_orders_the_page_cannot_build_are_refused(order):
    assert ranking_problem(RANKING, order)


@pytest.mark.parametrize("order", ["", "C", "C,A", "B,D=A", "A=B=C"])
def test_partial_and_tied_orders_within_top_k_are_accepted(order):
    assert ranking_problem(RANKING, order) is None


def test_a_label_with_a_comma_stays_whole_and_ties_need_allow_ties():
    scheme = {"annotation_type": "ranking", "name": "r",
              "labels": ["Paris, France", "Rome"]}
    assert ranking_problem(scheme, "Paris, France,Rome") is None
    assert "ties" in ranking_problem(scheme, "Rome=Paris, France")


def test_a_prediction_longer_than_top_k_is_cut_unless_the_cut_splits_a_tie():
    scheme = dict(RANKING, top_k=2)
    assert prelabel_values(scheme, "A,B,C,D,E") == {"rank_order": "A,B"}
    assert prelabel_values(scheme, "A,B=C,D,E") is None
    assert prelabel_values(scheme, "A=B,C,D,E,F,G") == {"rank_order": "A=B"}


# -- MCP: a written span needs its required attributes -------------------------

def test_an_mcp_span_without_a_required_attribute_is_reported(monkeypatch):
    from potato.mcp_server import live_handlers
    scheme = {"annotation_type": "span", "name": "arg", "labels": ["claim"],
              "attributes": [{"name": "stance", "type": "select",
                              "options": ["for", "against"], "required": True}]}
    monkeypatch.setattr(live_handlers, "_schemes", lambda: {"arg": scheme})
    span = {"schema": "arg", "name": "claim", "start": 0, "end": 15, "value": 1}
    stored_for = {SpanAnnotation("arg", "claim", "claim", 0, 15, id="i",
                                 attributes={"stance": "for"}): 1}

    problems = live_handlers._spans_missing_attributes([span], {})
    assert problems and "stance" in problems[0]
    # Sent without attributes, the stored ones count.
    assert live_handlers._spans_missing_attributes([span], stored_for) == []
    assert live_handlers._spans_missing_attributes(
        [dict(span, attributes={"stance": "against"})], {}) == []
    # A delete needs nothing.
    assert live_handlers._spans_missing_attributes(
        [dict(span, value=None)], {}) == []


# -- a predicted span's attributes are checked like a save ---------------------

def test_predicted_span_attributes_keep_only_values_the_scheme_has():
    from potato.flask_server import _span_annotations_from_pre_annotations
    config = {"annotation_schemes": [{
        "annotation_type": "span", "name": "arg", "labels": ["claim"],
        "attributes": [{"name": "stance", "type": "select",
                        "options": ["for", "against"]},
                       {"name": "note", "type": "text"}]}]}
    spans = _span_annotations_from_pre_annotations({"arg": [
        {"name": "claim", "start": 0, "end": 5,
         "attributes": {"stance": "maybe", "note": "hedged", "mood": "x"}},
        {"name": "claim", "start": 6, "end": 9, "attributes": {"stance": "nope"}},
    ]}, config)
    assert [s.get_attributes() for s in spans] == [{"note": "hedged"}, {}]


# -- PDF region anchors ------------------------------------------------------

def _region(span_id, page, bbox):
    return SpanAnnotation("pdf", "Figure", "Figure", 0, 0, id=span_id,
                          target_field="doc",
                          format_coords={"format": "pdf", "anchor_kind": "region",
                                         "page": page, "bbox": bbox,
                                         "start": 0, "end": 0})


def test_two_region_anchors_with_one_label_are_both_kept():
    """Every region anchor sits at offsets 0-0, so the second box with a
    label replaced the first, wherever it was."""
    us = InMemoryUserState("u")
    us.current_phase_and_page = (UserPhase.ANNOTATION, "p")
    us.add_span_annotation("d", _region("r1", 1, [0.1, 0.1, 0.2, 0.2]), "Figure")
    us.add_span_annotation("d", _region("r2", 2, [0.1, 0.1, 0.2, 0.2]), "Figure")
    us.add_span_annotation("d", _region("r3", 2, [0.5, 0.5, 0.2, 0.2]), "Figure")
    assert sorted(k.get_id() for k in us.get_span_annotations("d")) == ["r1", "r2", "r3"]


def test_a_moved_region_is_still_the_same_span():
    us = InMemoryUserState("u")
    us.current_phase_and_page = (UserPhase.ANNOTATION, "p")
    us.add_span_annotation("d", _region("r1", 1, [0.1, 0.1, 0.2, 0.2]), "Figure")
    us.add_span_annotation("d", _region("r1", 1, [0.4, 0.4, 0.2, 0.2]), "Figure")
    spans = list(us.get_span_annotations("d"))
    assert len(spans) == 1


def test_text_spans_still_ignore_the_id():
    a = SpanAnnotation("s", "X", "X", 0, 4, id="old_id")
    b = SpanAnnotation("s", "X", "X", 0, 4, id="new_id")
    assert a == b and hash(a) == hash(b)
