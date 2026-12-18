"""/admin/iaa scores items that reached their per-item cap. With no cap set
(the default when num_annotators_per_item is absent), no item ever reaches
one, so the page showed zero overlap items and null coefficients with no
reason given. The report now counts those items, and the page and the MCP
agreement tool say that the cap is what is missing."""

from potato.server_utils.iaa import dispatcher
from tests.unit.test_iaa_dispatcher_gathering import FakeISM, FakeUserState, FakeUSM

SCHEME = {"name": "call", "annotation_type": "radio", "description": "?",
          "labels": ["yes", "no"]}
PER_USER = {
    "alice": {"i1": {("call", "yes"): True}, "i2": {("call", "no"): True}},
    "bob": {"i1": {("call", "yes"): True}, "i2": {("call", "no"): True}},
}


class _ISM(FakeISM):
    def __init__(self, cap, iids=("i1", "i2"), annotators=("alice", "bob")):
        super().__init__(list(iids), list(annotators))
        self._cap = cap

    def _get_annotator_cap_for_item(self, iid):
        return self._cap


def _report(cap, annotators=("alice", "bob")):
    states = {u: FakeUserState(PER_USER[u]) for u in annotators}
    return dispatcher.compute_overlap_iaa(
        _ISM(cap, annotators=annotators), FakeUSM(states),
        {"annotation_schemes": [SCHEME]})


def test_uncapped_items_with_two_annotators_are_counted():
    report = _report(-1)
    assert report["n_overlap_items"] == 0
    assert report["n_items_uncapped"] == 2


def test_a_zero_cap_is_unlimited_too():
    assert _report(0)["n_items_uncapped"] == 2


def test_one_annotator_is_not_counted():
    assert _report(-1, annotators=("alice",))["n_items_uncapped"] == 0


def test_capped_items_are_scored_not_counted():
    report = _report(2)
    assert report["n_overlap_items"] == 2
    assert report["n_items_uncapped"] == 0


def test_the_admin_page_says_why(monkeypatch):
    import os
    from jinja2 import Environment, FileSystemLoader
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env = Environment(loader=FileSystemLoader(os.path.join(here, "potato", "templates")))
    # Render only the meta paragraph's logic: the full page needs the app.
    source = env.loader.get_source(env, "admin/iaa.html")[0]
    start = source.index('<p class="iaa-meta">')
    end = source.index("</p>", start) + 4
    html = env.from_string(source[start:end]).render(
        report={"n_overlap_items": 0, "n_items_below_cap": 0, "n_items_uncapped": 3},
        ui_lang={})
    assert "3 items have more than one annotator" in html
    assert "num_annotators_per_item" in html


def test_the_mcp_hint_names_the_cap(monkeypatch):
    from potato.mcp_server import live_handlers
    monkeypatch.setattr(live_handlers, "_ism", lambda: None)
    monkeypatch.setattr(live_handlers, "_usm", lambda: None)
    monkeypatch.setattr(live_handlers, "task_config", lambda: {})
    monkeypatch.setattr(dispatcher, "compute_overlap_iaa", lambda *a, **k: {
        "schemas": {}, "n_overlap_items": 0, "n_items_below_cap": 0,
        "n_items_uncapped": 4})
    out = live_handlers.get_agreement(None, {})
    assert out["n_items_uncapped"] == 4
    assert "num_annotators_per_item" in out["hint"]
