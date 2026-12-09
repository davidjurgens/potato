"""QDA code-definition check (AI assistance wave 2, idea 10): the fit from the
study's own coding, the gate, the note rule, the rate cap, choices, and the
locality requirement."""

import json
from unittest.mock import patch

import pytest

from potato.ai import code_fit as cf
from potato.ai.decision_endpoint import DecisionAnswer
from potato.ai.exposure import exposures
from tests.helpers.test_utils import create_test_directory

DEFS = {"cost": "Mentions of money, prices, fees or what something costs the speaker.",
        "trust": "Statements about whether the speaker trusts an institution or a person."}
TEXT = "The fees doubled last year. I never believed the bank anyway. Weather was fine."


class Span:
    def __init__(self, name, start, end, schema="codes"):
        self.name, self.start, self.end, self.schema = name, start, end, schema

    def get_name(self):
        return self.name

    def get_start(self):
        return self.start

    def get_end(self):
        return self.end

    def get_schema(self):
        return self.schema


class State:
    def __init__(self, spans=None):
        self.spans = spans or {}
        self.instance_id_to_behavioral_data = {}

    def get_annotated_instance_ids(self):
        return list(self.spans)

    def get_span_annotations(self, iid):
        return {s: 1 for s in self.spans.get(iid, [])}


def fit_probability(excerpt, text):
    """A model that is right about money and trust but overconfident."""
    money = any(w in excerpt for w in ("fees", "cost", "price"))
    trust = any(w in excerpt for w in ("believed", "trust"))
    code = "cost" if '"cost"' in text else "trust"
    if (code == "cost" and money) or (code == "trust" and trust):
        return 0.97
    if "Weather" in excerpt:
        return 0.02
    return 0.03


class Endpoint:
    def __init__(self):
        self.calls = 0

    def decide(self, state, questions):
        self.calls += 1
        out = []
        for q in questions:
            p = fit_probability(state, q.text)
            out.append(DecisionAnswer(q.id, p >= 0.5, max(p, 1 - p), {"yes": p, "no": 1 - p}))
        return out


class Assist:
    model_version = "laya:test"

    def __init__(self):
        self._endpoint = Endpoint()

    def endpoint(self):
        return self._endpoint


@pytest.fixture
def config():
    task_dir = create_test_directory("code_fit_unit")
    cfg = {"task_dir": task_dir, "annotation_task_name": "qda",
           "annotation_schemes": [{"name": "codes", "annotation_type": "span", "codebook": True}],
           "decision_assist": {"enabled": True, "min_calibration_labels": 4,
                               "source": {"endpoint_type": "laya", "model": "x"},
                               "code_fit_check": {"enabled": True, "threshold": 0.2,
                                                  "max_rate": 0.5}}}
    import os
    path = cf.calibration_path(cfg)
    if os.path.exists(path):
        os.remove(path)
    with patch.object(cf, "definitions", lambda c: dict(DEFS)), \
            patch.object(cf, "_item_text", lambda iid: TEXT), \
            patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.assist_withheld", lambda c, u, i: False):
        yield cfg


def _coded_states():
    # Two mis-codings (money coded as trust, and a weather line coded as cost)
    # so the fit has mistakes to learn a temperature from.
    fees, bank, weather = (0, 26), (27, 61), (62, 80)
    return {f"u{i}": State({f"i{i}": [Span("cost", *fees), Span("trust", *bank)]})
            for i in range(4)} | {"u9": State({"i9": [Span("trust", *fees), Span("cost", *weather),
                                                      Span("trust", *weather)]})}


def test_the_fit_writes_a_calibration_and_lists_excerpts_that_fit_no_definition(config):
    status = cf.fit(config, _coded_states(), Assist())
    assert status["ready"] and status["n"] == 11
    with open(cf.calibration_path(config)) as handle:
        saved = json.load(handle)
    assert saved["questions"]["code_fit"]["fitted"]
    assert saved["metrics"]["nll_after"] <= saved["metrics"]["nll_before"]
    assert {u["excerpt"] for u in status["unfit"]} == {"Weather was fine."}


def test_the_check_is_off_until_a_fit_passes_the_gate(config):
    state = State()
    result = cf.check(config, state, "u1", "i1", "trust", 0, 26, Assist())
    assert not result["note"] and "no fit yet" in result["reason"]
    assert exposures(state, "i1") == []


def coder(*codings):
    """A coder who saved these (code, start, end) codings on item i1."""
    return State({"i1": [Span(code, s, e) for code, s, e in codings]})


