"""An outside model's pick (MONAI Label's active-learning strategy) is served
first under assignment_strategy: active_learning, but only when it is an item
the user may be given; otherwise, and on any error, the normal order stands."""

import threading

import pytest

import potato.item_state_management as ism_module
from potato.item_state_management import (
    init_item_state_manager,
    register_assignment_exclusion,
    register_assignment_preference,
    unregister_assignment_exclusion,
    unregister_assignment_preference,
)
from potato.user_state_management import InMemoryUserState

ITEM_IDS = [f"v{i}" for i in range(1, 7)]


class Provider:
    def __init__(self, picks=None, error=None):
        self.picks = picks or []
        self.error = error
        self.calls = []
        self.lock_free = []

    def __call__(self, username):
        self.calls.append(username)
        # The assignment lock must not be held while a server is asked.
        lock = ism_module.ITEM_STATE_MANAGER._lock
        seen = []
        probe = threading.Thread(target=lambda: seen.append(
            lock.acquire(blocking=False) and (lock.release() or True)))
        probe.start()
        probe.join()
        self.lock_free.append(seen[0])
        if self.error:
            raise self.error
        return list(self.picks)


@pytest.fixture(autouse=True)
def _clean():
    yield
    for provider in list(ism_module._assignment_preference_providers):
        unregister_assignment_preference(provider)
    ism_module.ITEM_STATE_MANAGER = None


def _manager(strategy="active_learning"):
    ism_module.ITEM_STATE_MANAGER = None
    ism = init_item_state_manager({"assignment_strategy": strategy,
                                   "max_annotations_per_item": -1})
    ism.add_items({iid: {"id": iid, "text": iid} for iid in ITEM_IDS})
    return ism


def _first_assignment(ism, user="u", max_assignments=1):
    state = InMemoryUserState(user, max_assignments=max_assignments)
    ism.assign_instances_to_user(state)
    return list(state.instance_id_ordering)


def test_the_models_pick_is_served_first_and_asked_outside_the_lock():
    provider = Provider(["v5"])
    register_assignment_preference(provider)
    ism = _manager()
    assert _first_assignment(ism) == ["v5"]
    assert provider.calls == ["u"] and provider.lock_free == [True]


def test_without_a_pick_the_order_is_unchanged():
    register_assignment_preference(Provider([]))
    assert _first_assignment(_manager()) == ["v1"]


@pytest.mark.parametrize("pick", ["nope", "v2"])
def test_a_pick_the_user_may_not_have_is_ignored(pick):
    """An id not in the study, or one this user already holds."""
    register_assignment_preference(Provider([pick]))
    ism = _manager()
    state = InMemoryUserState("u", max_assignments=2)
    state.assign_instance(ism.get_item("v2"))
    ism.assign_instances_to_user(state)
    assert list(state.instance_id_ordering) == ["v2", "v1"]


def test_an_excluded_item_is_not_served_even_when_picked():
    register_assignment_preference(Provider(["v3"]))
    register_assignment_exclusion(lambda user: {"v3"})
    try:
        assert _first_assignment(_manager()) == ["v1"]
    finally:
        for provider in list(ism_module._assignment_exclusion_providers):
            unregister_assignment_exclusion(provider)


def test_a_failing_provider_falls_back_to_the_normal_order():
    register_assignment_preference(Provider(error=RuntimeError("server down")))
    assert _first_assignment(_manager()) == ["v1"]


def test_other_strategies_never_ask():
    provider = Provider(["v5"])
    register_assignment_preference(provider)
    assert _first_assignment(_manager("fixed_order")) == ["v1"]
    assert provider.calls == []


def test_a_user_with_nothing_left_to_do_is_not_asked_about():
    """No query is spent on a user the pass would send away anyway."""
    provider = Provider(["v5"])
    register_assignment_preference(provider)
    ism = _manager()
    state = InMemoryUserState("u", max_assignments=0)
    ism.assign_instances_to_user(state)
    assert provider.calls == [] and not state.instance_id_ordering
