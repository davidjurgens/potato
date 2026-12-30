"""The statistical regression gate: paired tests against a baseline, Holm
correction, a minimum pair count, and confidence-aware thresholds."""

import json
import math

import pytest

from potato.experiments.models import Experiment, ExperimentResult
from potato.experiments.regression_gate import (compare_metric, format_report, gate, holm, main,
                                                mcnemar_p, threshold_check)

pytest_plugins = ["pytester"]
NO_PLAYWRIGHT = ("-p", "no:playwright")


def exp(eid, scores_by_example, status=None):
    return Experiment(id=eid, dataset_name="d", dataset_version="v1", results=[
        ExperimentResult(example_id=k, scores=v, status=(status or {}).get(k, "ok"))
        for k, v in scores_by_example.items()])


class TestStatistics:
    def test_mcnemar_matches_the_exact_binomial(self):
        assert mcnemar_p(0, 0) == 1.0
        # 0 of 10 discordant pairs going one way: 2 * 0.5**10
        assert mcnemar_p(10, 0) == pytest.approx(2 / 1024)
        assert mcnemar_p(5, 5) == 1.0
        # b=8, c=2: 2 * P(X <= 2), X ~ Bin(10, .5) = 2 * 56/1024
        assert mcnemar_p(8, 2) == pytest.approx(112 / 1024)

    def test_holm_is_step_down_and_monotone(self):
        adjusted = holm({"a": 0.01, "b": 0.04, "c": 0.03})
        assert adjusted == pytest.approx({"a": 0.03, "c": 0.06, "b": 0.06})


def passfail(n_same_pass, n_lost, n_gained, n_same_fail):
    base, cand = {}, {}
    i = 0
    for b, c, count in ((1, 1, n_same_pass), (1, 0, n_lost), (0, 1, n_gained), (0, 0, n_same_fail)):
        for _ in range(count):
            base[f"e{i}"] = {"correct": float(b)}
            cand[f"e{i}"] = {"correct": float(c)}
            i += 1
    return exp("cand", cand), exp("base", base)