def test_an_excerpt_that_does_not_fit_gets_a_note_and_a_record(config):
    cf.fit(config, _coded_states(), Assist())
    state = coder(("trust", 0, 26))
    result = cf.check(config, state, "u1", "i1", "trust", 0, 26, Assist())
    assert result["note"] and result["message"] == ('This excerpt may not match the current '
                                                    'definition of "trust".')
    [record] = exposures(state, "i1", "code_fit")
    assert record["noted"] and record["p_fit"] < 0.2 and record["token"] == result["token"]
    assert cf.record_choice(state, "i1", result["token"], "revise")
    assert exposures(state, "i1", "code_fit")[0]["choice"] == "revise"
    with pytest.raises(ValueError):
        cf.record_choice(state, "i1", result["token"], "delete")


def test_an_excerpt_that_fits_gets_no_note_and_is_checked_once(config):
    cf.fit(config, _coded_states(), Assist())
    state, assist = coder(("cost", 0, 26)), Assist()
    assert not cf.check(config, state, "u1", "i1", "cost", 0, 26, assist)["note"]
    assert cf.check(config, state, "u1", "i1", "cost", 0, 26, assist)["reason"] == "already checked"
    assert assist._endpoint.calls == 1
    assert exposures(state, "i1", "code_fit")[0]["noted"] is False


def test_the_rate_cap_holds_notes_back(config):
    cf.fit(config, _coded_states(), Assist())
    state = coder(("trust", 0, 26), ("cost", 27, 61))
    assert cf.check(config, state, "u1", "i1", "trust", 0, 26, Assist())["note"]
    # One check, one note: at max_rate 0.5 the next misfit is held back.
    assert cf.check(config, state, "u1", "i1", "cost", 27, 61, Assist())["reason"] == "capped"


def test_a_code_without_a_long_definition_is_not_checked(config):
    cf.fit(config, _coded_states(), Assist())
    assert cf.check(config, coder(("unknown", 0, 26)), "u1", "i1", "unknown", 0, 26,
                    Assist())["reason"] == "no definition long enough"


def test_a_remote_decision_model_is_refused():
    cfg = {"annotation_schemes": [{"name": "codes", "annotation_type": "span", "codebook": True}],
           "decision_assist": {"enabled": True,
                               "source": {"endpoint_type": "systemone",
                                          "base_url": "https://api.typesafe.ai"},
                               "code_fit_check": {"enabled": True}}}
    with pytest.raises(ValueError, match="must run on this server"):
        cf.validate(cfg)


def test_a_study_without_a_codebook_scheme_is_refused():
    cfg = {"annotation_schemes": [{"name": "codes", "annotation_type": "span"}],
           "decision_assist": {"enabled": True, "code_fit_check": {"enabled": True}}}
    with pytest.raises(ValueError, match="codebook"):
        cf.validate(cfg)


def test_a_max_rate_of_one_never_holds_a_note_back(config):
    config["decision_assist"]["code_fit_check"]["max_rate"] = 1.0
    cf.fit(config, _coded_states(), Assist())
    state = coder(("trust", 0, 26), ("cost", 27, 61))
    assert cf.check(config, state, "u1", "i1", "trust", 0, 26, Assist())["note"]
    assert cf.check(config, state, "u1", "i1", "cost", 27, 61, Assist())["note"]


def test_a_coding_the_coder_has_not_saved_is_never_checked(config):
    """potato-skill: client-sent code and offsets let anyone probe any text,
    one offset at a time."""
    cf.fit(config, _coded_states(), Assist())
    state, assist = coder(("trust", 0, 26)), Assist()
    calls = assist._endpoint.calls
    for code, start, end in (("trust", 0, 25), ("cost", 0, 26), ("trust", 1, 26)):
        assert cf.check(config, state, "u1", "i1", code, start, end, assist)["reason"] \
            == "no saved coding"
    assert assist._endpoint.calls == calls == 0 and exposures(state, "i1") == []


def test_checks_per_item_are_capped(config):
    cf.fit(config, _coded_states(), Assist())
    codings = [("cost", 0, n) for n in range(5, 5 + cf.MAX_CHECKS_PER_ITEM + 1)]
    state = coder(*codings)
    config["decision_assist"]["code_fit_check"]["max_rate"] = 1.0
    results = [cf.check(config, state, "u1", "i1", *c, Assist()) for c in codings]
    assert results[-1]["reason"] == "item check cap"
    assert len(exposures(state, "i1", "code_fit")) == cf.MAX_CHECKS_PER_ITEM
