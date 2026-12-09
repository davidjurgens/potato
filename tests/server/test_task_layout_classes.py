"""
The annotation card (#task_layout) carries its spacing and its content-type
class. styles.css sizes `.shadcn-card.media-annotation` (min-height, and a
viewport cap on wide screens) and `.shadcn-card.text-annotation` from them; an
edit that ran `mb-2` into the conditional rendered `mb-2media-annotation` and
lost all three without a test noticing.
"""

import re

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

TASKS = {
    "text": {"annotation_type": "radio", "name": "tone", "description": "Tone?",
             "labels": ["calm", "tense"]},
    "image": {"annotation_type": "image_annotation", "name": "objects",
              "description": "Objects", "tools": ["bbox"],
              "labels": [{"name": "car", "color": "#f00"}]},
}
EXPECTED = {"text": "text-annotation", "image": "media-annotation"}


@pytest.fixture(params=sorted(TASKS))
def page(request):
    kind = request.param
    test_dir = create_test_directory(f"task_layout_classes_{kind}")
    data_file = create_test_data_file(test_dir, [
        {"id": f"{kind}_{n}", "text": f"Item {n}", "image_url": f"http://example.invalid/{n}.jpg"}
        for n in range(1, 3)])
    config_file = create_test_config(
        test_dir, annotation_schemes=[TASKS[kind]], data_files=[data_file],
        item_properties={"id_key": "id", "text_key": "text"},
        annotation_task_name=f"Task layout {kind}", require_password=False)
    srv = FlaskTestServer(port=find_free_port(preferred_port=9475), debug=False,
                          config_file=config_file)
    assert srv.start_server(), "Failed to start Flask server"
    srv._wait_for_server_ready(timeout=15)
    try:
        s = requests.Session()
        s.post(f"{srv.base_url}/register", data={"email": "u", "pass": "pw", "action": "signup"})
        s.post(f"{srv.base_url}/auth", data={"email": "u", "pass": "pw"})
        html = s.get(f"{srv.base_url}/annotate").text
    finally:
        srv.stop_server()
        cleanup_test_directory(test_dir)
    return kind, html


def test_task_layout_has_its_spacing_and_content_type_class(page):
    kind, html = page
    # Attributes are matched in any order: the served page is re-serialized.
    tag = re.search(r'<div\b[^>]*\bid="task_layout"[^>]*>', html)
    assert tag, "no #task_layout on the annotation page"
    classes = re.search(r'\bclass="([^"]*)"', tag.group(0)).group(1).split()
    assert {"shadcn-card", "mb-2", EXPECTED[kind]} <= set(classes), classes
