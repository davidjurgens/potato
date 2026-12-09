"""Promoting a study-adapted Laya (AI assistance wave 2, idea 11): the
comparison uses only unassisted answers on untrained items, the better model
is promoted with a calibration, a worse one is remembered and not promoted,
and the page's decision model follows the pointer."""

import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from potato.ai import decision_promotion as dp
from potato.ai.decision_endpoint import DecisionAnswer
from tests.helpers.test_utils import create_test_directory

SCHEME = {"name": "sentiment", "annotation_type": "radio", "labels": ["pos", "neg"]}
TRUTH = {f"i{n}": ("pos" if n % 2 else "neg") for n in range(80)}


class Model:
    """Right with probability ``skill`` on every item (deterministic)."""

    def __init__(self, skill):
        self.skill = skill

    def decide_batch(self, texts, questions):
        out = []
        for text in texts:
            truth = TRUTH[text]
            other = "neg" if truth == "pos" else "pos"
            n = int(text[1:])
            right = (n * 7919) % 100 < self.skill * 100
            top, low = (truth, other) if right else (other, truth)
            out.append([DecisionAnswer("sentiment", top, 0.8, {top: 0.8, low: 0.2})])
        return out


@pytest.fixture
def setup():
    task_dir = create_test_directory("decision_promotion_unit")
    for name in ("decision_model.json",):
        path = os.path.join(task_dir, ".potato", name)
        if os.path.exists(path):
            os.remove(path)
    run_dir = os.path.join(task_dir, "runs", "r1", "artifacts")
    os.makedirs(os.path.join(run_dir, "model"), exist_ok=True)
    config = {"task_dir": task_dir, "annotation_schemes": [SCHEME],
              "decision_assist": {"enabled": True,
                                  "source": {"endpoint_type": "laya", "model": "base"},
                                  "adapt": {"enabled": True, "scheme": "sentiment",
                                            "min_eval_labels": 20}}}
    run = SimpleNamespace(run_id="r1", trainer="laya-finetune", schema_names=["sentiment"],
                          artifact_dir=run_dir)
    rows = [("u1", iid, label) for iid, label in TRUTH.items()]
    assist = SimpleNamespace(_text=lambda iid: iid)
    with patch("potato.ai.decision_assist.unassisted_labels", lambda c, s, n: rows), \
            patch("potato.training.store.fitted_split_ids", lambda c, splits: {"i0", "i1"}), \
            patch("potato.training.store.list_runs", lambda *a, **k: [run]), \
            patch("potato.ai.decision_assist.get_decision_assist", lambda c: assist), \
            patch("potato.ai.decision_assist.reset", lambda: None):
        yield config, run


def factory(skills):
    return lambda model: Model(skills["challenger" if model.endswith("model") else "current"])


def test_a_better_challenger_is_promoted_with_a_calibration(setup):
    config, run = setup
    result = dp.promote(config, {}, endpoint_factory=factory({"current": 0.6, "challenger": 0.9}))
    assert result["promoted"] and result["better"]
    assert result["eval_labels"] == 78          # i0 and i1 were trained on
    assert result["candidate"]["nll"] < result["current"]["nll"]
    current = dp.read_pointer(config)["current"]
    assert current["run_id"] == "r1" and os.path.exists(current["calibration"])
    source = dp.apply_pointer(config, {"endpoint_type": "laya", "model": "base"})
    assert source["model"] == os.path.join(run.artifact_dir, "model")
    assert source["calibration"] == current["calibration"]


def test_a_worse_challenger_is_not_promoted_and_not_compared_again(setup):
    config, _run = setup
    result = dp.promote(config, {}, endpoint_factory=factory({"current": 0.9, "challenger": 0.6}))
    assert not result["promoted"] and not result["better"]
    assert dp.read_pointer(config)["rejected"] == ["r1"]
    assert dp.challenger_run(config) is None
    assert dp.apply_pointer(config, {"model": "base"}) == {"model": "base"}


def test_too_few_unassisted_answers_means_no_comparison(setup):
    config, _run = setup
    config["decision_assist"]["adapt"]["min_eval_labels"] = 500
    result = dp.promote(config, {}, endpoint_factory=factory({"current": 0.6, "challenger": 0.9}))
    assert not result["promoted"] and "min_eval_labels" in result["note"]


def test_force_promotes_whatever_the_numbers(setup):
    config, _run = setup
    result = dp.promote(config, {}, endpoint_factory=factory({"current": 0.9, "challenger": 0.6}),
                        force=True)
    assert result["promoted"] and not result["better"]


