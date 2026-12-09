"""Informative pairs for pairwise ranking (AI assistance wave 3, idea 12)."""

import math
import random

import pytest
from unittest.mock import patch

from potato import active_pairs as ap

TRUE = {f"t{n}": n / 2.0 for n in range(12)}           # t11 best
POOL = [{"id": iid, "text": f"text of {iid}"} for iid in TRUE]
CONFIG = {"annotation_schemes": [{"name": "pref", "annotation_type": "pairwise"}],
          "active_pairs": {"scheme": "pref", "pairs_per_round": 8, "max_rounds": 8, "seed": 3}}


def judge(manager, items, rng):
    """A simulated person who follows the true scores."""
    out = []
    for item in items:
        left, right = manager.pairs[item["id"]]
        p = 1 / (1 + math.exp(-(TRUE[left] - TRUE[right])))
        out.append((left, right, 1.0) if rng.random() < p else (right, left, 1.0))
    return out


def kendall(order, truth):
    pairs = [(a, b) for i, a in enumerate(order) for b in order[i + 1:]]
    agree = sum(1 for a, b in pairs if truth[a] > truth[b])
    return (2 * agree - len(pairs)) / len(pairs)


def test_round_one_covers_every_item_and_pair_items_hold_both_texts():
    m = ap.ActivePairs(CONFIG, POOL, "id", "text")
    items = m.first_round()
    covered = {x for item in items for x in m.pairs[item["id"]]}
    assert covered == set(TRUE) and len(items) >= 6
    assert items[0]["text"] == [f"text of {m.pairs[items[0]['id']][0]}",
                                f"text of {m.pairs[items[0]['id']][1]}"]


def test_later_rounds_never_ask_a_pair_twice_and_recover_the_ranking():
    rng = random.Random(0)
    m = ap.ActivePairs(CONFIG, POOL, "id", "text")
    judgments = judge(m, m.first_round(), rng)
    seen = set()
    for _ in range(7):
        items = m.next_round(judgments)
        keys = [ap.pair_key(*m.pairs[i["id"]]) for i in items]
        assert not seen & set(keys) and len(set(keys)) == len(keys)
        seen |= set(keys)
        judgments += judge(m, items, rng)
    order = [r["id"] for r in m.ranking(judgments)]
    assert kendall(order, TRUE) > 0.6
    assert len(m.asked) < 66                    # fewer than every pair


def test_the_round_stops_at_max_rounds():
    m = ap.ActivePairs({**CONFIG, "active_pairs": {**CONFIG["active_pairs"], "max_rounds": 1}},
                       POOL, "id", "text")
    m.first_round()
    assert m.next_round([]) == [] and m.completed


def test_the_model_is_asked_in_both_orders_and_averaged():
    calls = []

    def model(a, b):
        """P(the first text wins): 0.8 for t0 shown first, 0.6 for t11 shown first."""
        calls.append((a, b))
        return 0.6 if a.endswith("t11") else 0.8

    m = ap.ActivePairs(CONFIG, POOL, "id", "text", model=model)
    # t0 first: P(t0) = 0.8. t11 first: P(t11) = 0.6, so P(t0) = 0.4. Averaged: 0.6.
    assert m._model_probability("t0", "t11") == pytest.approx(0.6)
    assert m._model_probability("t11", "t0") == pytest.approx(0.4)
    assert calls == [("text of t0", "text of t11"), ("text of t11", "text of t0")]


@pytest.mark.parametrize("calibrated", [False, True])
def test_confident_pairs_are_audited_out_only_once_calibrated(calibrated):
    sure = ap.ActivePairs({**CONFIG, "active_pairs": {**CONFIG["active_pairs"], "audit_rate": 0.0,
                                                      "random_share": 0.0}},
                          POOL, "id", "text",
                          # The alphabetically first text always wins, in both orders.
                          model=lambda a, b: 0.99 if a < b else 0.01)
    sure.first_round()
    sure.next_round([], calibrated=calibrated)
    assert (sure.audited_out > 0) is calibrated


def test_judgments_map_a_and_b_to_the_pair_in_data_order():
    m = ap.ActivePairs(CONFIG, POOL, "id", "text")
    items = m.first_round()
    pid = items[0]["id"]
    left, right = m.pairs[pid]

    class State:
        def get_annotated_instance_ids(self):
            return [pid, "not-a-pair"]

    out, judged = ap.judgments_from(m, "pref", {"u": State()},
                                    values_for=lambda s, i: {"pref": {"selection": "B"}})
    assert out == [(right, left, 1.0)] and judged == {pid}
    assert m.round_complete(judged) is (len(items) == 1)


