"""
Span-overlap co-occurrence, and the denominators the admin Codes tab needs
for percentages.

``mode="overlap"`` pairs two span codes when ONE annotator's spans of each
overlap on the same field. Spans that only touch, sit on different fields,
or come from different annotators are not paired.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from potato.item_state_management import SpanAnnotation


class _State:
    def __init__(self, spans_by_item=None, all_anns=None):
        self._spans = spans_by_item or {}
        self._all = all_anns or {}

    def get_span_annotations(self, instance_id):
        return {s: s.name for s in self._spans.get(instance_id, [])}

    def get_all_annotations(self):
        return self._all


class _Item:
    def __init__(self, iid, data=None):
        self._id, self.data = iid, data or {}

    def get_id(self):
        return self._id


def _span(name, start, end, field=None, schema="codes"):
    return SpanAnnotation(schema, name, name, start, end, target_field=field)


@pytest.fixture
def dash():
    from potato.admin import AdminDashboard
    d = AdminDashboard()
    d.check_admin_access = lambda: True
    return d


def _patched(items, states):
    ism = SimpleNamespace(items=lambda: items)
    usm = SimpleNamespace(get_user_state=lambda u: states.get(u))
    return [patch("potato.admin.get_item_state_manager", lambda: ism),
            patch("potato.admin.get_user_state_manager", lambda: usm),
            patch("potato.admin.get_users", lambda: list(states))]


def _run(dash, items, states, **kw):
    ps = _patched(items, states)
    for p in ps:
        p.start()
    try:
        return dash.get_code_cooccurrence_matrix(**kw)
    finally:
        for p in ps:
            p.stop()


def _pairs(result):
    return {(p["code_a"], p["code_b"]): p["count"] for p in result["pairs"]}


def test_overlapping_spans_pair_up(dash):
    states = {"u1": _State({"i1": [_span("A", 0, 10), _span("B", 5, 15),
                                   _span("C", 20, 25)]})}
    r = _run(dash, [_Item("i1")], states, mode="overlap")
    assert r["mode"] == "overlap"
    assert _pairs(r) == {("codes::A", "codes::B"): 1}
    assert r["code_counts"] == {"codes::A": 1, "codes::B": 1, "codes::C": 1}


def test_touching_spans_do_not_overlap(dash):
    states = {"u1": _State({"i1": [_span("A", 0, 5), _span("B", 5, 9)]})}
    assert _pairs(_run(dash, [_Item("i1")], states, mode="overlap")) == {}


def test_spans_on_different_fields_do_not_overlap(dash):
    states = {"u1": _State({"i1": [_span("A", 0, 10, "q"), _span("B", 0, 10, "a")]})}
    assert _pairs(_run(dash, [_Item("i1")], states, mode="overlap")) == {}


def test_different_annotators_are_not_paired(dash):
    states = {"u1": _State({"i1": [_span("A", 0, 10)]}),
              "u2": _State({"i1": [_span("B", 0, 10)]})}
    assert _pairs(_run(dash, [_Item("i1")], states, mode="overlap")) == {}


def test_a_pair_counts_once_per_item(dash):
    states = {"u1": _State({"i1": [_span("A", 0, 10), _span("B", 5, 15),
                                   _span("A", 30, 40), _span("B", 35, 45)],
                            "i2": [_span("A", 0, 10), _span("B", 2, 3)]}),
              "u2": _State({"i1": [_span("A", 0, 10), _span("B", 5, 15)]})}
    r = _run(dash, [_Item("i1"), _Item("i2")], states, mode="overlap")
    assert _pairs(r) == {("codes::A", "codes::B"): 2}
    assert r["code_counts"]["codes::A"] == 2


def test_overlap_respects_schema_filter(dash):
    states = {"u1": _State({"i1": [_span("A", 0, 10), _span("B", 5, 15, schema="other")]})}
    r = _run(dash, [_Item("i1")], states, mode="overlap", schema_filter="codes")
    assert r["codes"] == ["codes::A"]


def test_unknown_mode_is_refused(dash):
    r = _run(dash, [_Item("i1")], {"u1": _State()}, mode="nearby")
    assert isinstance(r, tuple) and r[1] == 400


def test_item_mode_reports_code_counts(dash):
    states = {"u1": _State(all_anns={
        "i1": {"labels": {"themes": {"x": 1, "y": 1}}},
        "i2": {"labels": {"themes": {"x": 1}}},
    })}
    r = _run(dash, [_Item("i1"), _Item("i2")], states)
    assert r["mode"] == "item"
    assert r["code_counts"] == {"themes::x": 2, "themes::y": 1}


def test_crosstab_reports_value_and_code_totals(dash):
    items = [_Item("i1", {"site": "A"}), _Item("i2", {"site": "A"}),
             _Item("i3", {"site": "B"})]
    states = {"u1": _State(all_anns={
        "i1": {"labels": {"themes": {"x": 1}}},
        "i3": {"labels": {"themes": {"x": 1}}},
    })}
    ps = _patched(items, states)
    for p in ps:
        p.start()
    try:
        r = dash.get_code_crosstab("site")
    finally:
        for p in ps:
            p.stop()
    assert r["value_totals"] == {"A": 2, "B": 1}
    assert r["code_totals"] == {"themes::x": 2}


def test_a_span_naming_the_text_field_is_on_the_main_text(dash):
    """target_field == text_key is the same text as no target_field; the
    agreement code folds them, and overlap mode did not, so these two
    overlapping spans were never paired."""
    states = {"u1": _State({"i1": [_span("A", 0, 5, "text"), _span("B", 0, 5)]})}
    with patch("potato.admin.config", {"item_properties": {"text_key": "text"},
                                       "annotation_schemes": []}):
        r = _run(dash, [_Item("i1")], states, mode="overlap")
    assert _pairs(r) == {("codes::A", "codes::B"): 1}
