"""tap_along: settings checks, saved-answer checks and the per-item audio URL."""

import pytest
from bs4 import BeautifulSoup

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.tap_along import answer_problem, mark_tap_along, tap_types

SCHEME = {"annotation_type": "tap_along", "name": "beats", "description": "d",
          "tap_types": [{"name": "beat", "key": "space"}, {"name": "downbeat", "key": "d"}]}


def test_keys_are_normalized():
    assert tap_types(SCHEME) == [{"name": "beat", "key": " "}, {"name": "downbeat", "key": "d"}]
    assert tap_types({"name": "x"}) == [{"name": "tap", "key": " "}]


@pytest.mark.parametrize("change", [
    {"tap_types": []}, {"tap_types": [{"key": "a"}]}, {"tap_types": [{"name": "a", "key": "ab"}]},
    {"tap_types": [{"name": "a", "key": "x"}, {"name": "a", "key": "y"}]},
    {"tap_types": [{"name": "a", "key": "x"}, {"name": "b", "key": "X"}]},
    {"min_taps": -1}, {"allow_restart": "no"},
])
def test_bad_settings_are_refused(change):
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(dict(SCHEME, **change), "annotation_schemes[0]")


@pytest.mark.parametrize("value, ok", [
    ('{"taps": [{"t": 0.5, "type": "beat"}], "duration": 4}', True),
    ('{"taps": [{"t": 9, "type": "beat"}], "duration": 4}', False),     # after the end
    ('{"taps": [{"t": -1, "type": "beat"}]}', False),
    ('{"taps": [{"t": 1, "type": "snare"}]}', False),
    ('{"taps": "x"}', False), ("nope", False),
])
def test_saved_answers_are_checked(value, ok):
    assert (answer_problem(SCHEME, value) is None) is ok


def test_min_taps_is_checked_on_save():
    assert answer_problem(dict(SCHEME, min_taps=2), '{"taps": [{"t": 1, "type": "beat"}]}')


def test_the_audio_url_goes_on_the_form():
    soup = BeautifulSoup('<form data-schema-name="beats"></form>', "html.parser")
    mark_tap_along(soup, {"annotation_schemes": [dict(SCHEME, source_field="audio")]},
                   {"audio": "https://x.org/a.wav"})
    assert soup.form["data-audio-url"] == "https://x.org/a.wav"
    mark_tap_along(soup, {"annotation_schemes": [dict(SCHEME, source_field="audio")]},
                   {"audio": "javascript:alert(1)"})
    assert not soup.form.has_attr("data-audio-url")


@pytest.mark.parametrize("value", [
    '{"taps": [{"t": 1e300, "type": "beat"}]}',                       # no duration: still bounded
    '{"taps": [{"t": 2, "type": "beat"}, {"t": 1, "type": "beat"}]}',  # out of order
    '{"taps": [], "plays": -5}', '{"taps": [], "plays": "lots"}', '{"taps": [], "extra": "x"}',
    '{"taps": [{"t": 1, "type": "beat", "x": 1}]}',
    '{"taps": [' + ",".join(['{"t": 1, "type": "beat"}'] * 20001) + ']}',
])
def test_bounds_order_and_shape(value):
    assert answer_problem(SCHEME, value)
