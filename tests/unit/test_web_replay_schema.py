"""web_replay: mark time ranges on a replayed rrweb session.

The recording is someone else's page. These tests pin what keeps it from
reaching out: the frame's Content-Security-Policy, the vendored player (SRI),
and the frame route's checks.
"""

import base64
import hashlib
import html as html_mod
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.registry import schema_registry
from potato.server_utils.schemas.web_replay import (check_items, frame_csp, frame_html, recording_problems,
                                                    scheme_by_name)

REPO = Path(__file__).resolve().parents[2]
VENDOR = REPO / "potato" / "static" / "vendor" / "rrweb-player-2.4.1"
#: SHA-256 of the vendored files as jsDelivr publishes them (the script is
#: dist/rrweb-player.umd.min.cjs, renamed .js so it is served as JavaScript;
#: LICENSE is from the rrweb repo at the rrweb-player@2.4.1 tag).
SRI = {
    "rrweb-player.umd.min.js": "sha256-Br4XHn0H1eDM5d12+n7IMW0MnWTBmx6TIsWAY7eYWdo=",
    "style.min.css": "sha256-Y7qUXpG25x0T5SX50L0H88EHfnDobpDWxPYSpjyrvS4=",
    "LICENSE": "sha256-5J5iOXtgNDhHbg1rXKO25tTyOoBZTllq/ymsBPo+Gxw=",
}


def scheme(**extra):
    base = {"annotation_type": "web_replay", "name": "moments", "description": "Mark the trouble.",
            "segment_labels": ["hesitation", "error"]}
    base.update(extra)
    return base


def test_renders_the_frame_controls_and_hidden_answer():
    markup, keys = schema_registry.generate(scheme())
    assert 'data-annotation-type="web_replay"' in markup
    assert 'class="annotation-data-input"' in markup and 'name="moments"' in markup
    # The frame is loaded by the script, only once there is a recording.
    assert 'data-src="/web_replay/frame?schema=moments"' in markup and ' src=' not in markup.split("wr-frame", 1)[1].split(">", 1)[0]
    raw = markup.split('data-wr-config="', 1)[1].split('"', 1)[0]
    cfg = json.loads(html_mod.unescape(raw).replace("&#123;", "{").replace("&#125;", "}"))
    assert [l["name"] for l in cfg["labels"]] == ["hesitation", "error"] and cfg["eventsField"] == "events"
    assert keys == []


def test_the_frame_policy_blocks_other_hosts_unless_allowed():
    strict = frame_csp(False)
    assert "default-src 'none'" in strict and "script-src 'self'" in strict
    assert "https:" not in strict and "'unsafe-inline'" not in strict.split("script-src", 1)[1].split(";", 1)[0]
    assert "connect-src 'none'" in strict and "form-action 'none'" in strict and "base-uri 'none'" in strict
    assert "frame-ancestors 'self'" in strict
    loose = frame_csp(True)
    for d in ("img-src", "style-src", "font-src"):
        assert "https:" in loose.split(d, 1)[1].split(";", 1)[0]
    # Scripts stay local either way.
    assert "https:" not in loose.split("script-src", 1)[1].split(";", 1)[0]


def test_the_frame_page_loads_only_local_files():
    page = frame_html(lambda f: "/static/" + f)
    assert "/static/vendor/rrweb-player-2.4.1/rrweb-player.umd.min.js" in page
    assert "http://" not in page and "https://" not in page and "<script>" not in page


@pytest.mark.parametrize("bad,message", [
    ({"segment_labels": []}, "non-empty list"),
    ({"segment_labels": ["a", "a"]}, "names a label twice"),
    ({"segment_labels": [{"name": "a", "colour": "red"}]}, "unknown key"),
    ({"segment_labels": [{"name": "a", "color": "red"}]}, "hex colour"),
    ({"external_resources": "yes"}, "true or false"),
    ({"events_field": ""}, "must be a field name"),
    ({"height": 50}, "height must be"),
])
def test_config_validation_refuses(bad, message):
    with pytest.raises(ConfigValidationError, match=message):
        validate_single_annotation_scheme(scheme(**bad), "annotation_schemes[0]")


