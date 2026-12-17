"""Reading a panel file into per-rater answers (machine_raters._collect_file_answers)."""

from potato.machine_raters import RaterWriteSummary, _collect_file_answers

SCHEMES = {
    "sentiment": {"annotation_type": "radio", "name": "sentiment",
                  "labels": ["positive", "negative"]},
    "topics": {"annotation_type": "multiselect", "name": "topics",
               "labels": ["a", "b", "c"]},
}


def _collect(rows, rater="m1"):
    summary = RaterWriteSummary()
    answers, covered, _ = _collect_file_answers(rows, rater, SCHEMES, summary)
    return answers, covered, summary


def test_rows_of_another_rater_are_skipped():
    answers, covered, _ = _collect([
        {"id": "i1", "schema": "sentiment", "label": "positive", "annotator": "m2"}])
    assert answers == {}
    assert covered == []


def test_one_row_per_ticked_label_makes_one_multiselect_answer():
    answers, _, summary = _collect([
        {"id": "i1", "schema": "topics", "label": "a"},
        {"id": "i1", "schema": "topics", "label": "c"}])
    assert answers["i1"]["topics"] == ["a", "c"]
    assert not summary.get("duplicates")


def test_a_second_radio_row_is_a_duplicate_not_a_refusal():
    answers, _, summary = _collect([
        {"id": "i1", "schema": "sentiment", "label": "positive"},
        {"id": "i1", "schema": "sentiment", "label": "negative"}])
    assert answers["i1"]["sentiment"] == "negative"
    assert summary.get("duplicates") == 1
    assert not summary.get("problems")
