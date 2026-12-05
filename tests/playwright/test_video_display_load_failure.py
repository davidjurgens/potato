"""A video display whose file will not load must say so.

The video example's clip answered 404 and the item showed an empty player
with no message, so the annotator saw a blank item and nothing to act on.
Runs a copy of ``examples/video/video-annotation`` with item 1 pointed at a
file that is not there and item 2 at a real one.
"""

import json
import os
import shutil

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

# core: runs in .github/workflows/playwright-core.yml (front-end PRs, nightly).
# These tests catch a race on some loads, not every load. CI retries a
# failed test twice (RERUNS in tests.yml), which would let a regression pass
# on a lucky retry, so they are exempt: one failure fails the run.
pytestmark = [pytest.mark.playwright, pytest.mark.core, pytest.mark.flaky(reruns=0)]

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(REPO, "examples", "video", "video-annotation")


@pytest.fixture(scope="module")
def server():
    work = os.path.join(create_test_directory("video_load_failure"), "video-annotation")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=shutil.ignore_patterns("annotation_output"))
    data = os.path.join(work, "data", "video-as-input.json")
    rows = [json.loads(line) for line in open(data) if line.strip()]
    rows[0]["video"] = "/media/no-such-clip.mp4"
    with open(data, "w") as fh:
        fh.write("\n".join(json.dumps(r) for r in rows) + "\n")
    srv = FlaskTestServer(config_file=os.path.join(work, "config.yaml"))
    if not srv.start():
        pytest.fail("could not start the example server")
    yield srv
    srv.stop()


def _open(server, p, user):
    browser = p.chromium.launch()
    context = browser.new_context()
    context.request.post(f"{server.base_url}/register", form={"email": user, "pass": "pw"})
    context.request.post(f"{server.base_url}/auth", form={"email": user, "pass": "pw"})
    page = context.new_page()
    page.goto(f"{server.base_url}/annotate")
    return browser, page


def test_a_missing_file_is_reported_with_the_server_answer(server):
    with sync_playwright() as p:
        browser, page = _open(server, p, "video_missing")
        note = page.locator(".display-type-video .video-error")
        note.wait_for(timeout=8000)
        text = note.inner_text()
        hidden = page.locator("video.display-video").get_attribute("hidden")
        browser.close()
    assert "could not be loaded" in text
    assert "404" in text
    assert hidden is not None


def test_a_playable_file_shows_no_error(server):
    with sync_playwright() as p:
        browser, page = _open(server, p, "video_ok")
        page.locator("#next-btn").click()
        page.wait_for_load_state()
        page.wait_for_function(
            "() => { const v = document.querySelector('video.display-video');"
            " return v && v.readyState >= 1; }", timeout=8000)
        count = page.locator(".display-type-video .video-error").count()
        browser.close()
    assert count == 0


# --- The failure check must not read "not started yet" as "failed" ----------
#
# PR #196. For <video><source></video> the resource selection algorithm sets
# networkState to NETWORK_NO_SOURCE as its first step, before it has looked at
# the <source>, and Chromium starts the actual load from a timer. The manager
# read NETWORK_NO_SOURCE at init as "every source failed", probed the URL, got
# a 200 and hid a playable clip behind "cannot play its format". Whether that
# happened depended on how the page was reached. In Chromium the video is still
# at NETWORK_NO_SOURCE at DOMContentLoaded (where the manager is built) when
# the page opens in a new tab with a warm cache: 29 of 30 such loads on master
# showed the error. A fresh context, a reload or #next-btn arrive at LOADING
# every time, so the test above, which uses exactly those, could never reach
# the window. WebKit is at NO_SOURCE at DOMContentLoaded on every load.
#
# These tests take the timing out: they put a fresh copy of the <video> into
# the page and construct the manager in the same task, which is the state the
# page-load race leaves it in. The first assertion in each checks that premise
# against the real browser, so the test cannot pass by missing the window.

