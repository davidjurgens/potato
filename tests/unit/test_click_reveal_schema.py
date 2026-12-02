"""click_reveal: settings checks and the per-item image URL."""

import pytest
from bs4 import BeautifulSoup

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.click_reveal import generate_click_reveal_layout, mark_click_reveal

SCHEME = {"annotation_type": "click_reveal", "name": "attention", "description": "d"}


def test_defaults_validate_and_render():
    validate_single_annotation_scheme(dict(SCHEME), "annotation_schemes[0]")
    html, _ = generate_click_reveal_layout(dict(SCHEME))
    assert 'data-source-field="image"' in html and "click-reveal-canvas" in html


@pytest.mark.parametrize("change", [{"radius": 0}, {"radius": 0.9}, {"max_clicks": 0},
                                    {"max_clicks": 2.5}, {"min_clicks": 5, "max_clicks": 3},
                                    {"blur": True}, {"source_field": ""}])
def test_bad_settings_are_refused(change):
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(dict(SCHEME, **change), "annotation_schemes[0]")


@pytest.mark.parametrize("url, kept", [("/media/a.png", True), ("https://x.org/a.jpg", True),
                                       ("javascript:alert(1)", False), ("//evil/x.png", False),
                                       (None, False)])
def test_the_item_image_url_is_put_on_the_form_when_safe(url, kept):
    soup = BeautifulSoup('<form data-schema-name="attention" data-image-url="/old.png"></form>',
                         "html.parser")
    mark_click_reveal(soup, {"annotation_schemes": [SCHEME]}, {"image": url})
    assert soup.form.get("data-image-url") == (url if kept else None)


@pytest.mark.parametrize("value, ok", [
    ('{"clicks": [{"x": 0.5, "y": 0.5, "t": 10}]}', True),
    ('{"clicks": []}', True),
    ("not json", False),
    ("[1, 2]", False),
    ('{"clicks": [{"x": 1.5, "y": 0.5, "t": 10}]}', False),
    ('{"clicks": [{"x": 0.5, "y": 0.5, "t": -1}]}', False),
    ('{"clicks": [{"x": "a", "y": 0.5, "t": 1}]}', False),
    ('{"clicks": [' + ",".join(['{"x": 0.1, "y": 0.1, "t": 1}'] * 4) + ']}', False),
])
def test_saved_answers_are_checked(value, ok):
    from potato.server_utils.schemas.click_reveal import answer_problem
    assert (answer_problem(dict(SCHEME, max_clicks=3), value) is None) is ok
