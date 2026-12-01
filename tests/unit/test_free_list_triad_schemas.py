"""
free_list and triad_test: what the generators hand the page, the asset
gate that loads their scripts, and the config checks `potato validate` runs.
"""

import html
import json
import re

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.registry import schema_registry


def _config(markup, attr):
    m = re.search(attr + r"='([^']*)'", markup)
    return json.loads(html.unescape(m.group(1)))


def test_free_list_markup_carries_its_options():
    markup, keys = schema_registry.generate({
        "annotation_type": "free_list", "name": "fruit", "description": "List fruit",
        "min_items": 3, "max_items": 10, "time_limit_s": 60, "label_requirement": {"required": True}})
    assert keys == []
    cfg = _config(markup, "data-free-list-config")
    assert (cfg["min_items"], cfg["max_items"], cfg["time_limit_s"]) == (3, 10, 60)
    assert cfg["allow_duplicates"] is False
    assert 'class="annotation-input free-list-input"' in markup
    assert 'validation="required"' in markup


def test_triad_markup_carries_the_domain():
    markup, _ = schema_registry.generate({
        "annotation_type": "triad_test", "name": "tri", "description": "Triads",
        "labels": ["apple", {"name": "pear"}, " lime "], "max_triads": 4})
    cfg = _config(markup, "data-triad-config")
    assert cfg["labels"] == ["apple", "pear", "lime"]
    assert cfg["max_triads"] == 4 and cfg["design"] == "auto"
    assert cfg["question"] == "Which is most different?"


def test_both_generators_carry_the_asset_marker():
    from potato.flask_server import FRONTEND_ASSET_MARKERS
    markers = FRONTEND_ASSET_MARKERS["cultural_domain"]
    for scheme in ({"annotation_type": "free_list", "name": "f", "description": "d"},
                   {"annotation_type": "triad_test", "name": "t", "description": "d", "items_field": "items"}):
        markup, _ = schema_registry.generate(scheme)
        assert any(m in markup for m in markers), scheme["annotation_type"]


@pytest.mark.parametrize("scheme, message", [
    ({"annotation_type": "free_list", "min_items": 0}, "min_items"),
    ({"annotation_type": "free_list", "min_items": 5, "max_items": 3}, "larger than max_items"),
    ({"annotation_type": "free_list", "time_limit_s": -1}, "time_limit_s"),
    ({"annotation_type": "free_list", "normalize": ["stem"]}, "normalize"),
    ({"annotation_type": "triad_test", "labels": ["a", "b"]}, "at least three"),
    ({"annotation_type": "triad_test", "labels": list("abcdefgh"), "design": "steiner"}, "1 or 3 mod 6"),
    ({"annotation_type": "triad_test", "labels": list("abc"), "items_field": "items"}, "not both"),
    ({"annotation_type": "triad_test", "items_field": "items", "design": "bibd"}, "design"),
    ({"annotation_type": "triad_test", "items_field": "items", "max_triads": 0}, "max_triads"),
])
def test_bad_configs_are_refused(scheme, message):
    scheme = {"name": "x", "description": "d", **scheme}
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme(scheme, "annotation_schemes[0]")


@pytest.mark.parametrize("scheme", [
    {"annotation_type": "free_list", "min_items": 3, "max_items": 3, "time_limit_s": 1.5,
     "normalize": ["lowercase"]},
    {"annotation_type": "free_list", "normalize": True},
    {"annotation_type": "triad_test", "labels": list("abcdefg"), "design": "steiner"},
    {"annotation_type": "triad_test", "items_field": "items", "design": "sample", "max_triads": 12},
])
def test_good_configs_pass(scheme):
    validate_single_annotation_scheme({"name": "x", "description": "d", **scheme}, "annotation_schemes[0]")


# ---------------------------------------------------------------------------
# triad_test image items
# ---------------------------------------------------------------------------

from potato.server_utils.schemas import triad_test as TT  # noqa: E402


