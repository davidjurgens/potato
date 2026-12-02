"""cursor_reveal: settings checks, saved-answer checks and the per-item text."""

import json
import re

import pytest
from bs4 import BeautifulSoup

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.cursor_reveal import answer_problem, mark_cursor_reveal

SCHEME = {"annotation_type": "cursor_reveal", "name": "reading", "description": "d"}
GOOD = {"words": ["a", "b"], "samples": [[0, 0.1, 0.5, 0], [20, 0.6, 0.5, 1], [40, 0.9, 0.5, -1]],
        "dwell": [20, 20]}


@pytest.mark.parametrize("change", [{"radius": 1}, {"blur": 100}, {"sample_ms": 0},
                                    {"radius": True}, {"source_field": ""}])
def test_bad_settings_are_refused(change):
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(dict(SCHEME, **change), "annotation_schemes[0]")


@pytest.mark.parametrize("change, ok", [
    ({}, True),
    ({"samples": [[20, 0.1, 0.5, 0], [0, 0.6, 0.5, 1]]}, False),     # out of time order
    ({"samples": [[0, 1.5, 0.5, 0]]}, False),
    ({"samples": [[0, 0.5, 0.5, 2]]}, False),                        # no word 2
    ({"samples": [[0, 0.5, 0.5]]}, False),
    ({"dwell": [1]}, False), ({"dwell": [1, -1]}, False),
])
def test_saved_answers_are_checked(change, ok):
    assert (answer_problem(SCHEME, json.dumps(dict(GOOD, **change))) is None) is ok


def test_the_text_goes_on_the_form():
    soup = BeautifulSoup('<form data-schema-name="reading"></form>', "html.parser")
    mark_cursor_reveal(soup, {"item_properties": {"text_key": "text"}, "annotation_schemes": [SCHEME]},
                       {"text": "Pisica <b>neagră</b>"})
    assert soup.form["data-reveal-text"] == "Pisica <b>neagră</b>"   # an attribute: escaped, shown as text


@pytest.mark.parametrize("change", [
    {"words": [1, None]}, {"words": ["a", "b" * 600]}, {"samples": []},
    {"samples": [[0, 0.5, 0.5, 0.5]]}, {"dwell": [1e300, 0]}, {"extra": 1},
])
def test_malformed_answers_are_refused(change):
    assert answer_problem(SCHEME, json.dumps(dict(GOOD, **change)))


def test_the_words_must_be_the_items_text():
    item = {"text": "a b"}
    assert answer_problem(SCHEME, json.dumps(GOOD), item, "text") is None
    assert answer_problem(SCHEME, json.dumps(dict(GOOD, words=["x", "y"])), item, "text")


SAMPLES = ["﻿The cat﻿sat", "a\u0085b c", "x\x1cy z", "tab\there  two\r\nlines",
           "　wide space em", "emoji 🐈 cjk 猫が"]


@pytest.mark.parametrize("text", SAMPLES)
def test_the_server_splits_words_as_the_page_does(text):
    """The page's split, run in node, gives the words the server expects;
    a BOM in the text used to make every honest save fail."""
    import shutil
    import subprocess
    from pathlib import Path
    from potato.server_utils.schemas.cursor_reveal import WORD_SEPARATORS, split_words
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    js = Path(__file__).resolve().parents[2] / "potato" / "static" / "cursor-reveal.js"
    pattern = re.search(r"\.split\(/(\[[^/]+\]\+)/\)", js.read_text()).group(1)
    out = subprocess.run(["node", "-e", f"process.stdout.write(JSON.stringify("
                          f"JSON.parse(process.argv[1]).split(/{pattern}/).filter(Boolean)))",
                          json.dumps(text)], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == split_words(text)
    answer = dict(GOOD, words=split_words(text), dwell=[0] * len(split_words(text)),
                  samples=[[0, 0.5, 0.5, -1]])
    assert answer_problem(SCHEME, json.dumps(answer), {"text": text}, "text") is None
    assert WORD_SEPARATORS


class TestFinishButton:
    SCHEME = dict(SCHEME, finish_button=True)

    def test_the_button_renders_with_its_text(self):
        from potato.server_utils.schemas.cursor_reveal import generate_cursor_reveal_layout
        html, _ = generate_cursor_reveal_layout(dict(self.SCHEME, finish_button="Done <reading>"))
        assert 'class="cursor-reveal-finish">Done &lt;reading&gt;</button>' in html
        plain, _ = generate_cursor_reveal_layout(SCHEME)
        assert "cursor-reveal-finish" not in plain

    def test_an_unfinished_reading_is_refused(self):
        assert answer_problem(self.SCHEME, json.dumps(GOOD))
        assert answer_problem(self.SCHEME, json.dumps(dict(GOOD, finished=True))) is None
        assert answer_problem(SCHEME, json.dumps(dict(GOOD, finished=False)))

    @pytest.mark.parametrize("extra", [{"finish_button": 1}, {"finish_button": "  "},
                                       {"hide_after_finish": True},
                                       {"finish_button": True, "hide_after_finish": "no"}])
    def test_settings_are_checked(self, extra):
        from potato.server_utils.schemas.cursor_reveal import settings_problem
        assert settings_problem(dict(SCHEME, **extra))


def test_finished_needs_a_finish_button():
    assert answer_problem(SCHEME, json.dumps(dict(GOOD, finished=True)))
