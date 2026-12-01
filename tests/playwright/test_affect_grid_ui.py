"""
affect_grid with a finger and with real audio playback.

- On a phone (iPhone 13 and Pixel 7 emulation), a touch drag across the pad
  moves the marker and does not scroll the page, and the page does not
  scroll sideways.
- Continuous mode, on the shipped example (config-continuous.yaml) with its
  real recording: playing records [t, x, y] samples at media time, pausing
  stops them, seeking back and playing again replaces the replayed stretch,
  and the trace comes back from the server after Next and Previous.
"""

import json
import os
import shutil

import pytest
import yaml

pytest.importorskip("playwright.sync_api")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.mobile import PHONES, layout_problems, mobile_page  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

pytestmark = pytest.mark.playwright

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(REPO, "examples", "classification", "affect-grid")
MEDIA = os.path.join(REPO, "examples", "audio", "segment-questions", "media")


def _project(name, config_name):
    work = os.path.join(create_test_directory(name), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns("annotation_output"))
    path = os.path.join(work, config_name)
    with open(path) as f:
        config = yaml.safe_load(f)
    config["output_annotation_dir"] = "annotation_output/"
    if "media_directory" in config:
        config["media_directory"] = MEDIA     # the copy is not beside examples/audio
    with open(os.path.join(work, "config.yaml"), "w") as f:
        yaml.safe_dump(config, f)
    return os.path.join(work, "config.yaml")


def _login(page, server, user):
    req = page.context.request
    req.post(f"{server.base_url}/register", form={"action": "signup", "email": user, "pass": "pass"})
    req.post(f"{server.base_url}/auth", form={"action": "login", "email": user, "pass": "pass"})


def _value(page):
    raw = page.eval_on_selector("form.affect-grid input.affect-grid-input", "e => e.value")
    return json.loads(raw) if raw else None


@pytest.mark.parametrize("device", PHONES)
def test_touch_drag_on_a_phone(trace_server, device):
    grid_server = trace_server
    with mobile_page(device, grid_server.base_url) as page:
        _login(page, grid_server, f"ag_touch_{device.replace(' ', '_')}")
        page.goto("/annotate")
        page.wait_for_selector("form.affect-grid .ag-pad")
        assert not layout_problems(page, reachable=["form.affect-grid .ag-pad",
                                                    "form.affect-grid .ag-clear", "#next-btn"])
        pad = page.locator("form.affect-grid .ag-pad")
        pad.scroll_into_view_if_needed()
        box = pad.bounding_box()
        assert box["width"] <= page.viewport_size["width"]
        scroll_before = page.evaluate("window.scrollY")
        cdp = page.context.new_cdp_session(page)
        # Lower-left quadrant to upper-right, vertically across the pad: on a
        # page that panned, the finger would scroll it instead.
        x0, y0 = box["x"] + box["width"] * 0.30, box["y"] + box["height"] * 0.70
        x1, y1 = box["x"] + box["width"] * 0.65, box["y"] + box["height"] * 0.35
        cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x0, "y": y0}]})
        mid = None
        for i in range(1, 11):
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [
                {"x": x0 + (x1 - x0) * i / 10, "y": y0 + (y1 - y0) * i / 10}]})
            if i == 5:
                mid = _value(page)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_function(
            "document.querySelector('form.affect-grid input.affect-grid-input').value !== ''")
        end = _value(page)
        # The disc maps the pad to -1..1 on both axes, y upwards.
        assert end["x"] == pytest.approx(0.3, abs=0.04)
        assert end["y"] == pytest.approx(0.3, abs=0.04)
        assert mid is not None and mid["x"] < end["x"], "the marker did not follow the finger"
        assert page.evaluate("window.scrollY") == scroll_before, "the drag scrolled the page"
        assert not layout_problems(page)


# One server for the module: test servers run in-process and share the
# state singletons, so two at once would see each other's config.
@pytest.fixture(scope="module")
def trace_server():
    srv = FlaskTestServer(config_file=_project("affect_grid_trace", "config-continuous.yaml"))
    if not srv.start():
        pytest.fail("could not start the continuous affect-grid example")
    yield srv
    srv.stop()


