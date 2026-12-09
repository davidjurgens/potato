"""Conformal option sets (AI assistance wave 1, idea 3): the split-conformal
threshold, the coverage guarantee, the coverage monitor, and the service's
gates (enough unassisted answers; sets off when coverage slips)."""

import random

import pytest

from potato.ai import conformal
from potato.ai import option_sets as os_
from potato.ai.decision_endpoint import DecisionAnswer

OPTIONS = ["a", "b", "c", "d", "e"]


def _draw(rng):
    """A model distribution, and a label drawn from it: calibrated data."""
    weights = [rng.random() ** 3 for _ in OPTIONS]
    total = sum(weights)
    probs = {o: w / total for o, w in zip(OPTIONS, weights)}
    label = rng.choices(OPTIONS, weights=[probs[o] for o in OPTIONS])[0]
    return probs, label


@pytest.mark.parametrize("method", ["lac", "aps"])
def test_sets_cover_at_least_the_target_on_exchangeable_items(method):
    rng = random.Random(1)
    train = [_draw(rng) for _ in range(500)]
    test = [_draw(rng) for _ in range(4000)]
    fit = conformal.fit(train, 0.9, method)
    hits = [label in conformal.predict_set(p, fit["qhat"], method) for p, label in test]
    assert sum(hits) / len(hits) >= 0.88          # 0.9 marginally, minus sampling noise
    sizes = [len(conformal.predict_set(p, fit["qhat"], method)) for p, _ in test]
    assert 1 <= min(sizes) and max(sizes) <= len(OPTIONS) and len(set(sizes)) > 1


def test_easy_items_get_small_sets_and_hard_ones_large():
    qhat = 0.8
    assert conformal.predict_set({"a": 0.95, "b": 0.03, "c": 0.02}, qhat) == ["a"]
    assert conformal.predict_set({"a": 0.34, "b": 0.33, "c": 0.33}, qhat) == ["a", "b", "c"]


def test_the_threshold_needs_enough_items_for_the_coverage():
    assert conformal.fit_threshold([0.1] * 8, 0.9) is None      # n + 1 < 10
    assert conformal.fit_threshold([0.1 * k for k in range(1, 11)], 0.9) == pytest.approx(1.0)
    assert conformal.fit_threshold([], 0.9) is None


def test_the_monitor_turns_off_when_coverage_slips():
    assert conformal.coverage_monitor([1] * 200, 0.9)["ok"]
    assert not conformal.coverage_monitor([1, 0] * 150, 0.9)["ok"]     # 50% covered
    assert conformal.coverage_monitor([], 0.9)["ok"]


# -- the service ---------------------------------------------------------------------

SCHEME = {"name": "topic", "annotation_type": "radio", "labels": OPTIONS}


class Assist:
    def __init__(self, table):
        self.table = table

    def predict_many(self, iids, name):
        return {i: {name: DecisionAnswer(name, "a", 0.5, self.table[i])} for i in iids}

    def wait(self, iid, name, timeout=0):
        return {name: DecisionAnswer(name, "a", 0.5, self.table[iid])}


def _service(n_labels, monkeypatch, coverage=0.9):
    rng = random.Random(2)
    table, rows = {}, []
    for k in range(n_labels):
        probs, label = _draw(rng)
        table[f"i{k}"] = probs
        rows.append(("u", f"i{k}", label))
    table["new"] = {"a": 0.96, "b": 0.01, "c": 0.01, "d": 0.01, "e": 0.01}
    table["flat"] = {o: 0.2 for o in OPTIONS}
    monkeypatch.setattr("potato.ai.decision_assist.unassisted_labels", lambda c, s, n: rows)
    config = {"annotation_schemes": [SCHEME],
              "decision_assist": {"enabled": True, "option_sets": {
                  "enabled": True, "coverage": coverage, "min_coverage_labels": 100}}}
    return os_.OptionSets(config, Assist(table))


def test_sets_are_off_until_enough_unassisted_answers(monkeypatch):
    service = _service(60, monkeypatch)
    assert service.option_set(SCHEME, "new", {}) is None
    assert "need 100" in service.describe({})["topic"]["reason"]


def test_an_easy_item_gets_one_option_and_a_flat_one_gets_none(monkeypatch):
    service = _service(400, monkeypatch)
    assert service.option_set(SCHEME, "new", {}) == ["a"]
    assert service.option_set(SCHEME, "flat", {}) == []           # every option: nothing outlined


@pytest.mark.parametrize("change, message", [
    ({"coverage": 0.3}, "from 0.5 to 0.99"),
    ({"show": "always"}, "show must be"),
    ({"score": "raps"}, "score must be"),
    ({"schemes": ["nope"]}, "not an annotation scheme"),
    ({"min_options": 1}, "at least 2"),
])
def test_bad_settings_are_refused(change, message):
    config = {"annotation_schemes": [SCHEME],
              "decision_assist": {"enabled": True, "option_sets": {"enabled": True, **change}}}
    with pytest.raises(ValueError, match=message):
        os_.validate(config)


def test_only_single_choice_schemes_with_enough_options_are_eligible():
    config = {"annotation_schemes": [SCHEME, {"name": "yn", "annotation_type": "radio",
                                              "labels": ["y", "n"]},
                                     {"name": "m", "annotation_type": "multiselect",
                                      "labels": OPTIONS}],
              "decision_assist": {"option_sets": {"enabled": True}}}
    assert [s["name"] for s in os_.eligible(config)] == ["topic"]
