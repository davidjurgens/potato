"""
vega_chart in a real browser, on the chart-review example:

* the chart is drawn as SVG inside the sandboxed frame, and the frame grows
  to the chart;
* the frame runs with an opaque origin: it cannot read the page, and the
  page's cookies and DOM are out of its reach;
* a specification that loads data from a URL makes no request, and the page
  says the data was not loaded;
* a hostile title or expression does not run script in the page;
* a malformed specification is reported, not drawn;
* answers to the ordinary schemes beside it survive navigating away and back;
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
EXAMPLE = os.path.join(REPO, "examples", "advanced", "chart-review")
IGNORE = shutil.ignore_patterns("annotation_output", "*.sqlite*", ".potato_cache", "layouts", "__pycache__")
HOSTILE = {
    "$schema": "https://vega.github.io/schema/vega-lite/v6.json",
    "title": "<img src=x onerror=\"parent.__pwned=1\">",
    "data": {"values": [{"a": 1}, {"a": 2}]},
    "transform": [{"calculate": "parent.__pwned = 2", "as": "b"}],
    "mark": "bar",
    "encoding": {"y": {"field": "a", "type": "quantitative"}},
}


@pytest.fixture(scope="module")
def server():
    work = os.path.join(create_test_directory("vega_chart_ui"), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    path = os.path.join(work, "data", "charts.json")
    with open(path) as f:
        items = json.load(f)
    items += [{"id": "hostile", "question": "q", "chart": HOSTILE},
              {"id": "broken", "question": "q", "chart": {"mark": "nonsense", "encoding": 3}}]
    with open(path, "w") as f:
        json.dump(items, f)
    srv = FlaskTestServer(config_file=os.path.join(work, "config.yaml"))
    if not srv.start():
        pytest.fail("could not start the chart-review project")
    yield srv
    srv.stop()


class Browser:
    def __init__(self, base_url, user, viewport=None):
        from playwright.sync_api import sync_playwright
        self.p = sync_playwright().start()
        self.browser = self.p.chromium.launch()
        self.page = self.browser.new_page(base_url=base_url, viewport=viewport or {"width": 1280, "height": 1000})
        self.errors, self.requests = [], []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("request", lambda r: self.requests.append(r.url))
        req = self.page.context.request
        req.post(f"{base_url}/register", form={"action": "signup", "email": user, "pass": "pass"})
        req.post(f"{base_url}/auth", form={"action": "login", "email": user, "pass": "pass"})
        self.page.goto("/annotate")

    def frame(self):
        handle = self.page.wait_for_selector(".vega-chart-display .vc-frame")
        return handle.content_frame()

    def wait_drawn(self):
        self.page.wait_for_function(
            "() => { const r = document.querySelector('.vega-chart-display');"
            " return r && (r.dataset.vcState === 'drawn' || r.dataset.vcState === 'error'); }", timeout=20000)

    def answer_and_next(self):
        self.page.check("input[name='answers_question'][value='yes']", force=True) \
            if self.page.locator("input[name='answers_question'][value='yes']").count() else \
            self.page.click("text=yes")
        self.page.wait_for_timeout(1200)
        before = self.page.input_value("#instance_id")
        self.page.click("#next-btn")
        self.page.wait_for_function(
            "(old) => document.getElementById('instance_id').value !== old", arg=before)
        self.page.wait_for_load_state("networkidle")

    def close(self):
        self.browser.close()
        self.p.stop()


def test_the_chart_is_drawn_in_an_opaque_frame_that_grows_to_fit(server):
    b = Browser(server.base_url, "vc_draw")
    try:
        b.wait_drawn()
        f = b.frame()
        f.wait_for_selector("#vc-chart svg")
        assert f.locator("#vc-chart svg .mark-line path").count() == 2      # North and South
        assert f.evaluate("() => window.origin") == "null"
        # The frame cannot reach the page it sits in.
        assert f.evaluate("() => { try { return parent.document.title; } catch (e) { return 'blocked'; } }") == "blocked"
        h = b.page.evaluate("document.querySelector('.vc-frame').getBoundingClientRect().height")
        assert 250 < h < 900
        assert b.page.text_content(".vc-status") == ""
        assert not b.errors, b.errors
        # Opened on its own, the frame page is still opaque (its CSP sandboxes it).
        b.page.goto("/vega_chart/frame")
        assert b.page.evaluate("() => window.origin") == "null"
    finally:
        b.close()


def test_data_from_a_url_is_not_requested(server):
    b = Browser(server.base_url, "vc_url")
    try:
        for _ in range(3):
            b.wait_drawn()
            b.answer_and_next()
        b.wait_drawn()
        assert "regional_sales.csv" in b.page.text_content(".vc-note")
        assert not [u for u in b.requests if "regional_sales" in u]
        # Drawn (empty), and the note is not repeated as a warning.
        assert b.page.get_attribute(".vega-chart-display", "data-vc-state") == "drawn"
        assert "regional_sales" not in b.page.text_content(".vc-status")
    finally:
        b.close()


def test_a_hostile_specification_runs_nothing_in_the_page(server):
    b = Browser(server.base_url, "vc_hostile")
    try:
        for _ in range(4):
            b.wait_drawn()
            b.answer_and_next()
        b.wait_drawn()
        b.page.wait_for_timeout(500)
        assert b.page.evaluate("window.__pwned") is None
        assert b.page.locator(".vega-chart-display img").count() == 0
    finally:
        b.close()


def test_a_broken_specification_is_reported(server):
    b = Browser(server.base_url, "vc_broken")
    try:
        for _ in range(5):
            b.wait_drawn()
            b.answer_and_next()
        b.wait_drawn()
        assert b.page.text_content(".vc-status").startswith("The chart could not be drawn")
        assert b.page.get_attribute(".vc-status", "role") == "alert"
    finally:
        b.close()


def test_answers_beside_the_chart_survive_navigating_away_and_back(server):
    b = Browser(server.base_url, "vc_persist")
    try:
        b.wait_drawn()
        b.page.click("text=partly")
        b.page.click("text=wrong aggregation")
        b.page.wait_for_timeout(1500)
        before = b.page.input_value("#instance_id")
        b.page.click("#next-btn")
        b.page.wait_for_function("(old) => document.getElementById('instance_id').value !== old", arg=before)
        b.page.wait_for_load_state("networkidle")
        b.page.click("#prev-btn")
        b.page.wait_for_function("(old) => document.getElementById('instance_id').value === old", arg=before)
        b.page.wait_for_load_state("networkidle")
        assert b.page.is_checked("input[name='answers_question'][value='partly']") or \
            b.page.locator("input[value='partly']:checked").count() == 1
        assert b.page.locator("input[value='wrong aggregation']:checked").count() == 1
        b.wait_drawn()
        b.frame().wait_for_selector("#vc-chart svg")
    finally:
        b.close()


def test_fits_a_phone(server):
    with mobile_page("iPhone 13", server.base_url) as page:
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "vc_phone", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "vc_phone", "pass": "pass"})
        page.goto(server.base_url + "/annotate")
        page.wait_for_selector(".vega-chart-display .vc-frame")
        assert not layout_problems(page, reachable=["#next-btn"])