def _trace(page):
    raw = page.eval_on_selector("form.affect-grid input.affect-grid-trace", "e => e.value")
    return json.loads(raw) if raw else None


def _stored(page, instance_id):
    return page.evaluate(
        "id => fetch('/get_annotations?instance_id=' + id, {credentials: 'same-origin'})"
        ".then(r => r.json())", instance_id)


def _play_until(page, seconds):
    page.evaluate("() => document.querySelector('[data-field-key=\"audio_url\"] audio').play()")
    page.wait_for_function(
        f"document.querySelector('[data-field-key=\"audio_url\"] audio').currentTime >= {seconds}",
        timeout=15000)
    page.evaluate("() => document.querySelector('[data-field-key=\"audio_url\"] audio').pause()")


def test_trace_follows_playback_and_survives_navigation(trace_server):
    from playwright.sync_api import sync_playwright
    p = sync_playwright().start()
    browser = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
    try:
        page = browser.new_page(base_url=trace_server.base_url, viewport={"width": 1280, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        _login(page, trace_server, "ag_trace")
        page.goto("/annotate")
        page.wait_for_selector("form.affect-grid .ag-pad")
        page.wait_for_function(
            "document.querySelector('[data-field-key=\"audio_url\"] audio').readyState >= 1")
        first = page.eval_on_selector("#instance_id", "e => e.value")

        # Playing before the marker is placed records nothing.
        _play_until(page, 0.5)
        assert not _trace(page)

        page.focus("form.affect-grid .ag-pad")
        page.keyboard.press("Home")                       # centre
        _play_until(page, 1.6)
        trace = _trace(page)["trace"]
        assert len(trace) >= 6
        times = [row[0] for row in trace]
        assert times == sorted(times)
        assert times[0] >= 0.4 and times[-1] <= 1.8       # media time, not wall clock
        assert all(row[1:] == [0, 0] for row in trace)

        # Paused: nothing more is recorded.
        n = len(trace)
        page.wait_for_timeout(600)
        assert len(_trace(page)["trace"]) == n

        # Seek back to 0.8 s, move the marker, play the stretch again.
        page.evaluate("() => { document.querySelector('[data-field-key=\"audio_url\"] audio').currentTime = 0.8; }")
        page.wait_for_function("!document.querySelector('[data-field-key=\"audio_url\"] audio').seeking")
        page.focus("form.affect-grid .ag-pad")
        page.keyboard.press("Shift+ArrowUp")              # arousal 0 -> 0.5
        _play_until(page, 1.3)
        data = _trace(page)
        trace = data["trace"]
        times = [row[0] for row in trace]
        assert times == sorted(times) and len(set(times)) == len(times)
        replayed = [row for row in trace if 0.85 <= row[0] <= 1.25]
        assert replayed and all(row[2] == 0.5 for row in replayed), replayed
        assert all(row[2] == 0 for row in trace if row[0] < 0.79)
        assert data["final"] == {"x": 0, "y": 0.5}

        page.wait_for_timeout(1500)                       # the background save
        stored = _stored(page, first)["label_values"]["affect_trace"]
        assert json.loads(stored["_data"])["trace"] == trace
        assert json.loads(stored["affect_trace"]) == {"x": 0, "y": 0.5}

        page.click("#next-btn")
        page.wait_for_function(f"document.getElementById('instance_id').value !== '{first}'")
        page.wait_for_selector("form.affect-grid .ag-pad")
        assert not _trace(page) and _value(page) is None
        page.click("#prev-btn")
        page.wait_for_function(f"document.getElementById('instance_id').value === '{first}'")
        page.wait_for_selector("form.affect-grid .ag-pad")
        assert _trace(page)["trace"] == trace
        assert _value(page) == {"x": 0, "y": 0.5}
        assert not page.is_hidden("form.affect-grid .ag-marker")
        status = page.text_content("form.affect-grid .ag-trace-status")
        assert f"Recorded {len(trace)} samples" in status
        assert not errors, errors
    finally:
        browser.close()
        p.stop()
