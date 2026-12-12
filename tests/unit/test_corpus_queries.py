"""
Phrase matching, transcript turns and speaker counting for keyword in
context, word frequency and auto-coding (potato.codebook.corpus).

The offsets matter: an auto-code run writes them as spans, so a match that
starts mid-word or runs past the speaker's turn lands on the wrong words.
"""

from potato.codebook.corpus import (find_phrase, find_turns, phrase_pattern,
                                    speakers, without_speakers)

T = "Interviewer: How was it?\nPat: The commute was long.  \n[3] pat:  Commuting is hard.\nPAT:No colon space"


def _texts(text, spans):
    return [text[s:e] for s, e in spans]


def test_phrase_words_match_as_prefixes_in_order():
    p = phrase_pattern("commut")
    assert _texts(T, find_phrase(T, p)) == ["commute", "Commuting"]
    p = phrase_pattern("the  commute!")
    assert _texts(T, find_phrase(T, p)) == ["The commute"]


def test_phrase_starts_at_a_word_boundary():
    assert find_phrase("recommute commute", phrase_pattern("commute")) == [(10, 17)]


def test_empty_or_punctuation_only_query_matches_nothing():
    assert phrase_pattern("") is None and phrase_pattern("?!") is None


def test_regex_characters_are_literal():
    text = "a.b a+b"
    assert _texts(text, find_phrase(text, phrase_pattern("a+b"))) == ["a.b", "a+b"]


def test_turns_cover_the_words_not_the_name():
    assert _texts(T, find_turns(T, "pat")) == ["The commute was long.", "Commuting is hard."]
    assert find_turns(T, "Nobody") == [] and find_turns(T, "  ") == []


def test_speakers_are_counted_case_insensitively():
    assert dict(speakers([T, "Pat: again"])) == {"Interviewer": 1, "Pat": 3}


def test_without_speakers_keeps_only_the_words():
    assert without_speakers("Pat: hello there\nnot a turn") == "hello there\nnot a turn"


def test_a_long_line_of_spaces_does_not_backtrack():
    import time
    t = time.perf_counter()
    assert find_turns(" " * 20000 + "x", "x") == []
    assert speakers([" " * 20000 + "x"]) == []
    assert time.perf_counter() - t < 0.5