@pytest.mark.parametrize("ref, expected", [
    ("https://example.org/a.png", "https://example.org/a.png"),
    ("http://example.org/a.png", "http://example.org/a.png"),
    ("/media/a.png", "/media/a.png"),
    ("data:image/png;base64,AAAA", "data:image/png;base64,AAAA"),
    ("a.png", "a.png"),                       # no config: nothing to resolve against
    ("javascript:alert(1)", None),
    ("JaVaScRiPt:alert(1)", None),
    ("data:text/html,<script>x</script>", None),
    ("file:///etc/passwd", None),
    ("//evil.example/a.png", None),
    ("../outside.png", None),
    ("img/../../x.png", None),
    ("a\\b.png", None),
    ("a\n.png", None),
    ("https:///nohost.png", None),
    ("", None),
    (None, None),
    (3, None),
])
def test_image_url_allows_web_and_server_paths_only(ref, expected):
    assert TT.image_url(None, ref) == expected


def test_a_file_under_media_directory_is_served_from_media():
    import os
    from tests.helpers.test_utils import create_test_directory
    task = os.path.abspath(create_test_directory("triad_images_media"))
    os.makedirs(os.path.join(task, "media"), exist_ok=True)
    open(os.path.join(task, "media", "dog.png"), "wb").close()
    config = {"task_dir": task}
    assert TT.image_url(config, "dog.png") == "/media/dog.png"
    assert TT.image_url(config, "media/dog.png") == "/media/dog.png"


def test_triad_markup_carries_images_beside_the_names():
    markup, _ = schema_registry.generate({
        "annotation_type": "triad_test", "name": "tri", "description": "Triads",
        "labels": [{"name": "dog", "image": "https://x.org/dog.png"}, "cat",
                   {"name": "owl", "image": "javascript:alert(1)"}],
        "show_names": False})
    cfg = _config(markup, "data-triad-config")
    # Names stay the identity: the design is seeded by these, unchanged.
    assert cfg["labels"] == ["dog", "cat", "owl"]
    # A refused URL is left out, so that item shows its name.
    assert cfg["images"] == {"dog": "https://x.org/dog.png"}
    assert cfg["show_names"] is False


def test_show_names_defaults_to_true():
    markup, _ = schema_registry.generate({
        "annotation_type": "triad_test", "name": "tri", "description": "Triads",
        "labels": ["a", "b", "c"]})
    cfg = _config(markup, "data-triad-config")
    assert cfg["show_names"] is True and cfg["images"] == {}


def test_images_do_not_change_the_design():
    """The seed reads names only, so adding pictures keeps every participant's triads."""
    from potato.cultural_domain.triads import design_seed, domain_items
    plain = ["dog", "cat", "owl", "emu"]
    pictured = [{"name": n, "image": f"/media/{n}.png"} for n in plain]
    assert domain_items(pictured) == plain
    assert design_seed("tri", domain_items(pictured)) == design_seed("tri", plain)


@pytest.mark.parametrize("scheme, message", [
    ({"annotation_type": "triad_test", "labels": ["a", "b", {"name": "c", "image": "javascript:x"}]},
     r"labels\[2\]\.image"),
    ({"annotation_type": "triad_test", "labels": ["a", "b", "c"], "show_names": "no"}, "show_names"),
])
def test_bad_image_configs_are_refused(scheme, message):
    scheme = {"name": "x", "description": "d", **scheme}
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme(scheme, "annotation_schemes[0]")


def test_image_labels_pass_validation_and_the_label_key_check():
    from potato.server_utils.schemas.registry import LABEL_FIELDS
    assert "image" in LABEL_FIELDS["triad_test"]
    validate_single_annotation_scheme({
        "name": "x", "description": "d", "annotation_type": "triad_test", "show_names": False,
        "labels": [{"name": n, "image": f"{n}.png"} for n in "abc"]}, "annotation_schemes[0]")


def test_items_field_images_are_resolved_for_the_page():
    config = {"annotation_schemes": [
        {"annotation_type": "triad_test", "name": "t", "description": "d", "items_field": "things"}]}
    record = {"id": "1", "things": [{"name": "oak", "image": "https://x.org/oak.jpg"},
                                   {"name": "elm", "image": "javascript:alert(1)"},
                                   "ash"]}
    out = TT.resolve_item_images(config, record)
    assert out["things"] == [{"name": "oak", "image": "https://x.org/oak.jpg"}, {"name": "elm"}, "ash"]
    # The stored item is not changed.
    assert record["things"][1]["image"] == "javascript:alert(1)"


def test_a_record_without_images_is_returned_as_it_is():
    config = {"annotation_schemes": [
        {"annotation_type": "triad_test", "name": "t", "description": "d"}]}
    record = {"items": ["a", "b", "c"]}
    assert TT.resolve_item_images(config, record) is record
