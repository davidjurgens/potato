"""
ItemStateManager.set_default_annotator_cap puts back items retired at the old
per-item cap when the cap rises, and only those.

Items leave ``remaining_instance_ids`` three ways: ``register_annotator``
retires a saturated item and records it in ``completed_instance_ids``; the
assignment strategies retire a complete item lazily without recording it;
and the curation duplicate exclusion removes an item for a reason that has
nothing to do with the cap. Only the first two may come back.
"""

import pytest


@pytest.fixture
def ism(tmp_path):
    from potato.server_utils.config_module import config
    import potato.item_state_management as ism_mod

    saved_config = dict(config)
    saved_ism = ism_mod.ITEM_STATE_MANAGER
    config.update({
        "task_dir": str(tmp_path),
        "output_annotation_dir": str(tmp_path),
        "num_annotators_per_item": 1,
        "item_properties": {"id_key": "id", "text_key": "text"},
        "annotation_schemes": [
            {"annotation_type": "radio", "name": "q", "description": "q",
             "labels": ["a", "b"]},
        ],
    })
    config.pop("max_annotations_per_item", None)
    ism_mod.ITEM_STATE_MANAGER = None
    manager = ism_mod.init_item_state_manager(config)
    manager.add_items({f"i{n}": {"id": f"i{n}", "text": f"t{n}"} for n in range(5)})
    try:
        yield manager
    finally:
        ism_mod.ITEM_STATE_MANAGER = saved_ism
        config.clear()
        config.update(saved_config)


def test_register_annotator_retirement_is_undone(ism):
    ism.register_annotator("i0", "u1")
    assert "i0" not in ism.remaining_instance_ids
    assert "i0" in ism.completed_instance_ids

    assert ism.set_default_annotator_cap(2) == ["i0"]
    assert "i0" in ism.remaining_instance_ids
    assert "i0" not in ism.completed_instance_ids
    assert ism.max_annotations_per_item == 2


def test_lazy_retirement_is_undone(ism):
    # A strategy removed a complete item without recording it.
    ism.instance_annotators["i1"].add("u1")
    ism.remaining_instance_ids.remove("i1")
    assert ism.set_default_annotator_cap(3) == ["i1"]
    assert "i1" in ism.remaining_instance_ids


def test_unlimited_reopens_every_retired_item(ism):
    ism.register_annotator("i0", "u1")
    ism.register_annotator("i2", "u1")
    assert sorted(ism.set_default_annotator_cap(-1)) == ["i0", "i2"]


def test_an_item_still_full_at_the_new_cap_stays_retired(ism):
    for user in ("u1", "u2"):
        ism.instance_annotators["i0"].add(user)
    ism.register_annotator("i0", "u3")
    assert ism.set_default_annotator_cap(3) == []
    assert "i0" not in ism.remaining_instance_ids


def test_an_item_with_its_own_cap_is_unaffected(ism):
    ism.find_item("i3").add_metadata("required_annotations", 1)
    ism.register_annotator("i3", "u1")
    assert ism.set_default_annotator_cap(5) == []
    assert "i3" not in ism.remaining_instance_ids


def test_an_item_excluded_for_another_reason_stays_out(ism):
    # The curation duplicate exclusion: below the cap, removed anyway.
    ism.remaining_instance_ids.remove("i4")
    assert ism.set_default_annotator_cap(4) == []
    assert "i4" not in ism.remaining_instance_ids


def test_lowering_the_cap_reopens_nothing(ism):
    ism.set_default_annotator_cap(3)
    ism.register_annotator("i0", "u1")
    ism.register_annotator("i0", "u2")
    ism.register_annotator("i0", "u3")
    assert ism.set_default_annotator_cap(2) == []
    assert ism.max_annotations_per_item == 2
    assert "i0" not in ism.remaining_instance_ids


def test_no_duplicates_in_the_queue(ism):
    ism.register_annotator("i0", "u1")
    ism.set_default_annotator_cap(2)
    ism.set_default_annotator_cap(4)
    assert list(ism.remaining_instance_ids).count("i0") == 1


class TestExcludedDuplicatesStayOut:
    """Curation's duplicate exclusion removed an item from the queue and left
    no record, so a raised cap, a reorder or a reclaim put it straight back."""

    def test_an_excluded_item_at_the_old_cap_is_not_reopened(self, ism):
        ism.register_annotator("i0", "u1")
        ism.exclude_from_queue(["i0"])
        assert ism.set_default_annotator_cap(2) == []
        assert "i0" not in ism.remaining_instance_ids

    def test_a_reorder_does_not_bring_it_back(self, ism):
        ism.exclude_from_queue(["i1"])
        ism.reorder_instances(["i4", "i3", "i2", "i1", "i0"])
        assert "i1" not in ism.remaining_instance_ids

    def test_exclusion_reports_only_what_was_queued(self, ism):
        assert ism.exclude_from_queue(["i2", "nope"]) == ["i2"]
        assert ism.exclude_from_queue(["i2"]) == []


def test_reopened_items_go_back_at_their_study_position(ism):
    # fixed_order walks the queue front to back, so a reopened item appended
    # at the end would be served after every item that comes later in the
    # study.
    ism.register_annotator("i1", "u1")
    ism.register_annotator("i3", "u1")
    assert list(ism.remaining_instance_ids) == ["i0", "i2", "i4"]
    assert ism.set_default_annotator_cap(2) == ["i1", "i3"]
    assert list(ism.remaining_instance_ids) == ["i0", "i1", "i2", "i3", "i4"]


def test_the_queued_items_keep_their_order(ism):
    # A queue already out of study order (active learning, a reclaim that
    # appended) is not resorted; each reopened item goes right after the
    # last queued item that precedes it in the study.
    ism.register_annotator("i1", "u1")
    ism.remaining_instance_ids.clear()
    ism.remaining_instance_ids.extend(["i4", "i0", "i2", "i3"])
    ism.set_default_annotator_cap(2)
    assert list(ism.remaining_instance_ids) == ["i4", "i0", "i1", "i2", "i3"]


def test_an_excluded_item_at_the_old_cap_stays_out(ism):
    ism.register_annotator("i2", "u1")
    ism.exclude_from_queue(["i2"])
    assert ism.set_default_annotator_cap(3) == []
    assert "i2" not in ism.remaining_instance_ids
