"""
Per-code agreement arithmetic (potato.codebook.agreement).

The module counts on intervals rather than characters. These tests expand
the same coverage character by character and score it with independent
references: sklearn's Cohen's kappa per coder pair (averaged over pairs), and a direct
coincidence-matrix Krippendorff's alpha written here. A hand-worked
example pins both numbers to values computed on paper.
"""

import random
from itertools import combinations

import pytest
from sklearn.metrics import cohen_kappa_score

from potato.codebook.agreement import _merge, _pieces, _Tally


def _score(length, coverage):
    tally = _Tally()
    merged = {c: _merge(v) for c, v in coverage.items()}
    for left, right, state in _pieces(length, merged):
        tally.add(right - left, state)
    return tally.stats()


def _vectors(length, coverage):
    out = {}
    for coder, intervals in coverage.items():
        v = [0] * length
        for start, end in intervals:
            for i in range(max(0, start), min(length, end)):
                v[i] = 1
        out[coder] = v
    return out


def _alpha_reference(length, coverage):
    """Krippendorff's alpha, nominal, from the coincidence matrix, one unit
    per character, every coder coding every unit."""
    vec = _vectors(length, coverage)
    coders = list(vec)
    m = len(coders)
    o = {(0, 0): 0.0, (0, 1): 0.0, (1, 0): 0.0, (1, 1): 0.0}
    for i in range(length):
        values = [vec[c][i] for c in coders]
        for x in range(m):
            for y in range(m):
                if x != y:
                    o[(values[x], values[y])] += 1 / (m - 1)
    n0 = o[(0, 0)] + o[(0, 1)]
    n1 = o[(1, 0)] + o[(1, 1)]
    n = n0 + n1
    d_o = (o[(0, 1)] + o[(1, 0)]) / n
    d_e = 2 * n0 * n1 / (n * (n - 1))
    return 1 - d_o / d_e


def _mean_pairwise_kappa_reference(length, coverage):
    """Light's kappa: sklearn's Cohen's kappa per pair, averaged over the
    pairs where it is defined."""
    vec = _vectors(length, coverage)
    values = []
    for a, b in combinations(sorted(vec), 2):
        if len(set(vec[a]) | set(vec[b])) < 2:
            continue                      # both constant and equal: undefined
        k = cohen_kappa_score(vec[a], vec[b])
        if k == k:                        # not NaN
            values.append(k)
    return sum(values) / len(values) if values else None


def test_hand_worked_two_coder_example():
    # A codes [0, 5), B codes [0, 4) of a 10-character text:
    # n11 = 4, n10 = 1, n00 = 5.  po = 0.9, pe = 0.5*0.4 + 0.5*0.6 = 0.5,
    # kappa = 0.8.  alpha: n = 20, n1 = 9, n0 = 11, o01 = 1,
    # alpha = 1 - 19 * 1 / (9 * 11) = 80/99.
    stats = _score(10, {"a": [(0, 5)], "b": [(0, 4)]})
    assert stats["kappa"] == pytest.approx(0.8, abs=1e-4)
    assert stats["alpha"] == pytest.approx(80 / 99, abs=1e-4)
    assert stats["percent_agreement"] == pytest.approx(0.9)
    assert stats["overlap"] == pytest.approx(0.8)


@pytest.mark.parametrize("seed", range(25))
def test_interval_counting_matches_per_character_references(seed):
    rng = random.Random(seed)
    length = rng.randint(20, 120)
    coders = [f"c{i}" for i in range(rng.randint(2, 4))]
    coverage = {}
    for c in coders:
        spans = []
        for _ in range(rng.randint(0, 4)):
            start = rng.randint(0, length - 1)
            spans.append((start, min(length, start + rng.randint(1, 30))))
        coverage[c] = spans
    stats = _score(length, coverage)
    vec = _vectors(length, coverage)
    ones = sum(sum(v) for v in vec.values())
    if 0 < ones < length * len(coders):
        assert stats["alpha"] == pytest.approx(_alpha_reference(length, coverage), abs=1e-3)
    reference = _mean_pairwise_kappa_reference(length, coverage)
    if reference is None:
        assert stats["kappa"] is None
    else:
        assert stats["kappa"] == pytest.approx(reference, abs=1e-3)


def test_overlapping_spans_of_one_coder_count_once():
    assert _merge([(0, 5), (3, 8), (10, 12)]) == [(0, 8), (10, 12)]
    stats = _score(12, {"a": [(0, 5), (3, 8)], "b": [(0, 8)]})
    assert stats["kappa"] == 1.0


def test_undefined_when_nobody_applies_the_code():
    stats = _score(10, {"a": [], "b": []})
    assert stats["kappa"] is None and stats["alpha"] is None
    assert stats["overlap"] is None
    assert stats["percent_agreement"] == 1.0


def test_one_coder_alone_is_not_compared():
    tally = _Tally()
    tally.add(10, {"a": True})
    assert tally.stats() == {"kappa": None, "alpha": None,
                             "percent_agreement": None, "overlap": None}


@pytest.mark.parametrize("silent", ["b", "d"])
def test_kappa_does_not_depend_on_coder_names(silent):
    """Two coders code every character; a third saved the item and coded
    nothing. Pooling all pairs into one table oriented each pair by name,
    so the third coder's name moved kappa (-0.5 as "b", 0.0 as "d")."""
    stats = _score(10, {"a": [(0, 10)], "c": [(0, 10)], silent: []})
    assert stats["kappa"] is None or stats["kappa"] == pytest.approx(
        _mean_pairwise_kappa_reference(10, {"a": [(0, 10)], "c": [(0, 10)], silent: []}))
    renamed = _score(10, {"x": [(0, 10)], "y": [(0, 10)], "z": []})
    assert stats == renamed


def test_kappa_is_invariant_under_any_renaming():
    rng = random.Random(7)
    coverage = {"ann": [(0, 30), (50, 60)], "bob": [(10, 40)], "cy": [(55, 90)]}
    base = _score(100, coverage)
    for _ in range(10):
        names = ["p", "q", "r"]
        rng.shuffle(names)
        assert _score(100, dict(zip(names, coverage.values()))) == base