class TestGate:
    def test_a_real_drop_in_pass_fail_is_a_regression(self):
        cand, base = passfail(20, 12, 1, 7)
        report = gate(cand, base)
        r = report["metrics"]["correct"]
        assert r["test"] == "mcnemar" and (r["newly_failing"], r["newly_passing"]) == (12, 1)
        assert r["verdict"] == "regressed" and not report["passed"]
        assert report["regressions"] == ["correct"]

    def test_a_small_wobble_is_not(self):
        cand, base = passfail(30, 3, 2, 5)
        report = gate(cand, base)
        assert report["metrics"]["correct"]["verdict"] == "no_significant_change"
        assert report["passed"]

    def test_too_few_pairs_is_said_not_judged(self):
        cand, base = passfail(2, 5, 0, 1)
        report = gate(cand, base, min_pairs=20)
        assert report["metrics"]["correct"]["verdict"] == "not_enough_data"
        assert report["not_enough_data"] == ["correct"] and report["passed"]

    def test_graded_scores_use_a_paired_bootstrap(self):
        base = exp("base", {f"e{i}": {"quality": 0.8} for i in range(30)})
        cand = exp("cand", {f"e{i}": {"quality": 0.6 + (i % 3) * 0.01} for i in range(30)})
        r = gate(cand, base)["metrics"]["quality"]
        assert r["test"] == "paired_bootstrap" and r["verdict"] == "regressed"
        assert r["difference"] < 0 and r["ci"][1] < 0

    def test_holm_keeps_four_borderline_drops_from_all_counting(self):
        """Four metrics, each dropping on a borderline number of examples:
        alone each would be a regression (p < 0.05); corrected, none is."""
        base, cand = {}, {}
        for i in range(30):
            base[f"e{i}"] = {}
            cand[f"e{i}"] = {}
            for k, lost in enumerate((7, 6, 6, 6)):
                base[f"e{i}"][f"m{k}"] = 1.0
                cand[f"e{i}"][f"m{k}"] = 0.0 if i < lost else 1.0
        cand_exp, base_exp = exp("cand", cand), exp("base", base)
        alone = [compare_metric(cand_exp, base_exp, f"m{k}")["p_value"] for k in range(4)]
        assert all(p < 0.05 for p in alone)
        report = gate(cand_exp, base_exp)
        assert report["passed"] and report["regressions"] == []
        assert all(report["metrics"][f"m{k}"]["p_adjusted"] >= 0.05 for k in range(4))

    def test_an_improvement_is_reported_and_passes(self):
        cand, base = passfail(20, 0, 12, 8)
        report = gate(cand, base)
        assert report["improvements"] == ["correct"] and report["passed"]

    def test_a_crash_counts_as_a_failure_unless_told_otherwise(self):
        base = exp("base", {f"e{i}": {"correct": 1.0} for i in range(25)})
        cand = exp("cand", {**{f"e{i}": {"correct": 1.0} for i in range(13)},
                            **{f"e{i}": {} for i in range(13, 25)}},
                   status={f"e{i}": "error" for i in range(13, 25)})
        assert gate(cand, base)["metrics"]["correct"]["verdict"] == "regressed"
        skipped = gate(cand, base, errors_as_failures=False)
        assert skipped["metrics"]["correct"]["n"] == 13

    @pytest.mark.parametrize("evaluators", [[], [{"key": "correct", "name": "exact_match"}]])
    def test_an_agent_that_crashes_every_time_does_not_pass(self, evaluators):
        base = exp("base", {f"e{i}": {"correct": float(i % 10 > 0)} for i in range(50)})
        crashed = {f"e{i}": "error" for i in range(50)}
        cand = exp("cand", {e: {} for e in crashed}, status=crashed)
        cand.evaluators = evaluators
        report = gate(cand, base)
        assert report["regressions"] == ["correct"] and not report["passed"]
        assert report["metrics"]["correct"]["newly_failing"] == 45
        skipped = gate(cand, base, errors_as_failures=False)
        assert skipped["not_enough_data"] == ["correct"] and skipped["metrics"]["correct"]["n"] == 0

    def test_only_metrics_the_candidate_was_evaluated_on_count_its_crashes(self):
        base = exp("base", {f"e{i}": {"correct": 1.0, "dropped": 1.0} for i in range(25)})
        crashed = {f"e{i}": "error" for i in range(25)}
        cand = exp("cand", {e: {} for e in crashed}, status=crashed)
        cand.evaluators = [{"key": "correct"}, {"key": "added"}]
        assert list(gate(cand, base)["metrics"]) == ["correct"]
        # Some examples ran: a metric without a score there was left out on purpose.
        cand = exp("cand", {f"e{i}": {} if i < 24 else {"correct": 1.0} for i in range(25)},
                   status={f"e{i}": "error" for i in range(24)})
        assert list(gate(cand, base)["metrics"]) == ["correct"]

    def test_a_metric_whose_judge_never_answered_is_reported(self):
        base = exp("base", {f"e{i}": {"helpful": 1.0} for i in range(25)})
        cand = exp("cand", {f"e{i}": {"helpful": None} for i in range(25)})
        cand.evaluators = [{"key": "helpful"}]
        report = gate(cand, base)
        assert report["not_enough_data"] == ["helpful"] and report["passed"]
        assert "helpful: not enough data (0 shared examples, 20 needed)" in format_report(report)

    def test_a_tolerance_ignores_small_drops(self):
        cand, base = passfail(80, 12, 2, 6)  # -0.1
        assert gate(cand, base)["metrics"]["correct"]["verdict"] == "regressed"
        assert gate(cand, base, tolerance=0.15)["metrics"]["correct"]["verdict"] == "no_significant_change"

    def test_only_shared_examples_are_paired(self):
        base = exp("base", {"a": {"correct": 1.0}, "b": {"correct": 1.0}})
        cand = exp("cand", {"b": {"correct": 0.0}, "c": {"correct": 0.0}})
        assert compare_metric(cand, base, "correct")["n"] == 1

    def test_runs_that_crash_count_even_when_one_run_succeeded(self):
        """With repeat, an example's score is the mean of its ok runs, and its
        status is ok if any run was: crashing two runs in three looked fine."""
        from potato.eval_datasets.models import Example
        from potato.experiments.runner import _score_runs

        def score(ex, outputs):
            return {"correct": 1.0}, []

        def result(i, crashed):
            runs = [{"run_index": r, "status": "error" if r < crashed else "ok", "outputs": {},
                     "error": {"message": "boom"} if r < crashed else None, "latency_ms": 1.0,
                     "attempts": 1, "trace_id": ""} for r in range(3)]
            return _score_runs(Example(id=f"e{i}", inputs={}), runs, score, 3)

        base = Experiment(id="base", dataset_name="d", dataset_version="v",
                          results=[result(i, 0) for i in range(30)])
        cand = Experiment(id="cand", dataset_name="d", dataset_version="v",
                          results=[result(i, 2) for i in range(30)])
        assert cand.results[0].status == "ok" and cand.results[0].scores["correct"] == 1.0
        r = gate(cand, base)["metrics"]["correct"]
        assert r["candidate_mean"] == pytest.approx(1 / 3, abs=1e-3) and r["verdict"] == "regressed"
        assert gate(cand, base, errors_as_failures=False)["passed"]

    def test_a_metric_that_never_applied_gets_no_zeros_from_crashes(self):
        runs = [{"status": "error", "scores": {}}, {"status": "ok", "scores": {"policy": None}},
                {"status": "ok", "scores": {"policy": float("nan")}}]
        e = Experiment(id="c", dataset_name="d", dataset_version="v", results=[
            ExperimentResult(example_id="e0", scores={}, runs=runs)])
        from potato.experiments.regression_gate import _scores
        assert _scores(e, "policy", True) == {}

    @pytest.mark.parametrize("kwargs", [{"alpha": 0}, {"alpha": 1.5}, {"alpha": float("nan")},
                                        {"min_pairs": 1}, {"tolerance": -0.1},
                                        {"tolerance": float("nan")}, {"tolerance": float("inf")}])
    def test_bad_settings(self, kwargs):
        cand, base = passfail(5, 0, 0, 0)
        with pytest.raises(ValueError):
            gate(cand, base, **kwargs)


