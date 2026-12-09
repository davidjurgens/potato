"""Decision models on the annotation page: configuration, the calibration gate,
the answer cache and background prefetch (AI assistance wave 1, phase 0)."""

import json
import threading
import time

import pytest

from potato.ai import decision_assist as da
from potato.ai.decision_endpoint import DecisionAnswer


SCHEMES = [
    {"name": "sentiment", "annotation_type": "radio", "labels": ["pos", "neg", "neutral"]},
    {"name": "topics", "annotation_type": "multiselect", "labels": ["sports", "politics"]},
    {"name": "notes", "annotation_type": "text"},
]


class FakeModel:
    """A decision model that answers from a table, counting its calls."""
    is_decision_model = True

    def __init__(self, delay=0.0):
        self.calls = 0
        self.batches = 0
        self.delay = delay

    def decide(self, text, questions):
        self.calls += 1
        time.sleep(self.delay)
        out = []
        for q in questions:
            if q.kind == "noul":
                p = 0.8 if "sports" in q.id else 0.1
                out.append(DecisionAnswer(q.id, p >= 0.5, max(p, 1 - p), {"yes": p, "no": 1 - p}))
            else:
                probs = {"pos": 0.9, "neg": 0.05, "neutral": 0.05} if "good" in text else \
                    {"pos": 0.1, "neg": 0.8, "neutral": 0.1}
                top = max(probs, key=probs.get)
                out.append(DecisionAnswer(q.id, top, probs[top], probs))
        return out

    def decide_batch(self, texts, questions):
        self.batches += 1
        return [self.decide(t, questions) for t in texts]


def _config(tmp_path, calibration=None, **extra):
    config = {"task_dir": str(tmp_path), "annotation_schemes": SCHEMES,
              "decision_assist": {"enabled": True,
                                  "source": {"endpoint_type": "systemone",
                                             "base_url": "http://localhost:3000",
                                             "model": "openjev"},
                                  **extra}}
    if calibration is not None:
        path = tmp_path / "calibration.json"
        path.write_text(json.dumps(calibration))
        config["decision_assist"]["source"]["calibration"] = "calibration.json"
    return config


def _calibration(n=150, questions=("sentiment",)):
    return {"v": 1, "method": "temperature",
            "questions": {q: {"kind": "choice", "options": ["pos", "neg", "neutral"],
                              "temperature": 1.0, "bias": {}} for q in questions},
            "n": {q: n for q in questions},
            "metrics": {"val_ece_before": 0.09, "val_ece_after": 0.03}}


# -- configuration --------------------------------------------------------------

@pytest.mark.parametrize("change, message", [
    ({"source": None}, "source is required"),
    ({"source": {"endpoint_type": "openai", "model": "gpt-4o"}}, "a decision model"),
    ({"source": {"endpoint_type": "systemone"}}, "base_url is required"),
    ({"source": {"endpoint_type": "laya", "api_key": "sk-x"}}, "unknown keys"),
    ({"min_calibration_labels": 0}, "at least 1"),
    ({"schemes": ["missing"]}, "not an annotation scheme"),
    ({"schemes": ["notes"]}, "not supported by decision models"),
])
def test_bad_settings_are_refused(tmp_path, change, message):
    config = _config(tmp_path)
    config["decision_assist"].update(change)
    with pytest.raises(ValueError, match=message):
        da.validate(config)


def test_good_and_absent_settings_pass(tmp_path):
    da.validate(_config(tmp_path, schemes=["sentiment", "topics"]))
    da.validate({"annotation_schemes": SCHEMES})
    da.validate({"decision_assist": {"enabled": False}})


def test_the_api_key_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("JEV_KEY", "secret-from-env")
    got = da.source_ai_config({"endpoint_type": "systemone", "base_url": "https://x",
                               "api_key_env": "JEV_KEY"})
    assert got == {"base_url": "https://x", "api_key": "secret-from-env"}


# -- the calibration gate ---------------------------------------------------------

def test_no_calibration_is_not_ready(tmp_path):
    assist = da.DecisionAssist(_config(tmp_path), endpoint=FakeModel())
    status = assist.status("sentiment")
    assert not status["ready"] and "decision-calibrate" in status["reason"]


def test_too_few_labels_is_not_ready(tmp_path):
    assist = da.DecisionAssist(_config(tmp_path, _calibration(n=40)), endpoint=FakeModel())
    status = assist.status("sentiment")
    assert not status["ready"] and "40 labelled items" in status["reason"]


def test_a_calibration_for_another_question_is_not_ready(tmp_path):
    assist = da.DecisionAssist(_config(tmp_path, _calibration()), endpoint=FakeModel())
    status = assist.status("topics")
    assert not status["ready"] and "does not cover" in status["reason"]


