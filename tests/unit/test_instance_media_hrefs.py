"""
Bare media file names on an item, mapped to the URLs Potato serves.

The video, audio, image, spectrogram and tiered annotation widgets read their
file name straight off the page. An item naming ``clip.webm`` made the browser
request ``/clip.webm`` and the player stayed empty. The server now lists each
such name it finds under ``media_directory`` (flask_server._instance_media_hrefs)
and the widgets look it up before loading.
"""

import os
import shutil

import pytest

from potato.flask_server import _instance_media_hrefs
from tests.helpers.test_utils import create_test_directory

VIDEO_SCHEME = [{"annotation_type": "video_annotation", "name": "v"}]


@pytest.fixture
def project():
    task_dir = create_test_directory("instance_media_hrefs")
    os.makedirs(os.path.join(task_dir, "media", "clips"), exist_ok=True)
    for rel in ("clip.webm", "clips/b.webm", "shelf.png"):
        with open(os.path.join(task_dir, "media", rel), "wb") as fh:
            fh.write(b"x")
    yield {"task_dir": task_dir, "media_directory": "media"}
    shutil.rmtree(task_dir, ignore_errors=True)


def test_bare_name_in_a_field_maps_to_media_url(project):
    hrefs = _instance_media_hrefs(project, VIDEO_SCHEME,
                                  {"id": "1", "video": "clip.webm"}, "")
    assert hrefs == {"clip.webm": "/media/clip.webm"}


def test_item_text_and_subdirectories_are_mapped(project):
    hrefs = _instance_media_hrefs(project, VIDEO_SCHEME, {"id": "1"},
                                  " clips/b.webm ")
    assert hrefs == {"clips/b.webm": "/media/clips/b.webm"}


def test_image_names_are_mapped_for_image_annotation(project):
    hrefs = _instance_media_hrefs(
        project, [{"annotation_type": "image_annotation", "name": "i"}],
        {"image": "shelf.png"}, "shelf.png")
    assert hrefs == {"shelf.png": "/media/shelf.png"}


@pytest.mark.parametrize("value", [
    "missing.webm",                      # not under media_directory
    "/media/clip.webm",                  # already a server path
    "https://example.com/clip.webm",     # absolute URL
    "a sentence about clip.webm",        # prose
    "1",
])
def test_values_that_are_not_bare_media_names_are_left_out(project, value):
    assert _instance_media_hrefs(project, VIDEO_SCHEME, {"v": value}, value) == {}


def test_nothing_is_computed_without_a_media_annotation_scheme(project):
    schemes = [{"annotation_type": "radio", "name": "r"}]
    assert _instance_media_hrefs(project, schemes, {"v": "clip.webm"},
                                 "clip.webm") == {}