def events(*types):
    return [{"type": t, "timestamp": 1000 + i, "data": {}} for i, t in enumerate(types)]


def test_recording_problems():
    assert recording_problems(events(4, 2, 3)) == []
    assert recording_problems(json.dumps(events(4, 2))) == []
    assert recording_problems({"events": events(4, 2)}) == []
    assert recording_problems("nope") == ["not JSON"]
    assert recording_problems([]) == ["not a list of rrweb events (two or more)"]
    assert "no full snapshot" in recording_problems(events(4, 3))[0]
    assert "no meta event" in recording_problems(events(2, 3))[0]
    assert "numeric timestamp" in recording_problems([{"type": 4}, {"type": 2}])[0]
    backwards = [{"type": 4, "timestamp": 500, "data": {}}, {"type": 2, "timestamp": 100, "data": {}}]
    assert "go backwards" in recording_problems(backwards)[0]


def test_boot_warns_about_recordings_that_will_not_replay():
    class Items:
        def __init__(self, rows): self.rows = rows
        def get_instance_ids(self): return list(self.rows)
        def get_item(self, iid): return SimpleNamespace(get_data=lambda: self.rows[iid])
    cfg = {"annotation_schemes": [scheme()]}
    assert check_items(cfg, Items({"a": {"events": events(4, 2)}})) == []
    notes = check_items(cfg, Items({"a": {"events": events(4, 2)}, "b": {"events": events(3, 3)}}))
    assert len(notes) == 1 and "item b" in notes[0]
    assert "no item has a recording" in check_items(cfg, Items({"a": {"text": "x"}}))[0]


def test_answered_means_a_labelled_segment_or_an_unplayable_recording():
    from potato.server_utils.annotation_values import ANSWER_KEYS
    judge = ANSWER_KEYS["web_replay"]
    assert judge({"segments": [{"id": "seg-1", "start_ms": 0, "end_ms": 10, "label": "error"}], "next_id": 2})
    assert not judge({"segments": [{"id": "seg-1", "start_ms": 0, "end_ms": 10, "label": ""}], "next_id": 2})
    assert not judge({"segments": [], "next_id": 3})
    assert judge({"segments": [], "next_id": 1, "unreadable": "no_recording"})


def test_scheme_by_name_only_finds_replay_schemes():
    cfg = {"annotation_schemes": [scheme(), {"annotation_type": "radio", "name": "x"}]}
    assert scheme_by_name(cfg, "moments")["annotation_type"] == "web_replay"
    assert scheme_by_name(cfg, "x") is None and scheme_by_name(None, "moments") is None


def test_the_example_validates():
    from potato.validate_cli import validate_config_file
    report = validate_config_file(str(REPO / "examples" / "advanced" / "web-replay" / "config.yaml"))
    assert report.ok and not report.other_warnings and not report.unknown_keys, report.to_dict()


def test_the_example_recordings_replay_and_name_no_local_paths():
    data = json.loads((REPO / "examples" / "advanced" / "web-replay" / "data" / "sessions.json").read_text())
    for item in data:
        assert recording_problems(item["events"]) == []
    text = json.dumps(data)
    assert "file://" not in text and "/Users/" not in text and "/tmp/" not in text


@pytest.mark.parametrize("name,sri", sorted(SRI.items()))
def test_vendored_player_is_the_published_file(name, sri):
    digest = hashlib.sha256((VENDOR / name).read_bytes()).digest()
    assert "sha256-" + base64.b64encode(digest).decode() == sri


def test_the_player_never_enables_scripts_in_the_replay():
    """rrweb only adds allow-scripts to its sandbox with UNSAFE_replayCanvas."""
    js = (REPO / "potato" / "static" / "web-replay-frame.js").read_text()
    assert "UNSAFE_replayCanvas: false" in js
    assert "UNSAFE_replayCanvas: true" not in js
