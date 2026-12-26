"""One label matcher for every feature that reads a model's answer.

The LLM judge, the labeling engine, in-context labeling and Solo Mode each had
their own matcher, so the same reply named a label in one feature and nothing
in another: "4.0" was the rating "4" to the judge and no answer to the
engine. They now all call ``server_utils.label_match``.
"""
import pytest

from potato.ai.icl_prompt_builder import ICLPromptBuilder
from potato.ai.judge import _fuzzy_match_label
from potato.labeling_engine.schemes import normalize_label
from potato.server_utils.label_match import find_named_label, match_label
from potato.solo_mode.uncertainty.sampling_diversity import SamplingDiversityEstimator

RATINGS = ["1", "2", "3", "4", "5"]

CASES = [
    ("4.0", RATINGS, "4"),
    ("Incorrect.", ["correct", "incorrect"], "incorrect"),
    ("not_relevant", ["relevant", "not relevant"], "not relevant"),
    ("‏نعم", ["نعم", "لا"], "نعم"),
    ("सही_उत्तर", ["सही उत्तर", "गलत उत्तर"], "सही उत्तर"),
    ("unknown", ["yes", "no"], None),
]


def _sampling_matcher():
    est = SamplingDiversityEstimator.__new__(SamplingDiversityEstimator)
    return est._normalize_label


@pytest.mark.parametrize("raw,labels,want", CASES)
def test_every_feature_reads_a_reply_the_same_way(raw, labels, want):
    builder = ICLPromptBuilder.__new__(ICLPromptBuilder)
    readers = {
        "match_label": match_label,
        "judge": _fuzzy_match_label,
        "labeling engine": normalize_label,
        "in-context labeling": builder._fuzzy_match_label,
        "solo sampling": _sampling_matcher(),
    }
    got = {name: read(raw, labels) for name, read in readers.items()}
    assert got == {name: want for name in readers}


def test_engine_keeps_refusing_structured_values():
    assert normalize_label(["positive"], ["positive", "negative"]) is None
    assert normalize_label({"label": "positive"}, ["positive", "negative"]) is None
    assert normalize_label(None, ["positive", "negative"]) is None
    assert normalize_label("   ", ["positive", "negative"]) is None


class TestFindNamedLabel:

    def test_a_markdown_bullet_is_not_the_label_minus(self):
        text = "- The tone is upbeat\n- No complaints"
        assert find_named_label(text, ["+", "-"]) is None
        assert find_named_label("  * item\n  - item", ["-", "*"]) is None

    def test_a_range_is_not_the_label_minus(self):
        assert find_named_label("Score 3 - 5", ["+", "-"]) is None

    def test_a_standalone_symbol_is_still_found(self):
        assert find_named_label("The sentiment is -", ["+", "-"]) == "-"
        assert find_named_label("Answer: +", ["+", "-"]) == "+"
        assert find_named_label("- The tone is upbeat. Verdict: +", ["+", "-"]) == "+"
        # A bare one-symbol reply is the commonest answer for a +/- scheme.
        assert find_named_label("+", ["+", "-"]) == "+"
        assert find_named_label("-", ["+", "-"]) == "-"
        assert find_named_label("Answer:\n+", ["+", "-"]) == "+"
        assert find_named_label("  -  \n", ["+", "-"]) == "-"

    def test_word_labels_at_the_start_of_a_line_still_count(self):
        assert find_named_label("positive\nbecause it is upbeat",
                                ["positive", "negative"]) == "positive"
