"""
web_replay in a real browser, on the web-replay example (two rrweb
recordings of a made-up sign-up form, whose logo is on library.example):

* clicking the track seeks the player; Start segment and End segment around
  a stretch store it with the picked label, on the server too, and after
  navigating away and back the list and the track show it again;
* a moment can be marked from the keyboard alone;
* the replay never contacts the recorded site, and rebuilds the page in an
  iframe without scripts; with external_resources: true, it may;
* the frame route refuses a visitor who is not signed in, and an unknown
  scheme;
* an item whose recording cannot be replayed does not block a required item;
* the page fits a phone.
"""

import json
import os
import shutil

import pytest

pytest.importorskip("playwright.sync_api")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.mobile import layout_problems, mobile_page  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

pytestmark = pytest.mark.playwright

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(REPO, "examples", "advanced", "web-replay")
IGNORE = shutil.ignore_patterns("annotation_output", "*.sqlite*", ".potato_cache", "layouts",
                                "__pycache__")
FIRST = "signup-error"


def project(name, external=False):
    work = os.path.join(create_test_directory(name), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    import yaml
    path = os.path.join(work, "config.yaml")
    with open(path) as f:
        cfg = yaml.safe_load(f)
    if external:
        cfg["annotation_schemes"][0]["external_resources"] = True
    with open(path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    # A third item whose recording cannot be replayed: events, but no full
    # snapshot, so no page.
    data_path = os.path.join(work, "data", "sessions.json")
    with open(data_path) as f:
        items = json.load(f)
    items.append({"id": "broken", "task": "x", "events": [{"type": 4, "timestamp": 1, "data": {}},
                                                           {"type": 3, "timestamp": 2, "data": {}}]})
    with open(data_path, "w") as f:
        json.dump(items, f)
    return path


@pytest.fixture(scope="module")
def server():
    srv = FlaskTestServer(config_file=project("web_replay_ui"))
    if not srv.start():
        pytest.fail("could not start the web-replay project")
    yield srv
    srv.stop()


class Browser:
    def __init__(self, base_url, user, block_host="library.example"):
        from playwright.sync_api import sync_playwright
        self.p = sync_playwright().start()
        self.browser = self.p.chromium.launch()
        self.context = self.browser.new_context(base_url=base_url, viewport={"width": 1280, "height": 1400})
        self.page = self.context.new_page()
        self.errors = []
        self.recorded_site = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        # Requests that reach the network for the recorded site; a request the
        # frame's policy blocks never gets here.
        self.context.route(f"**/{block_host}/**",
                           lambda route: (self.recorded_site.append(route.request.url), route.fulfill(status=204)))
        try:
            req = self.context.request
            req.post(f"{base_url}/register", form={"action": "signup", "email": user, "pass": "pass"})
            req.post(f"{base_url}/auth", form={"action": "login", "email": user, "pass": "pass"})
            self.page.goto("/annotate")
            self.wait_ready()
        except Exception:
            self.close()
            raise

    def replay(self):
        return self.page.evaluate("document.querySelector('.web-replay-container')._wrReplay")

    def wait_ready(self):
        self.page.wait_for_function(
            "() => { const r = document.querySelector('.web-replay-container'); return r && r._wrReplay && r._wrReplay.total > 0; }")
        self.page.locator(".web-replay-container .wr-track").scroll_into_view_if_needed()

    def seek_track(self, fraction):
        """A real click on the track at ``fraction`` of the recording; waits
        until the player reports a time near it."""
        box = self.page.locator(".wr-track").bounding_box()
        self.page.mouse.click(box["x"] + box["width"] * fraction, box["y"] + box["height"] / 2)
        self.page.wait_for_function(
            """(f) => { const w = document.querySelector('.web-replay-container')._wrReplay;
                return Math.abs(w.now - f * w.total) < w.total * 0.05; }""", arg=fraction)

    def hidden(self):
        raw = self.page.input_value(".web-replay-container .annotation-data-input")
        return json.loads(raw) if raw else None

    def stored(self, instance_id):
        body = self.context.request.get(f"/get_annotations?instance_id={instance_id}").json()
        raw = (body.get("label_values") or {}).get("moments", {}).get("_data")
        return json.loads(raw) if raw else None

    def go(self, button, ready=True):
        before = self.page.input_value("#instance_id")
        self.page.click(button)
        self.page.wait_for_function(
            "(old) => { const i = document.getElementById('instance_id'); return i && i.value && i.value !== old; }",
            arg=before)
        self.page.wait_for_load_state("networkidle")
        if ready:
            self.wait_ready()

    def close(self):
        self.browser.close()
        self.p.stop()


def test_mark_a_segment_and_it_survives_navigating_away_and_back(server):
    b = Browser(server.base_url, "wr_seg")
    try:
        total = b.page.evaluate("document.querySelector('.web-replay-container')._wrReplay.total")
        b.page.click(".wr-palette [data-wr-label='error']")
        b.seek_track(0.25)
        b.page.click("[data-wr-action='start']")
        b.seek_track(0.6)
        b.page.click("[data-wr-action='end']")
        seg = b.hidden()["segments"]
        assert len(seg) == 1 and seg[0]["label"] == "error" and seg[0]["id"] == "seg-1"
        assert abs(seg[0]["start_ms"] - 0.25 * total) < 0.05 * total
        assert abs(seg[0]["end_ms"] - 0.6 * total) < 0.05 * total
        b.page.wait_for_timeout(1500)
        assert b.stored(FIRST)["segments"] == seg
        b.go("#next-btn")
        b.go("#prev-btn")
        assert b.page.locator(".wr-table tr").count() == 1
        assert b.page.input_value(".wr-table .wr-select") == "error"
        assert b.page.locator(".wr-track .wr-track-seg").count() == 1
        assert not b.errors, b.errors
    finally:
        b.close()


def test_a_moment_from_the_keyboard(server):
    b = Browser(server.base_url, "wr_keys")
    try:
        b.page.focus(".wr-palette [data-wr-label='recovery']")
        b.page.keyboard.press("Enter")
        b.page.focus("[data-wr-action='moment']")
        b.page.keyboard.press("Enter")
        seg = b.hidden()["segments"]
        assert len(seg) == 1 and seg[0]["label"] == "recovery" and seg[0]["start_ms"] == seg[0]["end_ms"]
        # Relabel and delete from the list, still by keyboard.
        b.page.focus(".wr-table .wr-select")
        b.page.select_option(".wr-table .wr-select", "hesitation")
        assert b.hidden()["segments"][0]["label"] == "hesitation"
        b.page.focus(".wr-table button:has-text('Delete')")
        b.page.keyboard.press("Enter")
        assert b.hidden()["segments"] == []
    finally:
        b.close()


def test_the_replay_never_contacts_the_recorded_site_and_runs_no_scripts(server):
    b = Browser(server.base_url, "wr_csp")
    try:
        b.page.wait_for_timeout(800)
        frame = b.page.frame_locator(".wr-frame")
        # The recording has an <img> on library.example; it is drawn from the
        # snapshot but never fetched.
        assert frame.locator(".replayer-wrapper iframe").count() == 1
        assert b.page.evaluate("""() => document.querySelector('.wr-frame').contentDocument
            .querySelector('.replayer-wrapper iframe').getAttribute('sandbox')""") == "allow-same-origin"
        b.seek_track(0.9)
        b.page.wait_for_timeout(500)
        assert b.recorded_site == []
    finally:
        b.close()


def test_the_frame_route_refuses_strangers_and_unknown_schemes(server):
    import requests
    assert requests.get(f"{server.base_url}/web_replay/frame?schema=moments", timeout=10).status_code == 401
    b = Browser(server.base_url, "wr_route")
    try:
        r = b.context.request.get("/web_replay/frame?schema=nope")
        assert r.status == 404
        ok = b.context.request.get("/web_replay/frame?schema=moments")
        assert ok.status == 200 and "default-src 'none'" in ok.headers["content-security-policy"]
    finally:
        b.close()


def test_a_recording_that_cannot_be_replayed_does_not_trap_a_required_item(server):
    b = Browser(server.base_url, "wr_trap")
    try:
        b.page.focus("[data-wr-action='moment']")
        b.page.keyboard.press("Enter")
        b.go("#next-btn")
        b.page.focus("[data-wr-action='moment']")
        b.page.keyboard.press("Enter")
        b.page.wait_for_timeout(1500)
        b.go("#next-btn", ready=False)                  # the broken item
        b.page.wait_for_function("() => document.querySelector('.wr-status').textContent.includes('no recording')")
        assert b.hidden()["unreadable"] == "no_recording"
        assert b.page.is_hidden(".wr-frame")
    finally:
        b.close()



def test_seeking_from_the_keyboard_and_times_stay_inside_the_recording(server):
    b = Browser(server.base_url, "wr_slider")
    try:
        w = "document.querySelector('.web-replay-container')._wrReplay"
        total = b.page.evaluate(w + ".total")
        b.page.focus(".wr-track")
        assert b.page.get_attribute(".wr-track", "role") == "slider"
        for _ in range(3):
            b.page.keyboard.press("ArrowRight")
        b.page.wait_for_function("(t) => Math.abs(%s.now - 3000) < 400" % w, arg=total)
        assert b.page.get_attribute(".wr-track", "aria-valuenow") == str(round(b.page.evaluate(w + ".now")))
        b.page.keyboard.press("End")
        b.page.wait_for_timeout(300)
        assert b.page.evaluate(w + ".now") <= total
        b.page.focus("[data-wr-action='moment']")
        b.page.keyboard.press("Enter")
        assert b.hidden()["segments"][0]["end_ms"] <= total
        # A seek far past the end lands on the end.
        b.page.evaluate(w + ".seek(999999)")
        b.page.wait_for_timeout(300)
        assert b.page.evaluate(w + ".now") <= total
        # Play and pause from the page's own button.
        b.page.focus("[data-wr-action='toggle']")
        b.page.evaluate(w + ".seek(0)")
        b.page.keyboard.press("Enter")
        b.page.wait_for_function("() => document.querySelector(\"[data-wr-action='toggle']\").getAttribute('aria-pressed') === 'true'")
        b.page.keyboard.press("Enter")
        b.page.wait_for_function("() => document.querySelector(\"[data-wr-action='toggle']\").getAttribute('aria-pressed') === 'false'")
    finally:
        b.close()

def test_fits_a_phone(server):
    with mobile_page("iPhone 13", server.base_url) as page:
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "wr_phone", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "wr_phone", "pass": "pass"})
        page.goto(server.base_url + "/annotate")
        page.wait_for_function("() => { const r = document.querySelector('.web-replay-container'); return r && r._wrReplay && r._wrReplay.total > 0; }")
        assert not layout_problems(page, reachable=[".web-replay-container [data-wr-action='moment']"])


# Last: test servers in one process share their state, so once this one
# starts, the first serves its config too.
@pytest.fixture(scope="module")
def external_server():
    srv = FlaskTestServer(config_file=project("web_replay_ext", external=True))
    if not srv.start():
        pytest.fail("could not start the external-resources project")
    yield srv
    srv.stop()


def test_external_resources_true_lets_the_recording_load_its_images(external_server):
    b = Browser(external_server.base_url, "wr_ext")
    try:
        b.page.wait_for_timeout(1000)
        assert any(u.endswith("/logo.png") for u in b.recorded_site), b.recorded_site
    finally:
        b.close()