def test_enough_labels_is_ready_and_reports_its_error(tmp_path):
    assist = da.DecisionAssist(_config(tmp_path, _calibration(n=150)), endpoint=FakeModel())
    status = assist.status("sentiment")
    assert status["ready"] and status["n"] == 150 and status["ece_after"] == 0.03
    assert assist.ready("sentiment") and not assist.ready("notes")


def test_the_minimum_is_configurable(tmp_path):
    assist = da.DecisionAssist(_config(tmp_path, _calibration(n=40), min_calibration_labels=30),
                               endpoint=FakeModel())
    assert assist.ready("sentiment")


# -- answers ------------------------------------------------------------------------

def test_answers_are_cached_per_item_and_scheme(tmp_path):
    model = FakeModel()
    assist = da.DecisionAssist(_config(tmp_path), endpoint=model)
    first = assist.predict("i1", "sentiment", text="a good day")
    again = assist.predict("i1", "sentiment", text="ignored: cached")
    assert first is again and model.calls == 1
    assert first["sentiment"].value == "pos"
    assist.predict("i2", "sentiment", text="bad")
    assert model.calls == 2


def test_a_new_calibration_is_a_new_cache_key(tmp_path):
    model = FakeModel()
    config = _config(tmp_path, _calibration())
    one = da.DecisionAssist(config, endpoint=model)
    (tmp_path / "calibration.json").write_text(json.dumps(_calibration(n=200)))
    two = da.DecisionAssist(config, endpoint=model)
    assert one.calibration_hash != two.calibration_hash
    assert one._key("i1", "sentiment") != two._key("i1", "sentiment")


def test_multiselect_is_answered_per_label(tmp_path):
    assist = da.DecisionAssist(_config(tmp_path), endpoint=FakeModel())
    answers = assist.predict("i1", "topics", text="the match")
    assert da.answer_distribution(answers, SCHEMES[1]) == {"sports": 0.8, "politics": 0.1}


def test_predict_many_asks_only_for_uncached_items(tmp_path, monkeypatch):
    model = FakeModel()
    assist = da.DecisionAssist(_config(tmp_path), endpoint=model)
    monkeypatch.setattr(assist, "_text", lambda iid: "good" if iid == "a" else "bad")
    assist.predict("a", "sentiment")
    out = assist.predict_many(["a", "b", "c"], "sentiment")
    assert model.batches == 1 and model.calls == 3          # a once, then b and c in one batch
    assert [out[i]["sentiment"].value for i in "abc"] == ["pos", "neg", "neg"]


def test_prefetch_runs_in_the_background_and_wait_gets_it(tmp_path, monkeypatch):
    model = FakeModel(delay=0.2)
    assist = da.DecisionAssist(_config(tmp_path), endpoint=model)
    monkeypatch.setattr(assist, "_text", lambda iid: "good")
    started = time.time()
    assist.prefetch("i1", ["sentiment"])
    assist.prefetch("i1", ["sentiment"])                       # already in flight
    assert time.time() - started < 0.15
    answers = assist.wait("i1", "sentiment", timeout=5)
    assert answers["sentiment"].value == "pos" and model.calls == 1


def test_an_endpoint_failure_is_a_decision_assist_error(tmp_path):
    class Broken(FakeModel):
        def decide(self, text, questions):
            raise ConnectionError("refused")
    assist = da.DecisionAssist(_config(tmp_path), endpoint=Broken())
    with pytest.raises(da.DecisionAssistError, match="ConnectionError"):
        assist.predict("i1", "sentiment", text="x")


def test_scheme_names_are_the_answerable_ones(tmp_path):
    assist = da.DecisionAssist(_config(tmp_path), endpoint=FakeModel())
    assert assist.scheme_names() == ["sentiment", "topics"]


def test_reliability_curve_bins_by_confidence():
    pairs = [({"a": 0.95, "b": 0.05}, "a"), ({"a": 0.92, "b": 0.08}, "b"),
             ({"a": 0.55, "b": 0.45}, "a")]
    rows = da.reliability_curve(pairs, bins=10)
    assert rows[9] == {"low": 0.9, "high": 1.0, "n": 2, "confidence": 0.935, "accuracy": 0.5}
    assert rows[5]["n"] == 1 and rows[5]["accuracy"] == 1.0


def test_the_study_instance_follows_the_config(tmp_path):
    da.reset()
    try:
        assert da.get_decision_assist({"annotation_schemes": SCHEMES}) is None
        config = _config(tmp_path)
        one = da.get_decision_assist(config)
        assert da.get_decision_assist(config) is one
    finally:
        da.reset()
