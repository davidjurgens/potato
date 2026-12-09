"""Where to look in long documents (AI assistance wave 3, idea 14): paragraph
splitting, ranking, the strip's gates, the record and coverage."""

from unittest.mock import patch

import pytest

from potato.ai import where_to_look as wtl
from potato.ai.decision_endpoint import DecisionAnswer
from potato.ai.exposure import exposures

SCHEME = {"name": "stance", "annotation_type": "radio", "labels": ["for", "against"],
          "description": "Does the author support the policy?"}
PARAGRAPHS = ["Opening remarks about the weather.", "The author says the policy is a mistake.",
              "A list of committee members.", "They call for its repeal next year.",
              "Closing pleasantries."]
TEXT = "\n\n".join(PARAGRAPHS)


class Endpoint:
    def __init__(self):
        self.calls = []

    def decide_batch(self, states, questions):
        self.calls.append((states, questions))
        return [[DecisionAnswer(questions[0].id, None, 0, {"yes": p, "no": 1 - p})]
                for p in (0.1 if "policy" not in s and "repeal" not in s else
                          (0.9 if "mistake" in s else 0.7) for s in states)]


class Assist:
    model_version = "laya:test"

    def __init__(self, text=TEXT):
        self.text, self._endpoint = text, Endpoint()

    def _text(self, iid):
        return self.text

    def endpoint(self):
        return self._endpoint


class State:
    def __init__(self):
        self.instance_id_to_behavioral_data = {}


def _config(**extra):
    return {"annotation_schemes": [SCHEME],
            "decision_assist": {"enabled": True, "where_to_look": {
                "enabled": True, "schemes": ["stance"], "top": 2, **extra}}}


@pytest.fixture(autouse=True)
def plain():
    wtl._cache.clear()
    with patch("potato.assist_holdout.is_quality_control_item", lambda iid: False), \
            patch("potato.assist_holdout.assist_withheld", lambda c, u, i: i == "held"):
        yield


def test_paragraphs_split_on_blank_lines():
    assert wtl.paragraphs("a\nb\n\n  \nc\n\n\n d ") == ["a\nb", "c", "d"]


def test_the_top_paragraphs_are_marked_in_document_order_and_recorded():
    state = State()
    result = wtl.strip(_config(), state, "u1", "i1", "stance", Assist())
    assert [m["index"] for m in result["marks"]] == [1, 3]
    assert result["marks"][0]["snippet"] == PARAGRAPHS[1]
    [record] = exposures(state, "i1", "where_to_look")
    assert record["marked"] == [1, 3] and record["paragraphs"] == 5
    assert record["timing"] == "before_answer"


def test_the_question_names_the_scheme_description_and_is_asked_once_per_item():
    assist = Assist()
    wtl.strip(_config(), State(), "u1", "i1", "stance", assist)
    wtl.strip(_config(), State(), "u1", "i1", "stance", assist)
    [(states, [question])] = assist._endpoint.calls
    assert states == PARAGRAPHS and "support the policy" in question.text
    assert question.kind == "noul"


def test_a_short_item_gets_no_strip_and_no_record():
    state = State()
    assist = Assist("One paragraph.\n\nTwo.")
    assert wtl.strip(_config(), state, "u1", "i1", "stance", assist)["marks"] == []
    assert assist._endpoint.calls == [] and exposures(state, "i1") == []


@pytest.mark.parametrize("iid, scheme", [("held", "stance"), ("i1", "other")])
def test_held_out_pairs_and_unlisted_schemes_get_nothing(iid, scheme):
    assist = Assist()
    assert wtl.strip(_config(), State(), "u1", iid, scheme, assist)["marks"] == []
    assert assist._endpoint.calls == []


def test_coverage_keeps_the_largest_share():
    state = State()
    wtl.strip(_config(), state, "u1", "i1", "stance", Assist())
    assert wtl.record_coverage(state, "i1", "stance", 0.6)
    assert wtl.record_coverage(state, "i1", "stance", 0.4)
    assert exposures(state, "i1", "where_to_look")[0]["coverage"] == 0.6
    assert not wtl.record_coverage(state, "i1", "other", 0.9)


@pytest.mark.parametrize("block, match", [
    ({"enabled": True, "schemes": []}, "must list"),
    ({"enabled": True, "schemes": ["nope"]}, "not an annotation scheme"),
    ({"enabled": True, "schemes": ["stance"], "top": 0}, "top"),
])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        wtl.validate({"annotation_schemes": [SCHEME], "decision_assist": {"where_to_look": block}})


def test_a_before_answer_strip_keeps_the_item_out_of_the_reference_monitor():
    from potato.reference_monitor import counted_answer
    state = State()
    wtl.strip(_config(), state, "u1", "i1", "stance", Assist())
    with patch("potato.ai.second_look.saved_answer", lambda *a: "for"):
        assert counted_answer(_config(), "u1", "i1", state, SCHEME) is None


class ChoiceAssist(Assist):
    """A model the scheme's own question can be asked of, one paragraph at a time."""

    def questions(self, name):
        from potato.ai.decision_endpoint import DecisionQuestion
        return [DecisionQuestion("stance", "choice", "", ["for", "against"])]

    def endpoint(self):
        assist = self

        class Choice:
            def decide_batch(self, states, questions):
                assist.asked = questions
                return [[DecisionAnswer("stance", "against", 0.5,
                                        {"against": p, "for": 1 - p})]
                        for p in (0.97 if "mistake" in s else 0.85 if "repeal" in s else 0.5
                                  for s in states)]
        return Choice()


def test_a_scheme_the_model_answers_as_one_question_ranks_paragraphs_by_how_decisive_they_are():
    assist = ChoiceAssist()
    order = wtl.rank(_config(), assist, "i1", "stance")
    assert order[:2] == [1, 3]
    assert assist.asked[0].kind == "choice"


def test_decisiveness_is_one_for_certainty_and_zero_for_an_even_split():
    assert wtl.decisiveness({"a": 1.0, "b": 0.0}) == pytest.approx(1.0)
    assert wtl.decisiveness({"a": 0.5, "b": 0.5}) == pytest.approx(0.0)
