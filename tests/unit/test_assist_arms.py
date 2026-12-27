"""Assistance arms (AI assistance wave 1, idea 2): named arms assigned by a
salted hash, the `none` arm as the hold-out, and per-arm surfaces."""

from collections import Counter
from unittest.mock import patch

import pytest

from potato import assist_holdout as ah

ARMS = [{"name": "none", "weight": 1}, {"name": "second_look", "weight": 1,
                                         "surfaces": ["second_look"]},
        {"name": "shown", "weight": 2}]


def _config(**extra):
    return {"assist_experiment": {"salt": "study-1", "arms": ARMS, **extra}}


@pytest.fixture(autouse=True)
def no_qc_items():
    with patch.object(ah, "is_quality_control_item", lambda iid: iid == "gold-1"):
        yield


@pytest.fixture(autouse=True)
def fixed_draw_secret():
    # Without a task_dir each process draws with a random secret, so a
    # property of one draw (eight blocks not all in one arm) failed in about
    # 0.4% of runs. A fixed secret makes every draw the same on every run.
    with patch.object(ah, "study_secret", lambda config: "5" * 32):
        yield


@pytest.mark.parametrize("change, message", [
    ({"unit": "item"}, "unit must be one of"),
    ({"arms": [{"name": "none"}]}, "at least two arms"),
    ({"arms": [{"name": "a"}, {"name": "a"}]}, "unique"),
    ({"arms": [{"name": "a", "weight": 0}, {"name": "b"}]}, "weight must be positive"),
    ({"arms": [{"name": "a", "surfaces": ["telepathy"]}, {"name": "b"}]}, "unknown surfaces"),
    ({"arms": [{"name": "a", "colour": "red"}, {"name": "b"}]}, "unknown keys"),
    ({"block_size": 0}, "block_size"),
])
def test_bad_experiments_are_refused(change, message):
    config = _config()
    config["assist_experiment"].update(change)
    with pytest.raises(ValueError, match=message):
        ah.validate_experiment(config)


def test_an_experiment_and_a_holdout_fraction_cannot_both_be_set():
    config = _config()
    config["ai_support"] = {"holdout": {"fraction": 0.2}}
    with pytest.raises(ValueError, match="not both"):
        ah.validate_experiment(config)


def test_assignment_is_stable_and_follows_the_weights():
    config = _config()
    counts = Counter(ah.assigned_arm(config, f"u{u}", f"i{i}") for u in range(40) for i in range(100))
    assert set(counts) == {"none", "second_look", "shown"}
    assert abs(counts["shown"] / 4000 - 0.5) < 0.03 and abs(counts["none"] / 4000 - 0.25) < 0.03
    assert ah.assigned_arm(config, "u1", "i7") == ah.assigned_arm(config, "u1", "i7")


def test_the_salt_reshuffles():
    one, two = _config(), _config()
    two["assist_experiment"]["salt"] = "study-2"
    pairs = [(f"u{u}", f"i{i}") for u in range(10) for i in range(30)]
    assert any(ah.assigned_arm(one, *p) != ah.assigned_arm(two, *p) for p in pairs)


def test_quality_control_items_are_always_in_none():
    assert all(ah.assigned_arm(_config(), f"u{u}", "gold-1") == "none" for u in range(50))
    assert ah.is_held_out(_config(), "u1", "gold-1")


def test_an_annotator_unit_keeps_each_annotator_in_one_arm():
    config = _config(unit="annotator")
    for u in range(20):
        assert len({ah.assigned_arm(config, f"u{u}", f"i{i}") for i in range(30)}) == 1


def test_a_block_unit_changes_arm_only_at_block_boundaries():
    config = _config(unit="block", block_size=5)
    positions = {f"i{n}": n for n in range(40)}
    with patch.object(ah, "_item_position", lambda user, iid: positions[iid]):
        arms = [ah.assigned_arm(config, "u1", f"i{n}") for n in range(40)]
    for block in range(8):
        assert len(set(arms[block * 5:(block + 1) * 5])) == 1
    assert len(set(arms)) > 1


def test_the_none_arm_is_the_holdout():
    config = _config()
    for i in range(200):
        arm = ah.assigned_arm(config, "u1", f"i{i}")
        assert ah.is_held_out(config, "u1", f"i{i}") == (arm == "none")
    fraction, salt = ah.holdout_settings(config)
    assert fraction == 0.25 and salt == "study-1"
    assert not ah.qc_floor_applies({**config, "gold_standards": {"enabled": True}})


def test_surfaces_follow_the_arm():
    config = _config()
    seen = {}
    for i in range(200):
        arm = ah.assigned_arm(config, "u1", f"i{i}")
        seen[arm] = (ah.surface_on(config, "u1", f"i{i}", "second_look"),
                     ah.surface_on(config, "u1", f"i{i}", "suggestion"))
    assert seen["none"] == (False, False)
    assert seen["second_look"] == (True, False)
    assert seen["shown"] == (True, True)              # no list: every surface


def test_without_an_experiment_nothing_changes():
    assert ah.assigned_arm({}, "u1", "i1") is None
    assert ah.surface_on({}, "u1", "i1", "suggestion")
    held = {"ai_support": {"holdout": {"fraction": 1.0}}}
    assert not ah.surface_on(held, "u1", "i1", "suggestion")


def test_the_assignment_may_change_until_someone_answers(tmp_path):
    config = _config()
    config["task_dir"] = str(tmp_path)
    ah.check_experiment_record(config, answers_exist=lambda: False)
    config["assist_experiment"]["salt"] = "study-2"
    ah.check_experiment_record(config, answers_exist=lambda: False)     # nobody answered: fine
    config["assist_experiment"]["salt"] = "study-3"
    with pytest.raises(RuntimeError, match="changed after annotators started"):
        ah.check_experiment_record(config, answers_exist=lambda: True)
    config["assist_experiment"]["salt"] = "study-2"                      # put back: fine
    ah.check_experiment_record(config, answers_exist=lambda: True)