def test_auto_promotion_runs_only_for_laya_finetune_runs_of_the_scheme(setup):
    config, run = setup
    config["decision_assist"]["adapt"]["promote"] = "auto"
    with patch.object(dp, "promote") as promote, \
            patch("potato.user_state_management.get_user_state_manager"):
        dp.after_training_run(config, SimpleNamespace(**{**vars(run), "trainer": "decision-calibrate"}))
        promote.assert_not_called()
        dp.after_training_run(config, run)
        promote.assert_called_once()


@pytest.mark.parametrize("block, source, match", [
    ({"enabled": True, "scheme": "sentiment"}, {"endpoint_type": "systemone"}, "must be laya"),
    ({"enabled": True, "scheme": "nope"}, {"endpoint_type": "laya"}, "radio, select or likert"),
    ({"promote": "sometimes"}, {"endpoint_type": "laya"}, "manual or auto"),
])
def test_validation(block, source, match):
    with pytest.raises(ValueError, match=match):
        dp.validate({"annotation_schemes": [SCHEME],
                     "decision_assist": {"source": source, "adapt": block}})


def test_an_unreadable_run_ledger_stops_the_comparison(setup):
    """potato-skill: the store returned an empty set on a read error, so every
    trained item looked held out and a memorizing model would win."""
    config, _run = setup

    def broken(config, splits):
        raise RuntimeError("database is locked")

    with patch("potato.training.store.fitted_split_ids", broken):
        result = dp.promote(config, {}, endpoint_factory=factory({"current": 0.6,
                                                                  "challenger": 0.9}))
    assert not result["promoted"] and "cannot read the training splits" in result["note"]
    assert dp.read_pointer(config) == {}


def test_train_and_val_items_are_both_left_out(setup):
    config, _run = setup
    seen = {}

    def splits(config, which):
        seen["splits"] = which
        return {"i0", "i1"}

    with patch("potato.training.store.fitted_split_ids", splits):
        dp.compare(config, {}, endpoint_factory=factory({"current": 0.6, "challenger": 0.9}))
    assert seen["splits"] == ("train", "val")


def test_fitted_split_ids_reads_train_and_val_from_the_ledger():
    import shutil
    from potato.training import store
    task_dir = create_test_directory("fitted_split_ids_unit")
    shutil.rmtree(os.path.join(task_dir, ".potato"), ignore_errors=True)
    config = {"task_dir": task_dir, "annotation_task_name": "promo"}
    store.record_run_items(config, "r1", {"train": ["a", "b"], "val": ["c"], "test": ["d"]})
    assert store.fitted_split_ids(config) == {"a", "b", "c"}
    assert store.fitted_split_ids(config, ("train",)) == {"a", "b"}


def test_the_promoted_calibration_counts_every_answer_so_the_gate_stays_open(setup):
    """potato-website: the calibration counted only the fitting half, so a
    study with 78 answers and min_calibration_labels 60 had its gate closed
    by promoting a better model."""
    import json
    from potato.ai.decision_assist import calibration_status
    config, _run = setup
    config["decision_assist"]["min_calibration_labels"] = 60
    result = dp.promote(config, {}, endpoint_factory=factory({"current": 0.6, "challenger": 0.9}))
    assert result["promoted"] and result["calibration_labels"] == 78
    assert result["gate_closed"] is False
    with open(dp.read_pointer(config)["current"]["calibration"]) as handle:
        calibration = json.load(handle)
    assert calibration["n"] == {"sentiment": 78}
    assert calibration_status(calibration, ["sentiment"], 60)["ready"]
    # potato-skill: the count alone passed with the half-fitted entry written.
    # The temperature must be the one fitted on all 78 answers, which differs
    # from the fit on either half.
    from potato.ai.decision_calibration import fit_question
    items = sorted(i for i in TRUTH if i not in ("i0", "i1"))
    probs = [a[0].probabilities for a in Model(0.9).decide_batch(items, None)]
    pairs = [(p, TRUTH[i]) for i, p in zip(items, probs)]
    full = fit_question(pairs, ["pos", "neg"])
    fit_rows, _test_rows = dp._halves([("u1", i, TRUTH[i]) for i in items])
    half = fit_question([(p, TRUTH[i]) for i, p in zip(items, probs)
                         if i in {r[1] for r in fit_rows}], ["pos", "neg"])
    assert half["temperature"] != pytest.approx(full["temperature"], abs=1e-3)
    written = calibration["questions"]["sentiment"]["temperature"]
    assert written == pytest.approx(full["temperature"], abs=1e-6)


def test_a_promotion_below_the_minimum_says_the_gate_closed(setup):
    config, _run = setup
    config["decision_assist"]["min_calibration_labels"] = 100
    result = dp.promote(config, {}, endpoint_factory=factory({"current": 0.6, "challenger": 0.9}))
    assert result["promoted"] and result["gate_closed"] is True
