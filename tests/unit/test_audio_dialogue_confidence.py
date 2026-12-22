"""audio_dialogue `highlight_low_confidence`: show ASR confidence on the transcript.

Word-level confidence was kept from every ASR format Potato reads and shown
nowhere. These tests pin the display: which words get marked, that marking
does not change the text span offsets are measured against, and that the
turn badge adds no text node inside the span-target container.
"""

import html as html_lib
import re

import pytest

from potato.server_utils.config_module import (ConfigValidationError,
                                               _validate_display_options)
from potato.server_utils.displays import display_registry
from potato.server_utils.displays.audio_dialogue_display import mark_low_confidence_words

TEXT = "Hello, world. I think so."
WORDS = [
    {"word": " Hello", "start": 0.0, "end": 0.4, "confidence": 0.31},
    {"word": "world", "start": 0.5, "end": 0.9, "confidence": 0.95},
    {"word": "I", "start": 1.0, "end": 1.1, "confidence": 0.97},
    {"word": "think", "start": 1.1, "end": 1.4, "confidence": 0.42},
    {"word": "so", "start": 1.4, "end": 1.6},            # no score: never marked
]

DATA = {
    "audio": "ep.mp3",
    "turns": [
        {"turn_id": "t0", "speaker": "host", "start": 0.0, "end": 1.6,
         "text": TEXT, "words": WORDS, "confidence": 0.55},
        {"turn_id": "t1", "speaker": "guest", "start": 1.6, "end": 3.0,
         "text": "Clear as day.", "confidence": 0.98},
    ],
}


def _render(options=None, span_target=True, data=None):
    field = {"key": "conversation", "type": "audio_dialogue",
             "span_target": span_target, "display_options": options or {}}
    return display_registry.render("audio_dialogue", field, data or DATA)


def _text_content(fragment: str) -> str:
    return html_lib.unescape(re.sub(r"<[^>]+>", "", fragment))


def _ad_texts(page: str):
    return re.findall(r'<span class="ad-text"[^>]*>(.*?)</span>\s*\n', page, re.S)


class TestMarking:
    def test_marks_only_words_under_the_threshold(self):
        out, n = mark_low_confidence_words(TEXT, WORDS, 0.6)
        assert n == 2
        assert re.findall(r"<mark[^>]*>(.*?)</mark>", out) == ["Hello", "think"]

    def test_text_content_is_unchanged(self):
        """Span offsets count textContent, so the marks must add none."""
        out, _ = mark_low_confidence_words(TEXT, WORDS, 0.99)
        assert _text_content(out) == TEXT

    def test_escapes_text_inside_and_outside_marks(self):
        out, n = mark_low_confidence_words(
            "a <b> & c", [{"word": "<b>", "confidence": 0.1}], 0.5)
        assert n == 1 and "<b>" not in out.replace("<mark", "").replace("</mark>", "")
        assert _text_content(out) == "a <b> & c"

    def test_a_word_not_in_the_text_is_skipped(self):
        out, n = mark_low_confidence_words(
            "the cat", [{"word": "dog", "confidence": 0.1},
                        {"word": "cat", "confidence": 0.1}], 0.5)
        assert n == 1 and ">cat</mark>" in out

    def test_whole_words_only(self):
        """'I' must not be found inside 'think'."""
        out, n = mark_low_confidence_words(
            "think", [{"word": "I", "confidence": 0.1}], 0.5)
        assert n == 0 and "<mark" not in out

    @pytest.mark.parametrize("bad", [-1, 1.5, 85, float("nan"), "0.1", True])
    def test_a_score_outside_zero_to_one_is_no_score(self, bad):
        """-1 was marked and titled "-100%"."""
        out, n = mark_low_confidence_words("the cat", [{"word": "cat", "confidence": bad}], 0.5)
        assert n == 0 and "<mark" not in out

    @pytest.mark.parametrize("key", ["score", "probability", "conf"])
    def test_vendor_score_keys_are_read(self, key):
        out, n = mark_low_confidence_words("the cat", [{"word": "cat", key: 0.2}], 0.5)
        assert n == 1

    def test_off_without_a_threshold(self):
        out, n = mark_low_confidence_words(TEXT, WORDS, None)
        assert n == 0 and out == html_lib.escape(TEXT)


class TestRender:
    def test_off_by_default(self):
        page = _render()
        assert "ad-lowconf" not in page
        assert "ad-confidence-note" not in page
        assert "ad-conf-badge" not in page

    def test_marks_words_and_keeps_turn_text(self):
        page = _render({"highlight_low_confidence": 0.6})
        texts = _ad_texts(page)
        assert len(texts) == 2
        assert texts[0].count("<mark") == 2
        assert _text_content(texts[0]) == TEXT
        assert "<mark" not in texts[1]

    def test_low_turn_gets_a_badge_with_no_text_node(self):
        page = _render({"highlight_low_confidence": 0.6})
        badges = re.findall(r'<span class="ad-conf-badge"[^>]*>(.*?)</span>', page)
        assert badges == [""], "one badge, drawn as pseudo-content"
        assert 'data-label="ASR 55%"' in page
        assert page.count("ad-lowconf-turn") == 1

    def test_an_out_of_range_turn_score_gets_no_badge(self):
        data = {"audio": "ep.mp3", "turns": [
            {"turn_id": "t0", "speaker": "host", "start": 0, "end": 1,
             "text": "Hi.", "confidence": -1}]}
        assert "ad-conf-badge" not in _render({"highlight_low_confidence": 0.6}, data=data)

    def test_note_sits_outside_the_span_target(self):
        page = _render({"highlight_low_confidence": 0.6})
        note_at = page.index("ad-confidence-note")
        assert note_at < page.index('class="text-content')
        assert "2 words and 1 turn below 60% recogniser confidence are marked" in page

    def test_nothing_under_threshold_means_no_note(self):
        page = _render({"highlight_low_confidence": 0.2})
        assert "ad-confidence-note" not in page and "<mark" not in page

    @pytest.mark.parametrize("bad", [5, 0, -0.1, True, "0.6"])
    def test_an_unusable_flat_threshold_marks_nothing(self, bad):
        field = {"key": "conversation", "type": "audio_dialogue",
                 "highlight_low_confidence": bad}
        page = display_registry.render("audio_dialogue", field, DATA)
        assert "<mark" not in page


class TestConfigValidation:
    @pytest.mark.parametrize("bad", [0, 1.5, -1, True, "0.6"])
    def test_rejects(self, bad):
        with pytest.raises(ConfigValidationError, match="highlight_low_confidence"):
            _validate_display_options(
                "audio_dialogue", {"highlight_low_confidence": bad}, "f")

    @pytest.mark.parametrize("good", [0.6, 1, None])
    def test_accepts(self, good):
        _validate_display_options("audio_dialogue", {"highlight_low_confidence": good}, "f")
