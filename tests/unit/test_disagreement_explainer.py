"""Disagreement explainer for adjudicators (AI assistance wave 3, idea 15):
sentence splitting, occlusion, tags and the calibration gate."""

import pytest

from potato.ai import disagreement_explainer as dx
from potato.ai.decision_endpoint import DecisionAnswer, DecisionQuestion

SCHEME = {"name": "stance", "annotation_type": "radio", "labels": ["for", "against", "neutral"]}
TEXT = "The bill passed on Tuesday. Critics call it a disaster. Supporters praised the vote."


def probs_for(text):
    against = 0.1 + (0.6 if "disaster" in text else 0)
    favour = 0.1 + (0.2 if "praised" in text else 0)
    neutral = 0.1
    total = against + favour + neutral
    return {"against": against / total, "for": favour / total, "neutral": neutral / total}


class Endpoint:
    def __init__(self):
        self.batches = []

    def decide_batch(self, states, questions):
        self.batches.append(states)
        return [[DecisionAnswer("stance", None, 0, probs_for(s))] for s in states]


class Assist:
    model_version = "laya:test"
    calibration_hash = "c1"

    def __init__(self, ready=True, text=TEXT):
        self._ready, self.text, self._endpoint = ready, text, Endpoint()

    def scheme(self, name):
        return SCHEME if name == "stance" else None

    def questions(self, name):
        return [DecisionQuestion("stance", "choice", "", ["for", "against", "neutral"])]

    def ready(self, name):
        return self._ready

    def _text(self, iid):
        return self.text

    def predict(self, iid, scheme):
        return {"stance": DecisionAnswer("stance", None, 0, probs_for(self.text))}

    def endpoint(self):
        return self._endpoint


CONFIG = {"decision_assist": {"enabled": True, "disagreement_explainer": {"enabled": True}}}


@pytest.fixture(autouse=True)
def clear():
    dx._cache.clear()


def test_sentences():
    assert dx.sentences(TEXT) == ["The bill passed on Tuesday.", "Critics call it a disaster.",
                                  "Supporters praised the vote."]
    assert dx.sentences("No end mark\n\nSecond block") == ["No end mark", "Second block"]


def test_the_sentence_that_moves_the_model_most_comes_first_with_the_label_it_supports():
    result = dx.explain(CONFIG, Assist(), "i1", "stance", ["for", "against"])
    first = result["sentences"][0]
    assert first["sentence"] == "Critics call it a disaster." and first["supports"] == "against"
    assert all(r["shift"] > 0 for r in result["sentences"])
    # The unchanged sentence moves nothing and is left out.
    assert "The bill passed on Tuesday." not in [r["sentence"] for r in result["sentences"]]


def test_one_batch_of_variants_each_missing_one_sentence():
    assist = Assist()
    dx.explain(CONFIG, assist, "i1", "stance", ["for", "against"])
    [variants] = assist._endpoint.batches
    assert len(variants) == 3 and "Tuesday" not in variants[0] and "disaster" not in variants[1]


@pytest.mark.parametrize("dist, labels, expected", [
    ({"for": 0.9, "against": 0.1}, ["for", "against"], "gap"),
    ({"for": 0.5, "against": 0.5}, ["for", "against"], "ambiguous"),
    ({"for": 0.7, "against": 0.3}, ["for", "against"], None),
    ({"for": 0.9, "against": 0.1}, ["for", "for"], None),
])
def test_tags(dist, labels, expected):
    assert dx.tag(dist, labels, 0.8, 0.6) == expected


def test_no_tag_without_a_calibration_that_passes_the_gate():
    result = dx.explain(CONFIG, Assist(ready=False), "i1", "stance", ["for", "against"])
    assert result["tag"] is None and "not calibrated" in result["note"]
    assert result["distribution"]


def test_hidden_text_leaves_the_sentences_out():
    result = dx.explain(CONFIG, Assist(), "i1", "stance", ["for", "against"], hide_text=True)
    assert result["sentences"] == [] and "image" in result["note"]


def test_a_multi_question_scheme_is_refused():
    class Multi(Assist):
        def questions(self, name):
            return [DecisionQuestion("a", "noul", ""), DecisionQuestion("b", "noul", "")]
    assert "one-of-N" in dx.explain(CONFIG, Multi(), "i1", "stance", [])["error"]


@pytest.mark.parametrize("block, match", [({"confident": 0.5, "unsure": 0.7}, "unsure"),
                                          ({"top": 0}, "top")])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        dx.validate({"decision_assist": {"disagreement_explainer": block}})