# Replace the rendered <video> with a fresh copy. With init=True the manager is
# constructed in the same task, before the browser has started the load.
_FRESH_VIDEO = """
({init}) => {
  const c = document.querySelector('.instance-display-container');
  c.querySelectorAll('.video-error').forEach(n => n.remove());
  const old = c.querySelector('video.display-video');
  const fresh = old.cloneNode(true);
  fresh.hidden = false;
  fresh.removeAttribute('data-load-failed');
  window.__loadstart = false;
  window.__sourceFailed = false;
  fresh.addEventListener('loadstart', () => { window.__loadstart = true; });
  fresh.querySelector('source').addEventListener('error', () => { window.__sourceFailed = true; });
  old.replaceWith(fresh);
  const at = {networkState: fresh.networkState, readyState: fresh.readyState};
  if (init) new window.instanceDisplayManager.constructor();
  return at;
}
"""

NETWORK_NO_SOURCE = 3
RECHECK_WAIT_MS = 4000  # comfortably past the manager's recheck delay


def test_a_playable_file_checked_before_its_load_starts_shows_no_error(server):
    with sync_playwright() as p:
        browser, page = _open(server, p, "video_race_ok")
        with page.expect_navigation():
            page.locator("#next-btn").click()
        page.wait_for_function(
            "() => { const v = document.querySelector('video.display-video');"
            " return v && !v.dataset.sourceUrl.includes('no-such-clip'); }",
            timeout=8000)
        at = page.evaluate(_FRESH_VIDEO, {"init": True})
        page.wait_for_function(
            "() => document.querySelector('video.display-video').readyState >= 1",
            timeout=8000)
        page.wait_for_timeout(RECHECK_WAIT_MS)
        notes = page.locator(".display-type-video .video-error").all_inner_texts()
        hidden = page.locator("video.display-video").get_attribute("hidden")
        browser.close()
    # The window the bug lives in: the manager ran before the load started.
    assert at["networkState"] == NETWORK_NO_SOURCE, at
    assert notes == []
    assert hidden is None


def test_a_missing_file_that_failed_before_the_check_is_still_reported(server):
    """The case the init-time state check exists for: the <source> error fired
    before the manager attached its listener, so only the state is left."""
    with sync_playwright() as p:
        browser, page = _open(server, p, "video_race_missing")
        page.evaluate(_FRESH_VIDEO, {"init": False})
        page.wait_for_function("() => window.__sourceFailed", timeout=8000)
        state = page.evaluate(
            "() => { const v = document.querySelector('video.display-video');"
            " return {networkState: v.networkState, readyState: v.readyState,"
            " loadstart: window.__loadstart, error: !!v.error}; }")
        page.evaluate("() => { new window.instanceDisplayManager.constructor(); }")
        note = page.locator(".display-type-video .video-error")
        note.wait_for(timeout=RECHECK_WAIT_MS + 4000)
        text = note.inner_text()
        browser.close()
    # The state a failed <source> leaves: no media error, nothing loaded, and
    # the load that did start finished before the manager could see it.
    assert state == {"networkState": NETWORK_NO_SOURCE, "readyState": 0,
                     "loadstart": True, "error": False}, state
    assert "404" in text


def test_a_playable_file_opened_in_a_new_tab_shows_no_error(server):
    """The production path: the second page of a context, with a warm cache.

    Records the video's state at DOMContentLoaded from a listener registered
    before the page's own scripts, i.e. what the manager sees when it is built.
    Whether this path lands in the window depends on the engine and the
    machine, so the test skips rather than passes when it does not.
    """
    with sync_playwright() as p:
        browser, page = _open(server, p, "video_new_tab_ok")
        with page.expect_navigation():
            page.locator("#next-btn").click()
        page.wait_for_function(
            "() => document.querySelector('video.display-video').readyState >= 1",
            timeout=8000)
        url = page.url
        tab = page.context.new_page()
        tab.add_init_script("""
          document.addEventListener('DOMContentLoaded', () => {
            const v = document.querySelector('video.display-video');
            window.__atDCL = v ? v.networkState : null;
          });
        """)
        tab.goto(url)
        at_dcl = tab.evaluate("() => window.__atDCL")
        src = tab.evaluate("() => document.querySelector('video.display-video').dataset.sourceUrl")
        tab.wait_for_timeout(RECHECK_WAIT_MS)
        notes = tab.locator(".display-type-video .video-error").all_inner_texts()
        browser.close()
    if at_dcl != NETWORK_NO_SOURCE:
        pytest.skip(f"this engine reached DOMContentLoaded at networkState {at_dcl}, "
                    "outside the window; the clone tests above still cover it")
    assert "no-such-clip" not in src
    assert notes == []
