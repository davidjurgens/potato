"""Where a model's quote lands in the item's text (potato/codebook/suggest.py)."""

from potato.codebook.suggest import _occurrences


def test_case_folding_does_not_shift_offsets():
    # "İ".lower() is two code points; searching a lowered copy moved every
    # later match one character left.
    text = "Zeal. The cat. İstanbul is big. The cat. \U0001F600 end"
    [(start, end)] = _occurrences(text, "big. the cat")
    assert text[start:end] == "big. The cat"


def test_every_occurrence_is_returned_in_order():
    text = "The cat sat. The cat ran."
    assert _occurrences(text, "The cat") == [(0, 7), (13, 20)]


def test_whitespace_runs_match():
    text = "copay   went\nup"
    [(start, end)] = _occurrences(text, "copay went up")
    assert text[start:end] == "copay   went\nup"


def test_absent_and_empty_quotes():
    assert _occurrences("abc", "xyz") == []
    assert _occurrences("abc", "  ") == []
