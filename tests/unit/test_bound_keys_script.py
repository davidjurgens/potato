"""The page lists every shortcut key its schemes configure.

keyboard-layout.js maps a key typed on a non-Latin layout ("ф") to the US
letter of the same key ("a") unless the page binds "ф" itself. Image, audio,
video and volume labels take their key_value from config and render no
data-key, so without this list a label bound to "ф" stopped firing and the
label bound to "a" fired in its place.
"""

import json
import re

from potato.server_utils.front_end import bound_keys_script
from potato.server_utils.schemas.registry import schema_registry


def listed_keys(script):
    m = re.fullmatch(r"\s*<script>window\.potatoBoundKeys = (.*);</script>\s*", script, re.S)
    assert m, script
    return json.loads(m.group(1))


def test_image_label_keys_are_listed():
    html, keybindings = schema_registry.generate({
        "annotation_type": "image_annotation", "name": "img", "description": "d",
        "tools": ["bbox"],
        "labels": [{"name": "cat", "key_value": "ф"}, {"name": "dog", "key_value": "a"}],
    })
    assert 'data-key="ф"' not in html          # why the list is needed
    keys = listed_keys(bound_keys_script(keybindings))
    assert "ф" in keys and "a" in keys


def test_script_cannot_close_itself_or_open_a_template_tag():
    script = bound_keys_script([("</script>", "x"), ("{{", "y"), ("{%", "z"), (0, "n")])
    body = script.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    assert "</" not in body and "{" not in body
    assert listed_keys(script) == sorted(["</script>", "{{", "{%", "0"])


def test_no_keys_gives_an_empty_list():
    assert listed_keys(bound_keys_script([])) == []
