"""Widgets that read a browser state before it has settled.

Each test here pins one site where the page read a value at init that the
browser had not finished producing yet (a media duration, a laid-out width, a
loaded script) and treated the early value as the real one. Found by the sweep
that followed PR #196, where a video still at NETWORK_NO_SOURCE was reported as
unplayable. See also test_video_display_load_failure.py.
"""

import os

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.test_utils import (  # noqa: E402
    create_test_config, create_test_data_file, create_test_directory)

# These tests catch a race on some loads, not every load. CI retries a
# failed test twice (RERUNS in tests.yml), which would let a regression pass
# on a lucky retry, so they are exempt: one failure fails the run.
pytestmark = [pytest.mark.playwright, pytest.mark.core, pytest.mark.flaky(reruns=0)]

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CLIP = os.path.join(REPO, "examples", "video", "video-annotation", "data", "files", "2.mp4")
CLIP_SECONDS = 2.3  # ffprobe: 2.300000


def _open(base_url, p, user):
    browser = p.chromium.launch()
    context = browser.new_context()
    context.request.post(f"{base_url}/register", form={"email": user, "pass": "pw"})
    context.request.post(f"{base_url}/auth", form={"email": user, "pass": "pw"})
    # The clip is served by the test, not the app: any URL ending in this name.
    context.route("**/tg-clip.mp4", lambda route: route.fulfill(
        path=CLIP, headers={"Content-Type": "video/mp4"}))
    return browser, context.new_page()


# --- temporal_grounding: bars scaled before the clip's duration is known -----

@pytest.fixture(scope="module")
def grounding_server():
    test_dir = create_test_directory("init_race_temporal_grounding")
    data = [{"id": "1", "task": "Localize", "video": "/tg-clip.mp4",
             "events": [{"prompt": "early", "predicted": {"start": 0.2, "end": 0.5}}]},
            # An event past the clip's end (a placeholder or trimmed clip).
            {"id": "2", "task": "Localize", "video": "/tg-clip.mp4",
             "events": [{"prompt": "late", "predicted": {"start": 2.0, "end": 4.0}}]}]
    data_file = create_test_data_file(test_dir, data)
    # No `duration` in the scheme: the timeline must come from the clip.
    schemes = [{"annotation_type": "temporal_grounding", "name": "grounding",
                "description": "Mark intervals", "events_key": "events"}]
    config = create_test_config(test_dir, schemes, data_files=[data_file],
                                item_properties={"id_key": "id", "text_key": "task"})
    srv = FlaskTestServer(config_file=config)
    if not srv.start():
        pytest.fail("could not start the server")
    yield srv
    srv.stop()


def test_grounding_bars_are_scaled_to_the_clip_once_its_duration_is_known(grounding_server):
    with sync_playwright() as p:
        browser, page = _open(grounding_server.base_url, p, "tg_duration")
        page.goto(f"{grounding_server.base_url}/annotate")
        page.wait_for_function(
            "() => { const v = document.querySelector('#grounding-video video');"
            " return v && v.readyState >= 1; }", timeout=8000)
        page.wait_for_timeout(300)
        duration = page.evaluate("() => document.querySelector('#grounding-video video').duration")
        width = page.evaluate(
            "() => parseFloat(document.querySelector('.tg-bar-pred').style.width)")
        browser.close()
    assert abs(duration - CLIP_SECONDS) < 0.1, duration
    # 0.3 s of a 2.3 s clip is 13%. Before the fix the bar was scaled to
    # max(longest event, 1 s) and drew at 30%.
    assert width == pytest.approx(100 * 0.3 / duration, abs=1.0), width


def test_grounding_bars_past_the_clip_end_stay_on_the_track(grounding_server):
    """The clip sets the scale, but never shorter than the intervals drawn."""
    with sync_playwright() as p:
        browser, page = _open(grounding_server.base_url, p, "tg_past_end")
        page.goto(f"{grounding_server.base_url}/annotate")
        with page.expect_navigation():
            page.locator("#next-btn").click()
        page.wait_for_function(
            "() => { const v = document.querySelector('#grounding-video video');"
            " return v && v.readyState >= 1; }", timeout=8000)
        page.wait_for_timeout(300)
        prompt = page.locator(".tg-prompt").inner_text()
        left, width = page.evaluate(
            "() => { const b = document.querySelector('.tg-bar-pred');"
            " return [parseFloat(b.style.left), parseFloat(b.style.width)]; }")
        browser.close()
    assert prompt == "late"
    assert left + width <= 100.01, (left, width)
    assert left == pytest.approx(50, abs=1.0)   # 2 s of a 4 s track