class TestThresholds:
    def test_modes(self):
        values = [1.0] * 15 + [0.0] * 5  # mean 0.75, CI 0.55-0.9
        assert not threshold_check(values, 0.8, "mean")["passed"]
        assert threshold_check(values, 0.8, "noise_tolerant")["passed"]
        assert not threshold_check(values, 0.7, "strict")["passed"]
        assert threshold_check(values, 0.5, "strict")["passed"]

    def test_unknown_mode(self):
        with pytest.raises(ValueError):
            threshold_check([1.0], 0.5, "lenient")


def test_the_command_line_exits_1_on_a_regression(tmp_path, capsys):
    from potato.experiments.storage import create_experiment_store
    store = create_experiment_store("file", str(tmp_path))
    cand, base = passfail(20, 12, 1, 7)
    cand.id, base.id = "exp-0002", "exp-0001"
    store.save(cand)
    store.save(base)
    assert main(["--store", str(tmp_path), "--candidate", "exp-0002", "--baseline", "exp-0001"]) == 1
    out = capsys.readouterr().out
    assert "correct: 0.8 -> 0.525" in out and "12 newly failing" in out and "FAILED" in out
    assert main(["--store", str(tmp_path), "--candidate", "exp-0001", "--baseline", "exp-0001",
                 "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["passed"] is True
    assert main(["--store", str(tmp_path), "--candidate", "nope", "--baseline", "exp-0001"]) == 2


def test_a_recorded_run_that_always_crashed_exits_1(tmp_path, capsys):
    """The runner's own record of it: no scores, and the evaluators it was to run."""
    from potato.eval_datasets.models import Example
    from potato.eval_datasets.storage import create_store
    from potato.experiments.runner import run_experiment
    from potato.experiments.storage import create_experiment_store
    datasets = create_store("file", str(tmp_path / "datasets"))
    datasets.create_dataset("d")
    datasets.add_examples("d", [Example(id=f"e{i}", inputs={}, reference_outputs="yes") for i in range(25)])

    def broken(inputs):
        raise RuntimeError("model not found")

    store = create_experiment_store("file", str(tmp_path))
    for eid, target in (("exp-0001", lambda inputs: "yes"), ("exp-0002", broken)):
        store.save(run_experiment(datasets, "d", [{"name": "exact_match"}], experiment_id=eid, target=target))
    assert main(["--store", str(tmp_path), "--candidate", "exp-0002", "--baseline", "exp-0001"]) == 1
    assert "25 newly failing" in capsys.readouterr().out


# The scores come from a data file, so the test module itself never changes
# between runs: an in-process run can reuse the module the last run imported.
SUITE = """
import json, pathlib, pytest
SCORES = json.loads((pathlib.Path(__file__).parent / "scores.json").read_text())
@pytest.mark.potato_eval
@pytest.mark.parametrize("case", range(len(SCORES)))
def test_case(potato_eval, case):
    potato_eval.log_feedback("correct", SCORES[case])
"""


def suite(pytester, scores):
    pytester.makepyfile(test_suite=SUITE)
    (pytester.path / "scores.json").write_text(json.dumps(scores))


def test_the_pytest_plugin_fails_on_a_regression_against_a_baseline(pytester, monkeypatch):
    store = pytester.path / "eval_store"
    monkeypatch.setenv("POTATO_EVAL_STORE", str(store))
    suite(pytester, [1.0] * 30)
    first = pytester.runpytest(*NO_PLAYWRIGHT, "--potato-experiment", "suite")
    assert first.ret == 0
    # The change: 14 of the 30 cases now fail.
    suite(pytester, [1.0] * 16 + [0.0] * 14)
    second = pytester.runpytest(*NO_PLAYWRIGHT, "--potato-baseline", "ci-0001")
    assert second.ret != 0
    second.stdout.fnmatch_lines(["*correct: 1.0 -> 0.5333*regressed*", "*FAILED: correct regressed*"])
    # A missing baseline fails the run rather than passing it silently.
    third = pytester.runpytest(*NO_PLAYWRIGHT, "--potato-baseline", "ci-9999")
    assert third.ret != 0
    third.stdout.fnmatch_lines(["*REGRESSION GATE FAILED: baseline experiment ci-9999 not found*"])


def test_the_pytest_plugin_noise_tolerant_threshold(pytester):
    suite(pytester, [1.0] * 15 + [0.0] * 5)
    assert pytester.runpytest(*NO_PLAYWRIGHT, "--potato-threshold", "correct=0.8").ret != 0
    tolerant = pytester.runpytest(*NO_PLAYWRIGHT, "--potato-threshold", "correct=0.8",
                                  "--potato-threshold-mode", "noise_tolerant")
    assert tolerant.ret == 0
    strict = pytester.runpytest(*NO_PLAYWRIGHT, "--potato-threshold", "correct=0.7",
                                "--potato-threshold-mode", "strict")
    assert strict.ret != 0
    strict.stdout.fnmatch_lines(["*THRESHOLD FAILED: correct*strict*"])
