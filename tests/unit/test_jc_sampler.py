"""Unit tests for judge_calibration calibration-sample selection."""

import random

import pytest

from potato.judge_calibration.config import SamplingConfig
from potato.judge_calibration.sampler import select_calibration_sample


class TestSampler:
    def test_all(self):
        ids = [f"i{n}" for n in range(20)]
        cfg = SamplingConfig(strategy="all")
        assert select_calibration_sample(ids, cfg) == sorted(ids)

    def test_random_size_and_determinism(self):
        ids = [f"i{n}" for n in range(100)]
        cfg = SamplingConfig(strategy="random", sample_size=10, seed=1)
        a = select_calibration_sample(ids, cfg)
        b = select_calibration_sample(ids, cfg)
        assert len(a) == 10
        assert a == b  # deterministic for a fixed seed

    def test_random_different_seed_differs(self):
        ids = [f"i{n}" for n in range(100)]
        a = select_calibration_sample(ids, SamplingConfig(strategy="random", sample_size=10, seed=1))
        b = select_calibration_sample(ids, SamplingConfig(strategy="random", sample_size=10, seed=2))
        assert a != b

    def test_sample_size_caps_at_population(self):
        ids = ["a", "b", "c"]
        cfg = SamplingConfig(strategy="random", sample_size=99)
        assert sorted(select_calibration_sample(ids, cfg)) == ["a", "b", "c"]

    def test_stratified_covers_strata(self):
        # 90 of label A, 10 of label B; stratified sample should include some B.
        ids = [f"a{n}" for n in range(90)] + [f"b{n}" for n in range(10)]
        strata = {i: ("A" if i.startswith("a") else "B") for i in ids}
        cfg = SamplingConfig(strategy="stratified", sample_size=20, seed=3)
        out = select_calibration_sample(ids, cfg, stratum_of=lambda i: strata[i])
        assert len(out) <= 20
        assert any(i.startswith("b") for i in out)  # minority stratum represented

    def test_stratified_without_mapping_falls_back(self):
        ids = [f"i{n}" for n in range(50)]
        cfg = SamplingConfig(strategy="stratified", sample_size=10, seed=5)
        out = select_calibration_sample(ids, cfg, stratum_of=None)
        assert len(out) == 10

    def test_stratified_on_multiselect_labels(self):
        # Stratify-by-label on a multiselect schema: the modal labels are lists.
        ids = [f"i{n}" for n in range(40)]
        labels = {}
        for n, i in enumerate(ids):
            labels[i] = [["a"], ["a", "b"], [], None][n % 4]
        labels["i0"] = ["b"]  # a stratum of one
        cfg = SamplingConfig(strategy="stratified", sample_size=8, seed=3)
        out = select_calibration_sample(ids, cfg, stratum_of=labels.get)
        assert len(out) == 8
        assert out == select_calibration_sample(ids, cfg, stratum_of=labels.get)
        # 10 or 9 of each of the four strata in 40: two of each in 8.
        kinds = [str(labels[i]) for i in out]
        assert sorted(kinds.count(k) for k in set(kinds)) == [2, 2, 2, 2]

    def test_stratified_on_span_labels(self):
        # A span modal label is a list of dicts.
        ids = [f"i{n}" for n in range(10)]
        spans = {i: ([{"start": 0, "end": 4, "label": "PER"}] if n < 5 else [])
                 for n, i in enumerate(ids)}
        cfg = SamplingConfig(strategy="stratified", sample_size=4, seed=3)
        out = select_calibration_sample(ids, cfg, stratum_of=spans.get)
        assert len(out) == 4
        assert {spans[i] == [] for i in out} == {True, False}

    def test_spans_stratify_on_label_names_not_offsets(self):
        # Ten PER spans at different offsets are one stratum, not ten.
        ids = [f"i{n}" for n in range(20)]
        spans = {i: ([{"start": n, "end": n + 3, "label": "PER", "confidence": 0.9}]
                     if n < 10 else []) for n, i in enumerate(ids)}
        cfg = SamplingConfig(strategy="stratified", sample_size=4, seed=1)
        out = select_calibration_sample(ids, cfg, stratum_of=spans.get)
        assert sum(spans[i] == [] for i in out) == 2

    @pytest.mark.parametrize("kind", ["span", "multiselect"])
    @pytest.mark.parametrize("empty_share", [0.5, 0.8])
    def test_many_strata_keep_the_population_share(self, kind, empty_share):
        # Many small strata used to get one item each, so the sample was mostly
        # items with labels however many items had none.
        rng = random.Random(7)
        names = [f"L{k}" for k in range(8)]
        ids = [f"i{n:03d}" for n in range(100)]
        n_empty = int(100 * empty_share)
        value = {}
        for n, i in enumerate(ids):
            if n < n_empty:
                value[i] = []
                continue
            picked = rng.sample(names, rng.randint(1, 3))
            value[i] = ([{"start": rng.randint(0, 50), "end": 60, "label": p,
                          "confidence": rng.random()} for p in picked]
                        if kind == "span" else picked)
        for seed in range(20):
            cfg = SamplingConfig(strategy="stratified", sample_size=20, seed=seed)
            out = select_calibration_sample(ids, cfg, stratum_of=value.get)
            assert len(out) == 20
            assert sum(value[i] == [] for i in out) == round(20 * empty_share)

    def test_rare_strata_are_drawn_on_some_seeds(self):
        # 40 strata of one item and a sample of 10: fixed quotas drew the same
        # ten on every seed, so the other thirty never reached a human.
        ids = [f"i{n:02d}" for n in range(40)]
        drawn = set()
        for seed in range(200):
            cfg = SamplingConfig(strategy="stratified", sample_size=10, seed=seed)
            out = select_calibration_sample(ids, cfg, stratum_of=lambda i: [i])
            assert len(out) == 10
            drawn.update(out)
        assert drawn == set(ids)

    def test_each_stratum_gets_the_floor_or_ceiling_of_its_share(self):
        rng = random.Random(11)
        for case in range(200):
            sizes = [rng.randint(1, 15) for _ in range(rng.randint(2, 12))]
            ids, stratum = [], {}
            for k, size in enumerate(sizes):
                for m in range(size):
                    stratum[f"s{k}-{m}"] = f"s{k}"
                    ids.append(f"s{k}-{m}")
            size = rng.randint(1, len(ids))
            cfg = SamplingConfig(strategy="stratified", sample_size=size, seed=case)
            out = select_calibration_sample(ids, cfg, stratum_of=stratum.get)
            assert len(out) == size
            for k, n in enumerate(sizes):
                got = sum(stratum[i] == f"s{k}" for i in out)
                share = size * n / len(ids)
                assert int(share) <= got <= -int(-share // 1)

    def test_a_label_field_that_is_not_a_string(self):
        ids = ["a", "b"]
        field = {"a": [{"label": ["u"]}], "b": [{"label": ["v"]}]}
        cfg = SamplingConfig(strategy="stratified", sample_size=1, seed=0)
        assert len(select_calibration_sample(ids, cfg, stratum_of=field.get)) == 1

    def test_a_stratum_value_json_cannot_sort(self):
        ids = ["a", "b", "c", "d"]
        field = {"a": {1: "x", "k": "y"}, "b": {1: "x", "k": "y"}, "c": None, "d": None}
        cfg = SamplingConfig(strategy="stratified", sample_size=2, seed=0)
        out = select_calibration_sample(ids, cfg, stratum_of=field.get)
        assert len(out) == 2 and {field[i] is None for i in out} == {True, False}

    def test_empty(self):
        assert select_calibration_sample([], SamplingConfig()) == []
