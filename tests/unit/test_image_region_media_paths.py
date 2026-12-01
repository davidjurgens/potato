"""`image_region` routes a bare file name through `media_directory`.

The display takes a string or a dict ``{"image": ..., "width", "height",
"region"}``. Neither form was resolved: `image_region` was missing from the
resolver's media types, and the resolver had no case for a single dict. A
study keeping its page scans in `media/` got ``<img src="page_001.png">``,
which the server does not serve, where `image` and `gallery` take the same
bare name and render.
"""

import pytest

from potato.server_utils.instance_display import InstanceDisplayRenderer


@pytest.fixture
def resolve(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    (media / "page_001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    config = {"task_dir": str(tmp_path), "media_directory": "media"}

    def run(data):
        renderer = InstanceDisplayRenderer(config)
        return renderer._resolve_media_references(
            "image_region", data, {"key": "line", "type": "image_region"})

    return run


def test_the_dict_form_resolves_its_image(resolve):
    data = {"image": "page_001.png", "width": 1000, "height": 1400,
            "region": [10, 20, 300, 40]}
    out = resolve(data)
    assert out["image"] == "/media/page_001.png"
    assert out["region"] == [10, 20, 300, 40]
    assert data["image"] == "page_001.png", "the item's own data is not mutated"


def test_the_string_form_resolves(resolve):
    assert resolve("page_001.png") == "/media/page_001.png"


@pytest.mark.parametrize("ref", ["https://example.org/p.png", "/media/page_001.png"])
def test_a_url_is_left_alone(resolve, ref):
    assert resolve({"image": ref})["image"] == ref


def test_the_rendered_img_uses_the_media_route(tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    (media / "page_001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    config = {"task_dir": str(tmp_path), "media_directory": "media",
              "instance_display": {"fields": [{"key": "line", "type": "image_region"}]}}
    renderer = InstanceDisplayRenderer(config)
    html = renderer.render({"line": {"image": "page_001.png", "width": 100,
                                     "height": 100, "region": [0, 0, 50, 20]}})
    assert 'src="/media/page_001.png"' in html
