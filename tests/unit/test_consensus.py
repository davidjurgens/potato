"""One definition of the same answer, and of a settled item (potato/consensus.py)."""

from potato.consensus import NOTHING, answer_key, settle, source_name

RADIO = {"annotation_type": "radio", "name": "s"}
MULTI = {"annotation_type": "multiselect", "name": "m"}
TEXT = {"annotation_type": "text", "name": "t"}
NUMBER = {"annotation_type": "number", "name": "n"}
SLIDER = {"annotation_type": "slider", "name": "sl"}
MATRIX = {"annotation_type": "multirate", "name": "mr"}


class TestAnswerKey:
    def test_a_stored_choice_matches_a_bare_decision(self):
        assert answer_key(RADIO, {"favor": "favor"}) == answer_key(RADIO, "favor")

    def test_multiselect_is_a_set(self):
        assert answer_key(MULTI, {"b": "b", "a": "a"}) == answer_key(MULTI, ["a", "b"])

    def test_stored_text_matches_the_decisions_text(self):
        # The stored form is {"text_box": "a"}; read as a label set it was
        # {"text_box"}, so every text answer scored wrong.
        assert answer_key(TEXT, {"text_box": "a"}) == answer_key(TEXT, "a") == "a"

    def test_numbers_compare_as_numbers(self):
        assert answer_key(NUMBER, {"number": "1"}) == answer_key(NUMBER, "1.0")
        assert answer_key(SLIDER, {"slider": "8"}) == answer_key(SLIDER, 8)
        assert answer_key(NUMBER, "1") != answer_key(NUMBER, "2")

    def test_a_matrix_compares_rows_and_their_columns(self):
        a = answer_key(MATRIX, {"r1": "low", "r2": "high"})
        b = answer_key(MATRIX, {"r1": "high", "r2": "high"})
        assert a != b

    def test_no_answer_is_empty(self):
        assert answer_key(RADIO, {}) == answer_key(TEXT, "") == ""


SCHEMES = {"s": RADIO, "t": TEXT}


class TestSettle:
    def test_unanimous(self):
        labels, voters = settle({"a": {"s": "x"}, "b": {"s": "x"}}, SCHEMES)
        assert labels == {"s": "x"} and voters == {"a", "b"}

    def test_majority_settles_a_one_answer_scheme_only_under_the_rule(self):
        votes = {"a": {"s": "x"}, "b": {"s": "x"}, "c": {"s": "y"}}
        assert settle(votes, SCHEMES) is None
        assert settle(votes, SCHEMES, "majority")[0] == {"s": "x"}

    def test_a_split_text_scheme_leaves_the_whole_item_unsettled(self):
        # The export used to settle the radio and leave the text split; the
        # server settles the item whole.
        votes = {"a": {"s": "x", "t": "p"}, "b": {"s": "x", "t": "q"},
                 "c": {"s": "y", "t": "p"}}
        assert settle(votes, SCHEMES, "majority") is None

    def test_one_rater_settles_nothing(self):
        assert settle({"a": {"s": "x"}}, SCHEMES) is None

    def test_nothing_here_is_an_answer(self):
        assert settle({"a": {"s": NOTHING}, "b": {"s": NOTHING}}, SCHEMES)[0] == {"s": NOTHING}

    def test_source_names(self):
        assert source_name("majority", {"machine"}) == "majority_machine"
        assert source_name("unanimous", {"human"}) == "unanimous"
        assert source_name("unanimous", {"human", "machine"}) == "unanimous_mixed"
