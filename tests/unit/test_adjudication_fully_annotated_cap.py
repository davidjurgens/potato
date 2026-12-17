"""`require_fully_annotated` reads the item's own cap, in both queue writers.

build_queue used the study-wide cap and try_enqueue_item skipped the test, so
an item an overlap sample capped below the study-wide number was auto-routed
and then dropped by the next rebuild, which now removes items that stopped
qualifying.
"""

import pytest

from potato.adjudication import AdjudicationManager
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


class FakeItems:
    max_annotations_per_item = 5

    def __init__(self, caps):
        self.caps = caps

    def _get_annotator_cap_for_item(self, instance_id):
        return self.caps.get(instance_id, self.max_annotations_per_item)


@pytest.fixture
def manager():
    out = create_test_directory("adjudication_fully_annotated_cap")
    yield AdjudicationManager({
        "adjudication": {"enabled": True, "adjudicator_users": ["adj"],
                         "require_fully_annotated": True},
        "annotation_schemes": [], "output_annotation_dir": out})
    cleanup_test_directory(out)


def test_an_item_at_its_own_cap_is_full(manager):
    items = FakeItems({"overlap_1": 2})
    assert manager._fully_annotated(items, "overlap_1", {"u1", "u2"})


def test_an_item_below_the_study_cap_is_not(manager):
    items = FakeItems({})
    assert not manager._fully_annotated(items, "plain", {"u1", "u2"})


def test_an_unlimited_cap_never_holds_an_item_back(manager):
    items = FakeItems({"open": -1})
    assert manager._fully_annotated(items, "open", {"u1"})
