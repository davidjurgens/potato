"""Radio options with pictures (`image` on a label).

Pictorial response formats, such as the Inclusion of Other in the Self
scale's seven pairs of circles, need the picture to be the option. A label
with `image` shows the picture above its text; `image_alt` describes the
picture for a screen reader, falling back to the label text. The URL goes
through the same check as item images, so a `javascript:` URL is refused.
"""

from potato.server_utils.schemas.registry import schema_registry
from potato.survey_instruments import get_instrument


def render(labels, **extra):
    scheme = {"annotation_type": "radio", "name": "pic", "description": "Pick one", "labels": labels, **extra}
    html, _keys = schema_registry.generate(scheme)
    return html


def test_an_image_label_shows_its_picture_with_alt_text():
    html = render([{"name": "1", "image": "/static/survey_assets/ios/ios-1.svg", "image_alt": "No overlap"},
                   {"name": "2", "image": "/static/survey_assets/ios/ios-2.svg", "image_alt": "Some overlap"}])
    assert 'src="/static/survey_assets/ios/ios-1.svg"' in html
    assert 'alt="No overlap"' in html
    assert "shadcn-radio-options pictorial" in html
    assert html.count("shadcn-radio-option has-image") == 2
    # The stored value is still the label name.
    assert 'value="1"' in html and 'value="2"' in html


def test_alt_falls_back_to_the_label_text():
    html = render([{"name": "a", "displayed_label": "Apart", "image": "/static/x.svg"}])
    assert 'alt="Apart"' in html


def test_alt_text_is_escaped():
    html = render([{"name": "a", "image": "/static/x.svg", "image_alt": '"><script>alert(1)</script>'}])
    assert "<script>alert(1)" not in html


def test_a_disallowed_url_is_shown_as_text():
    html = render([{"name": "a", "image": "javascript:alert(1)"}, {"name": "b"}])
    assert "javascript:alert" not in html
    assert "<img" not in html


def test_a_plain_radio_is_unchanged():
    html = render(["yes", "no"])
    assert "pictorial" not in html and "has-image" not in html and "<img" not in html


def test_ios_renders_its_seven_pictures():
    q = dict(get_instrument("ios")["questions"][0])
    html, _ = schema_registry.generate(q)
    assert html.count("<img") == 7
    for n in range(1, 8):
        assert f"/static/survey_assets/ios/ios-{n}.svg" in html
        assert f'value="{n}"' in html


def test_a_relative_image_is_served_from_the_media_directory(tmp_path, monkeypatch):
    """`image: closeness/one.svg` names a file in the project's media
    directory; emitting it as-is resolved against the page and 404ed."""
    from potato.server_utils.schemas import radio
    media = tmp_path / "media" / "closeness"
    media.mkdir(parents=True)
    (media / "one.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    monkeypatch.setattr(radio, "config", {"task_dir": str(tmp_path), "media_directory": str(tmp_path / "media")})
    html = render([{"name": "1", "image": "closeness/one.svg"}])
    assert 'src="/media/closeness/one.svg"' in html


def test_refused_images_do_not_make_a_picture_layout():
    html = render([{"name": "a", "image": "javascript:alert(1)"}, {"name": "b", "image": "../x.svg"}])
    assert "pictorial" not in html and "<img" not in html