def test_fit_bt_orders_a_chain():
    scores, variances = ap.fit_bt(["a", "b", "c"], [("a", "b", 1)] * 5 + [("b", "c", 1)] * 5)
    assert scores["a"] > scores["b"] > scores["c"]
    assert all(v > 0 for v in variances.values())


@pytest.mark.parametrize("block, match", [
    ({"scheme": "nope"}, "pairwise scheme"),
    ({"scheme": "pref", "random_share": 2}, "random_share"),
])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        ap.validate({"annotation_schemes": CONFIG["annotation_schemes"], "active_pairs": block})


def test_calibration_is_fitted_on_raw_answers_and_applied_on_read():
    m = ap.ActivePairs(CONFIG, POOL, "id", "text",
                       model=lambda a, b: 0.9 if a < b else 0.1)
    keys = [("t0", "t1"), ("t2", "t3"), ("t4", "t5"), ("t6", "t7")]
    for i, j in keys:
        m._model_probability(i, j)
    raw = dict(m.model_p)
    # People disagree with the model half the time: the fit should soften it.
    judgments = [(i, j, 1.0) for i, j in keys[:2]] + [(j, i, 1.0) for i, j in keys[2:]]
    assert not m.calibrate(judgments, minimum=10)
    assert m.calibrate(judgments, minimum=4)
    assert m.model_p == raw                                   # raw answers kept
    assert 0.5 <= m._model_probability("t0", "t1") < 0.9      # read through the fit
    m.calibrate(judgments, minimum=4)
    assert m.model_p == raw                                   # refitting does not compound


def test_two_requests_cannot_both_add_a_round():
    """potato-skill: advance() checked completion outside the lock, so two
    threads that both saw round 1 complete added rounds 2 and 3 at once."""
    import threading
    import time

    m = ap.ActivePairs(CONFIG, POOL, "id", "text")
    items = m.first_round()
    judged = {i["id"] for i in items}
    judgments = [(*m.pairs[i["id"]], 1.0) for i in items]
    slow_complete = m.round_complete

    def slow(ids):
        time.sleep(0.2)                  # widen the window between check and generate
        return slow_complete(ids)

    m.round_complete = slow
    added = []
    with patch.object(ap, "judgments_from", lambda *a, **k: (judgments, judged)):
        threads = [threading.Thread(target=lambda: added.append(len(ap.advance({}, m, {}))))
                   for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert sorted(added) == [0, 8] and m.round == 2


def test_round_one_is_rebuilt_from_what_was_stored_not_regenerated():
    first = ap.ActivePairs(CONFIG, POOL, "id", "text")
    first.first_round()
    stored = [[pid, *first.pairs[pid]] for pid in first.round_pairs[1]]
    # A different seed and round size would regenerate different pairs.
    changed = {**CONFIG, "active_pairs": {**CONFIG["active_pairs"], "seed": 99,
                                          "pairs_per_round": 3}}
    again = ap.ActivePairs(changed, list(reversed(POOL)), "id", "text")
    again.first_round(stored)
    assert again.pairs == first.pairs and again.round_pairs[1] == first.round_pairs[1]
    with pytest.raises(ValueError, match="no longer has both"):
        ap.ActivePairs(CONFIG, POOL[1:], "id", "text").first_round(stored)


def test_a_round_one_file_that_cannot_be_read_raises_rather_than_regenerating():
    """potato-skill: load_round_one swallowed ValueError, so a truncated file
    meant round 1 was silently regenerated from the seed."""
    import os
    import shutil
    from tests.helpers.test_utils import create_test_directory
    task_dir = create_test_directory("active_pairs_round_one_file")
    shutil.rmtree(os.path.join(task_dir, ".potato"), ignore_errors=True)
    config = {**CONFIG, "task_dir": task_dir}
    assert ap.load_round_one(config) is None                  # not started yet
    os.makedirs(os.path.join(task_dir, ".potato"))
    with open(ap.round_one_path(config), "w") as handle:
        handle.write('{"pairs": [["ap_r1_0001", "t0"')       # truncated
    with pytest.raises(ValueError, match="cannot be read"):
        ap.load_round_one(config)
