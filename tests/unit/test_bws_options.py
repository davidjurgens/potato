"""BWS over each item's own options (options_field)."""

import pytest

from potato.server_utils.bws_options import bws_items_of, pool_items
from potato.server_utils.config_module import (
    ConfigValidationError, _validate_bws_scheme_has_config, validate_single_annotation_scheme)

SCHEME = {"annotation_type": "bws", "name": "quality", "description": "Best and worst",
          "options_field": "translations", "tuple_size": 4}
CONFIG = {"item_properties": {"id_key": "id", "text_key": "text"}, "annotation_schemes": [SCHEME]}


def test_string_options_become_a_tuple_scored_per_item():
    items = bws_items_of({"id": "p1", "translations": ["one", "two", "three"]}, CONFIG)
    assert items == [
        {"source_id": "p1#A", "text": "one", "position": "A"},
        {"source_id": "p1#B", "text": "two", "position": "B"},
        {"source_id": "p1#C", "text": "three", "position": "C"}]


def test_object_options_keep_their_id_across_items():
    config = dict(CONFIG)
    a = bws_items_of({"id": "p1", "translations": [{"id": "sysA", "text": "x"},
                                                    {"id": "sysB", "text": "y"}]}, config)
    b = bws_items_of({"id": "p2", "translations": [{"id": "sysB", "text": "z"},
                                                    {"id": "sysA", "text": "w"}]}, config)
    assert [e["source_id"] for e in a] == ["sysA", "sysB"]
    assert [e["source_id"] for e in b] == ["sysB", "sysA"]


def test_image_options():
    config = dict(CONFIG, annotation_schemes=[dict(SCHEME, option_type="image")])
    items = bws_items_of({"id": "v1", "translations": ["https://x.org/a.png", "img/b.jpg"]}, config)
    assert [(e["image"], e["text"]) for e in items] == [("https://x.org/a.png", ""), ("img/b.jpg", "")]


@pytest.mark.parametrize("options", [
    ["only one"],
    ["a", "b", "c", "d", "e"],                              # more than tuple_size
    [{"id": "s", "text": "a"}, {"id": "s", "text": "b"}],   # repeated id
    [{"text": "a", "image": "javascript:alert(1)"}, "b"],
    [["nested"], "b"],
    "not a list",
])
def test_unusable_options_give_no_tuple(options):
    assert bws_items_of({"id": "p", "translations": options}, CONFIG) == []


@pytest.mark.parametrize("url", ["javascript:alert(1)", "//evil.example/x.png", "data:text/html,x"])
def test_image_urls_the_page_should_not_load_are_refused(url):
    config = dict(CONFIG, annotation_schemes=[dict(SCHEME, option_type="image")])
    assert bws_items_of({"id": "v", "translations": [url, "a.png"]}, config) == []


def test_a_generated_tuple_wins():
    tuple_items = [{"source_id": "x", "text": "t", "position": "A"}]
    assert bws_items_of({"_bws_items": tuple_items, "translations": ["a", "b"]}, CONFIG) == tuple_items


def test_pool_items_list_each_option_once():
    class Item:
        def __init__(self, i, data): self._i, self._d = i, data
        def get_id(self): return self._i
        def get_data(self): return self._d
    items = [Item("p1", {"id": "p1", "translations": [{"id": "A", "text": "a"}, {"id": "B", "text": "b"}]}),
             Item("p2", {"id": "p2", "translations": [{"id": "B", "text": "b2"}, {"id": "A", "text": "a2"}]})]
    assert sorted(p["id"] for p in pool_items(items, CONFIG)) == ["A", "B"]


def test_options_field_needs_no_bws_config():
    _validate_bws_scheme_has_config({"annotation_schemes": [SCHEME]})


def test_options_field_cannot_share_the_config_with_bws_config():
    with pytest.raises(ConfigValidationError):
        _validate_bws_scheme_has_config({"annotation_schemes": [SCHEME], "bws_config": {"tuple_size": 4}})


def test_option_type_is_checked():
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(dict(SCHEME, option_type="video"), "annotation_schemes[0]")
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme({k: v for k, v in SCHEME.items() if k != "options_field"}
                                          | {"option_type": "image"}, "annotation_schemes[0]")


def test_an_image_name_under_the_media_directory_is_served_from_media():
    """`images/v1_a.png` went to the page as written and 404ed."""
    import os
    from tests.helpers.test_utils import cleanup_test_directory, create_test_directory
    tmp = os.path.abspath(create_test_directory("bws_options_media"))
    try:
        os.makedirs(os.path.join(tmp, "media", "images"))
        open(os.path.join(tmp, "media", "images", "a.png"), "wb").close()
        config = dict(CONFIG, task_dir=tmp, media_directory="media",
                      annotation_schemes=[dict(SCHEME, option_type="image")])
        items = bws_items_of({"id": "v", "translations": ["images/a.png", "/media/b.png"]}, config)
        assert [e["image"] for e in items] == ["/media/images/a.png", "/media/b.png"]
    finally:
        cleanup_test_directory(tmp)


def test_items_with_nothing_to_show_are_logged_once_at_load(caplog):
    from potato.server_utils.bws_options import check_items
    items = [{"id": "ok", "translations": ["a", "b"]}, {"id": "none"},
             {"id": "one", "translations": ["a"]}, {"id": "dup", "translations": [
                 {"id": "s", "text": "a"}, {"id": "s", "text": "b"}]}]
    assert check_items(CONFIG, items) == 3
    assert "1 item(s) have no 'translations' field" in caplog.text
    assert "2 item(s) have options that cannot be shown" in caplog.text
