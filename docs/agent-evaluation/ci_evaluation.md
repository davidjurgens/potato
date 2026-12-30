# CI Evaluation (pytest plugin)

Run Potato evaluations inside your own **pytest** suite and **gate CI** on
aggregate score thresholds — so a prompt/model change that regresses quality
fails the build, the same way a unit test does. This is the "operationalize
eval" layer on top of the [evaluators](evaluators.md) and
[datasets/experiments](datasets_and_experiments.md).

## Install

The plugin ships with Potato and auto-loads once installed:

```bash
pip install -e .          # registers the `potato_eval` pytest plugin
```

Without installing, load it explicitly: `pytest -p potato.testing.pytest_plugin`.

## Write eval tests

Mark a test `@pytest.mark.potato_eval` and request the `potato_eval` fixture:

```python
import pytest
from potato.testing import expect

@pytest.mark.potato_eval
@pytest.mark.parametrize("case", CASES, ids=[c["q"] for c in CASES])
def test_agent(case, potato_eval):
    out = my_agent(case["q"])
    potato_eval.log_inputs({"question": case["q"]})
    potato_eval.log_outputs(out)
    potato_eval.log_reference_outputs(case["expected"])

    potato_eval.log_feedback("correct", 1.0 if out == case["expected"] else 0.0)
    potato_eval.log_feedback("similarity", 1.0 - expect.edit_distance(out, case["expected"]).value)

    expect(out).to_contain(case["expected"])   # per-case hard assertion
```

- **`potato_eval`** fixture: `log_inputs`, `log_outputs`, `log_reference_outputs`,
  `log_feedback(key, score)`.
- **`expect(...)`** fluent assertions: `.to_equal`, `.to_contain`,
  `.to_be_less_than`, `.to_be_greater_than`, `.to_be_between`, `.to_be_close_to`,
  plus `expect.edit_distance(a, b)` and `expect.embedding_distance(a, b)`.

`log_feedback` scores are aggregated across all eval tests (mean per key); a
failed `expect` fails that individual test as usual.

## Gate the build

```bash
pytest tests/eval/ \
  --potato-threshold correct=0.8 \
  --potato-threshold similarity=0.7 \
  --potato-experiment agent-regression
```

| Option | Effect |
|--------|--------|
| `--potato-threshold KEY=MIN` | Fail the run if `mean(KEY) < MIN`. Repeatable. |
| `--potato-experiment DATASET` | Record the run as an [Experiment](datasets_and_experiments.md) (so it shows in the comparison view). |
| `--potato-no-sync` | Skip experiment recording. |
| `--potato-threshold-mode MODE` | `mean` (default): compare the mean with the minimum. `noise_tolerant`: fail only when the whole 95% confidence interval is below it. `strict`: pass only when the whole interval is at or above it. |
| `--potato-baseline EXPERIMENT_ID` | Fail when a metric got worse than in this earlier recorded run, beyond noise. See [Compare with a baseline](#compare-with-a-baseline). Also `POTATO_EVAL_BASELINE`. |
| `--potato-alpha`, `--potato-min-pairs`, `--potato-tolerance` | Settings for `--potato-baseline` (defaults 0.05, 20, 0). |

A summary prints at the end:

```
============================== Potato evaluation ===============================
cases: 3
  correct: 1.000  (threshold 0.8)
  similarity: 1.000  (threshold 0.7)
recorded experiment: ci-0001
```

If a threshold is violated the run exits non-zero (failing the CI job) and prints
`THRESHOLD FAILED: <key> = <actual> < <min>`.

A threshold on a small suite fails on noise: 15 of 20 cases passing is a mean
of 0.75, with a 95% interval of 0.55 to 0.9. `noise_tolerant` fails
that suite against a minimum of 0.8 only once the whole interval is below 0.8;
`strict` passes it only once the whole interval is above. More cases, or
repeated runs of each, narrow the interval.

## Compare with a baseline

A threshold checks a run against a fixed bar. A baseline comparison checks
whether a change made the agent worse than an earlier run on the same tests.
Record a run on the main branch with `--potato-experiment`, then compare a
branch's run with it:

```bash
pytest tests/eval/ --potato-baseline ci-0007
```

The two runs are paired test by test (by pytest node id), and each metric is
tested on the pairs:

- a metric whose scores are all 0 or 1 gets an exact McNemar test on the tests
  where the two runs disagree, and the summary says how many tests newly fail
  and newly pass;
- a graded metric gets a paired bootstrap of the score differences;
- the p-values of all metrics are corrected with Holm's method, so checking
  ten metrics does not give ten chances of a false alarm;
- a metric with fewer than `--potato-min-pairs` shared tests is reported as
  not enough data, and neither passes nor fails the run.

A metric regresses when its corrected p-value is below `--potato-alpha` and its
mean dropped by more than `--potato-tolerance`. Every metric is read as
higher-is-better, as the built-in evaluators are; log a lower-is-better
quantity such as latency or cost inverted, or its drops count as improvements. A regression, or a baseline id
that is not in the store, fails the run:

```
Regression gate: this-run against ci-0007 (alpha 0.05, Holm-corrected)
  correct: 1.0 -> 0.5333 (n=30, mcnemar, p=0.000122, 14 newly failing, 0 newly passing): regressed
FAILED: correct regressed
```

The same comparison runs outside pytest on any two experiments in a store, and
exits 1 on a regression:

```bash
python -m potato.experiments.regression_gate --store ./eval_store \
  --candidate ci-0012 --baseline ci-0007
```

Add `--json` for the full report, `--metric` (repeatable) to test only some
metrics, and `--skip-errors` to leave out examples the agent failed on; by
default a failed example scores 0, since a crash is not a pass, and with
repeated runs each crashed run counts 0 in the example's mean. An agent that
fails on every example therefore fails the gate. On a server,
`GET /datasets/api/experiments/<id>/gate?baseline=<id>` returns the same
report (admin key; the settings are query parameters).

## Environment

| Var | Meaning |
|-----|---------|
| `POTATO_EVAL_STORE` | Directory for recorded experiments (default `./eval_store`). |
| `POTATO_EVAL_STORAGE` | `file` (default) or `sqlite`. |
| `POTATO_EVAL_SUITE` | Experiment name label. |
| `POTATO_EVAL_EXPERIMENT` | Default dataset for `--potato-experiment`. |

Recorded experiments are plain files — upload them as a CI artifact to track
scores across runs, or point them at the same store your Potato server reads.

## GitHub Actions

A ready-to-copy workflow is in
`examples/agent-traces/ci-eval/ci_workflow_example.yml` — it runs the suite on
every PR, gates on thresholds, and uploads the experiment records as an artifact.

## Example

```bash
pytest examples/agent-traces/ci-eval/test_agent_eval.py \
  -p potato.testing.pytest_plugin \
  --potato-threshold correct=0.8 --potato-experiment demo-suite
```

## Related

- [Programmatic Evaluators](evaluators.md)
- [Datasets & Experiments](datasets_and_experiments.md)
- [Automation Rules](automation_rules.md)
