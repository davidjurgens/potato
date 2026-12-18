"""The adjudication queue follows answers that change after it was built.

It was built once per process, on the first read, so a disagreement that arose
later (an annotator going back to an item, a fix-up round on imported codes)
never reached it without a restart. Reads now rescan a stale queue, and
``refresh=True`` rescans at once.
"""

from unittest.mock import patch

import pytest

from potato.adjudication import AdjudicationManager
from potato.item_state_management import Label
from potato.phase import UserPhase
from potato.user_state_management import InMemoryUserState
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory

SCHEMES = [{"annotation_type": "radio", "name": "stance",
            "labels": ["favor", "against"]}]


class Items:
    max_annotations_per_item = -1

    def __init__(self, ids, users):
        self.ids = ids
        self.instance_annotators = {i: set(users) for i in ids}

    def iter_items(self):
        for i in self.ids:
            yield i, object()

    def _get_annotator_cap_for_item(self, instance_id):
        return -1

    def find_item(self, instance_id):
        return object()


class Users:
    def __init__(self, states):
        self.states = states

    def get_user_state(self, user_id):
        return self.states.get(user_id)


def _answer(state, iid, label):
    for old in ("favor", "against"):
        state.remove_label_annotation(iid, Label("stance", old))
    state.add_label_annotation(iid, Label("stance", label), label)


@pytest.fixture
def study():
    out = create_test_directory("adjudication_queue_rescan")
    states = {}
    for uid in ("u1", "u2"):
        st = InMemoryUserState(uid)
        st.current_phase_and_page = (UserPhase.ANNOTATION, "annotation")
        states[uid] = st
    ids = ["agreed", "split", "split_b"]
    for iid in ids:
        _answer(states["u1"], iid, "favor")
    _answer(states["u2"], "agreed", "favor")
    _answer(states["u2"], "split", "against")
    _answer(states["u2"], "split_b", "against")
    mgr = AdjudicationManager({
        "adjudication": {"enabled": True, "adjudicator_users": ["adj"]},
        "annotation_schemes": SCHEMES, "output_annotation_dir": out})
    with patch("potato.user_state_management.get_user_state_manager",
               return_value=Users(states)), \
         patch("potato.item_state_management.get_item_state_manager",
               return_value=Items(ids, states)):
        yield mgr, states
    cleanup_test_directory(out)


def _queued(mgr, **kw):
    return {i.instance_id for i in mgr.get_queue(**kw)}


def test_a_fresh_queue_is_not_rescanned_on_every_read(study):
    mgr, states = study
    assert _queued(mgr) == {"split", "split_b"}
    _answer(states["u2"], "agreed", "against")
    assert _queued(mgr) == {"split", "split_b"}


def test_refresh_picks_up_a_new_disagreement(study):
    mgr, states = study
    assert _queued(mgr) == {"split", "split_b"}
    _answer(states["u2"], "agreed", "against")
    assert _queued(mgr, refresh=True) == {"agreed", "split", "split_b"}


def test_refresh_drops_a_dispute_that_was_settled(study):
    mgr, states = study
    assert _queued(mgr) == {"split", "split_b"}
    _answer(states["u2"], "split", "favor")
    assert _queued(mgr, refresh=True) == {"split_b"}


def test_a_stale_queue_rescans_on_read(study, monkeypatch):
    mgr, states = study
    assert _queued(mgr) == {"split", "split_b"}
    _answer(states["u2"], "agreed", "against")
    monkeypatch.setattr(mgr, "_built_at",
                        mgr._built_at - AdjudicationManager.RESCAN_SECONDS - 1)
    assert _queued(mgr) == {"agreed", "split", "split_b"}


def test_stats_follow_a_stale_queue_too(study, monkeypatch):
    mgr, states = study
    assert mgr.get_stats()["total"] == 2
    _answer(states["u2"], "agreed", "against")
    monkeypatch.setattr(mgr, "_built_at",
                        mgr._built_at - AdjudicationManager.RESCAN_SECONDS - 1)
    assert mgr.get_stats()["total"] == 3


def test_an_open_item_survives_a_rescan_after_its_annotators_agree(study):
    # Nothing marked an item open, so a rescan took away the item an
    # adjudicator was deciding the moment its annotators came to agree.
    mgr, states = study
    assert _queued(mgr) == {"split", "split_b"}
    assert mgr.open_item("split", "adj").assigned_adjudicator == "adj"
    _answer(states["u2"], "split", "favor")
    assert _queued(mgr, refresh=True) == {"split", "split_b"}
    assert mgr.get_item("split") is not None


def test_skipping_an_open_item_releases_it(study):
    mgr, states = study
    _queued(mgr)
    mgr.open_item("split", "adj")
    mgr.skip_item("split", "adj")
    _answer(states["u2"], "split", "favor")
    assert _queued(mgr, refresh=True) == {"split_b"}


def test_a_scan_that_meets_a_concurrent_save_is_made_again(study, monkeypatch):
    mgr, states = study
    real = mgr._build_queue_once
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("dictionary changed size during iteration")
        return real()

    monkeypatch.setattr(mgr, "_build_queue_once", flaky)
    assert _queued(mgr) == {"split", "split_b"}
    assert len(calls) == 2


def test_a_scan_that_keeps_failing_serves_the_last_queue(study, monkeypatch):
    mgr, states = study
    assert _queued(mgr) == {"split", "split_b"}

    def broken():
        raise RuntimeError("dictionary changed size during iteration")

    monkeypatch.setattr(mgr, "_build_queue_once", broken)
    assert _queued(mgr, refresh=True) == {"split", "split_b"}


def test_other_errors_are_not_swallowed(study, monkeypatch):
    mgr, states = study

    def broken():
        raise RuntimeError("something else")

    monkeypatch.setattr(mgr, "_build_queue_once", broken)
    with pytest.raises(RuntimeError, match="something else"):
        mgr.get_queue()


def test_opening_another_item_releases_the_first(study):
    # Assignments never expired: every item an adjudicator clicked stayed
    # pinned in the queue after its annotators agreed.
    mgr, states = study
    _queued(mgr)
    mgr.open_item("split", "adj")
    mgr.open_item("split_b", "adj")
    assert mgr.get_item("split").assigned_adjudicator is None
    _answer(states["u2"], "split", "favor")
    _answer(states["u2"], "split_b", "favor")
    assert _queued(mgr, refresh=True) == {"split_b"}


def test_another_adjudicators_open_item_is_not_released(study):
    mgr, states = study
    _queued(mgr)
    mgr.open_item("split", "adj")
    mgr.open_item("split_b", "adj_2")
    assert mgr.get_item("split").assigned_adjudicator == "adj"
