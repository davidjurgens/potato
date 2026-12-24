"""A teammate's stored answer must not run as script on the other member's page.

In a live session every member sees the team's answer. The tiered, video and
audio widgets built their segment lists by putting the stored ``color`` (and
in the audio and video lists, the ``id``) into ``innerHTML`` as written, so a
member could save a segment whose colour was markup and it ran on the other
members' open pages, and on any fresh load of the item.

Member ben saves the hostile answer through ``/updateinstance`` the way any
page would; member ana has the item open in her own browser context. Her
page must list the segment (the answer did arrive) and run nothing.
"""

import json
import os
import shutil

import pytest
import yaml

pytest.importorskip("playwright.sync_api")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

pytestmark = pytest.mark.playwright

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SID = "MARK"
# Closes the style attribute, then an image whose error handler sets a flag.
HOSTILE = '"><img src=x onerror="window.__xss=(window.__xss||0)+1"><i title="'

AUDIO = os.path.join(REPO, "tests", "data", "test_audio_10s.wav")
VIDEO = os.path.join(REPO, "tests", "data", "test_video_6s.webm")

CASES = {
    "tiered_annotation": {
        "media": ("clip.wav", AUDIO), "field": "audio_url",
        "scheme": {"annotation_type": "tiered_annotation", "name": "tiers", "description": "Tiers",
                   "source_field": "audio_url", "media_type": "audio",
                   "tiers": [{"name": "utterance", "tier_type": "independent",
                              "labels": [{"name": "Speaker_A", "color": "#4ECDC4"}]}]},
        "answer": {"annotations": {"utterance": [
            {"id": "a1", "tier": "utterance", "start_time": 100, "end_time": 900,
             "label": "Speaker_A", "color": HOSTILE}]}, "time_slots": {}},
        "rows": ".annotation-list-item",
    },
    "video_annotation": {
        "media": ("clip.webm", VIDEO), "field": "video_url",
        "scheme": {"annotation_type": "video_annotation", "name": "vid", "description": "Video",
                   "source_field": "video_url", "mode": "combined", "video_fps": 30,
                   "labels": [{"name": "run", "color": "#d1495b"}]},
        "answer": {"video_metadata": {"duration": 6, "fps": 30},
                   "segments": [{"id": HOSTILE, "start_time": 1, "end_time": 2, "label": "run",
                                 "color": HOSTILE, "annotations": {}}],
                   "keyframes": [{"id": "k" + HOSTILE, "frame": HOSTILE, "time": HOSTILE,
                                  "label": "run", "color": HOSTILE}],
                   "frame_annotations": {"60": {"id": "f" + HOSTILE, "frame": 60, "time": 2,
                                                "label": "run", "color": HOSTILE}},
                   "tracking": {}, "tracks": {}},
        "rows": ".annotation-item",
    },
    "audio_annotation": {
        "media": ("clip.wav", AUDIO), "field": "audio_url",
        "scheme": {"annotation_type": "audio_annotation", "name": "segs", "description": "Audio",
                   "mode": "label", "labels": [{"name": "speech", "color": "#4ECDC4"}]},
        "answer": {"segments": [{"id": HOSTILE, "start_time": 1, "end_time": 2,
                                 "label": "speech", "annotations": {}}]},
        "rows": ".segment-item",
    },
}


def _project(annotation_type):
    case = CASES[annotation_type]
    work = create_test_directory(f"collab_stored_markup_{annotation_type}")
    for sub in ("media", "data"):
        os.makedirs(os.path.join(work, sub), exist_ok=True)
    name, source = case["media"]
    shutil.copy(source, os.path.join(work, "media", name))
    with open(os.path.join(work, "data", "items.jsonl"), "w") as f:
        for n in (1, 2):
            f.write(json.dumps({"id": f"m{n}", case["field"]: f"/media/{name}"}) + "\n")
    config = {
        "annotation_task_name": f"Stored markup {annotation_type}",
        "task_dir": ".", "media_directory": "media",
        "output_annotation_dir": "annotation_output",
        "data_files": ["data/items.jsonl"],
        "item_properties": {"id_key": "id", "text_key": case["field"]},
        "user_config": {"allow_all_users": True, "users": []},
        "require_password": False,
        "annotation_schemes": [case["scheme"]],
        "collab": {"enabled": True, "default_mode": "free", "teams": [
            {"id": "mark", "members": ["ana", "ben"], "leader": "ana", "items": ["m1", "m2"]}]},
    }
    path = os.path.join(work, "config.yaml")
    with open(path, "w") as f:
        yaml.safe_dump(config, f)
    return path


def _member(browser, server, name):
    ctx = browser.new_context(base_url=server.base_url, viewport={"width": 1280, "height": 900})
    ctx.request.post(f"{server.base_url}/auth", form={"email": name, "pass": ""})
    return ctx


def _open(page):
    page.goto(f"/collab/s/{SID}/i/m1")
    page.wait_for_function("window.potatoCollabClient && window.potatoCollabClient.state.session",
                           timeout=15000)
    page.wait_for_timeout(1500)


def _save_as(ctx, server, scheme, answer):
    request = ctx.request
    rev = request.get(f"{server.base_url}/collab/api/{SID}/item/m1").json()["rev"]
    r = request.post(f"{server.base_url}/updateinstance", headers={"Origin": server.base_url},
                     data={"instance_id": "m1",
                           "annotations": {f"{scheme}:::_data": json.dumps(answer)},
                           "collab": {"sid": SID, "base_rev": rev}})
    assert r.ok, r.text()


def _state(page, rows):
    return page.evaluate("""(rows) => ({
        xss: window.__xss || 0,
        rows: document.querySelectorAll(rows).length,
        injected: document.querySelectorAll('img[onerror], [onerror]').length,
    })""", rows)


@pytest.mark.parametrize("annotation_type", sorted(CASES))
def test_a_teammates_markup_runs_on_no_page(browser_instance, annotation_type):
    case = CASES[annotation_type]
    scheme = case["scheme"]["name"]
    server = FlaskTestServer(config_file=_project(annotation_type))
    if not server.start():
        pytest.fail("could not start the server")
    ana_ctx = ben_ctx = None
    try:
        ana_ctx = _member(browser_instance, server, "ana")
        ben_ctx = _member(browser_instance, server, "ben")
        ana = ana_ctx.new_page()
        _open(ana)
        assert _state(ana, case["rows"])["rows"] == 0

        _save_as(ben_ctx, server, scheme, case["answer"])

        # ana's open page takes the answer live.
        ana.wait_for_function(f"document.querySelectorAll({json.dumps(case['rows'])}).length > 0",
                              timeout=15000)
        ana.wait_for_timeout(800)              # an image error fires asynchronously
        live = _state(ana, case["rows"])
        assert live["xss"] == 0 and live["injected"] == 0, live

        # And a fresh load draws the stored answer the ordinary way.
        fresh = ana_ctx.new_page()
        _open(fresh)
        fresh.wait_for_function(f"document.querySelectorAll({json.dumps(case['rows'])}).length > 0",
                                timeout=15000)
        fresh.wait_for_timeout(800)
        loaded = _state(fresh, case["rows"])
        assert loaded["xss"] == 0 and loaded["injected"] == 0, loaded
    finally:
        for ctx in (ana_ctx, ben_ctx):
            if ctx:
                ctx.close()
        server.stop()
