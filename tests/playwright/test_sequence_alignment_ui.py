"""
sequence_alignment in a real browser, on the sequence-alignment example:

* two clicks on residues mark a region with the picked label; the server
  stores it, and after navigating away and back the list shows it and the
  alignment draws it;
* a region can be added, relabelled and deleted from the keyboard;
* a long alignment is shown a window of columns at a time, and the window
  moves;
* an item whose alignment cannot be read does not block a required item;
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
EXAMPLE = os.path.join(REPO, "examples", "advanced", "sequence-alignment")
IGNORE = shutil.ignore_patterns("annotation_output", "*.sqlite*", ".potato_cache", "layouts",
                                "__pycache__")
FIRST = "family-1"


@pytest.fixture(scope="module")
def server():
    work = os.path.join(create_test_directory("sequence_alignment_ui"), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    data_path = os.path.join(work, "data", "alignments.json")
    with open(data_path) as f:
        items = json.load(f)
    items.append({"id": "broken", "question": "q", "alignment": "not an alignment"})
    with open(data_path, "w") as f:
        json.dump(items, f)
    srv = FlaskTestServer(config_file=os.path.join(work, "config.yaml"))
    if not srv.start():
        pytest.fail("could not start the sequence-alignment project")
    yield srv
    srv.stop()


class Browser:
    def __init__(self, base_url, user):
        from playwright.sync_api import sync_playwright
        self.p = sync_playwright().start()
        self.browser = self.p.chromium.launch()
        self.page = self.browser.new_page(base_url=base_url, viewport={"width": 1280, "height": 1100})
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        try:
            req = self.page.context.request
            req.post(f"{base_url}/register", form={"action": "signup", "email": user, "pass": "pass"})
            req.post(f"{base_url}/auth", form={"action": "login", "email": user, "pass": "pass"})
            self.page.goto("/annotate")
            self.wait_ready()
        except Exception:
            self.close()
            raise

    def wait_ready(self):
        self.page.wait_for_function(
            "() => { const r = document.querySelector('.sequence-alignment-container'); return r && r._saAlignment && r._saAlignment.msa; }")
        self.page.locator(".sa-stage").scroll_into_view_if_needed()
        self.page.wait_for_timeout(300)

    def residue(self, row, column):
        """Viewport pixel of 1-based ``column`` of 0-based ``row``, measured
        from the canvas and the window shown."""
        return self.page.evaluate("""([row, col]) => {
            const a = document.querySelector('.sequence-alignment-container')._saAlignment;
            const c = a.msa.querySelector('canvas'); const r = c.getBoundingClientRect();
            const tw = r.width / a.span, th = a.cfg.tileHeight || 20;
            return [r.x + (col - a.start + 0.5) * tw, r.y + (row + 0.5) * th]; }""", [row, column])

    def hidden(self):
        raw = self.page.input_value(".sequence-alignment-container .annotation-data-input")
        return json.loads(raw) if raw else None

    def stored(self, instance_id):
        body = self.page.context.request.get(f"/get_annotations?instance_id={instance_id}").json()
        raw = (body.get("label_values") or {}).get("regions", {}).get("_data")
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


def test_two_clicks_mark_a_region_and_it_survives_navigating_away_and_back(server):
    b = Browser(server.base_url, "sa_click")
    try:
        b.page.click(".sa-palette [data-sa-label='misaligned']")
        b.page.mouse.click(*b.residue(3, 40))
        b.page.mouse.move(*b.residue(4, 44))
        b.page.mouse.click(*b.residue(4, 44))
        want = {"id": "reg-1", "rows": [3, 4], "sequences": ["var_c", "var_d"], "columns": [40, 44],
                "label": "misaligned"}
        assert b.hidden()["regions"] == [want]
        b.page.wait_for_timeout(1500)
        assert b.stored(FIRST)["regions"] == [want]
        b.go("#next-btn")
        b.go("#prev-btn")
        assert b.page.input_value(".sa-table .sa-select") == "misaligned"
        assert b.page.text_content(".sa-table th") == "var_c–var_d, columns 40–44"
        feats = b.page.evaluate("document.querySelector('.sequence-alignment-container')._saAlignment.features")
        assert [(f["sequences"], f["residues"]) for f in feats] == [({"from": 3, "to": 4}, {"from": 40, "to": 44})]
        assert not b.errors, b.errors
    finally:
        b.close()


def test_escape_cancels_a_started_region(server):
    b = Browser(server.base_url, "sa_esc")
    try:
        b.page.mouse.click(*b.residue(0, 5))
        b.page.keyboard.press("Escape")
        b.page.mouse.click(*b.residue(1, 9))
        assert b.hidden() in (None, {"regions": [], "next_id": 1})
        # The click after Escape started a new region.
        b.page.mouse.click(*b.residue(1, 12))
        assert b.hidden()["regions"][0]["columns"] == [9, 12]
    finally:
        b.close()


def test_regions_from_the_keyboard(server):
    b = Browser(server.base_url, "sa_keys")
    try:
        row = b.page.locator(".sa-add-row")
        row.locator("select").nth(0).select_option(label="var_a")
        row.locator("select").nth(1).select_option(label="var_e")
        row.locator("input").nth(0).fill("21")
        row.locator("input").nth(1).fill("28")
        row.locator("select").nth(2).select_option("motif")
        row.locator(".sa-add-btn").focus()
        b.page.keyboard.press("Enter")
        assert b.hidden()["regions"] == [{"id": "reg-1", "rows": [1, 5], "sequences": ["var_a", "var_e"],
                                          "columns": [21, 28], "label": "motif"}]
        b.page.select_option(".sa-table .sa-select", "unsure")
        assert b.hidden()["regions"][0]["label"] == "unsure"
        b.page.focus(".sa-table button")
        b.page.keyboard.press("Enter")
        assert b.hidden()["regions"] == []
        # Ids are not reused.
        row.locator(".sa-add-btn").click()
        assert b.hidden()["regions"][0]["id"] == "reg-2"
    finally:
        b.close()


def test_a_long_alignment_is_shown_a_window_at_a_time(server):
    b = Browser(server.base_url, "sa_window")
    try:
        a = "document.querySelector('.sequence-alignment-container')._saAlignment"
        span = b.page.evaluate(a + ".span")
        assert span < 100 and b.page.text_content(".sa-shown") == f"Columns 1–{span} / 100"
        assert b.page.get_attribute("nightingale-msa", "display-end") == str(span)
        b.page.click("[data-sa-action='next']")
        assert b.page.get_attribute("nightingale-msa", "display-start") == str(span + 1)
        b.page.wait_for_timeout(400)            # the element redraws on its next frame
        # A click in the moved window lands on the column shown there.
        b.page.mouse.click(*b.residue(0, span + 3))
        b.page.mouse.click(*b.residue(0, span + 5))
        assert b.hidden()["regions"][0]["columns"] == [span + 3, span + 5]
    finally:
        b.close()


def test_an_alignment_that_cannot_be_read_does_not_trap_a_required_item(server):
    b = Browser(server.base_url, "sa_trap")
    try:
        for _ in range(2):
            b.page.mouse.click(*b.residue(0, 2))
            b.page.mouse.click(*b.residue(0, 3))
            b.page.wait_for_timeout(1500)
            b.go("#next-btn", ready=(_ == 0))
        b.page.wait_for_selector(".sa-stage .sa-loading")
        assert "no alignment that can be read" in b.page.text_content(".sa-status")
        assert b.hidden()["unreadable"] == "no_alignment"
    finally:
        b.close()



def test_a_viewer_that_fails_to_load_stores_nothing(server):
    """A network error or a deploy mid-session is not an unreadable
    alignment: the item must still need an answer."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(base_url=server.base_url)
        page.route("**/vendor/nightingale-msa-*/**", lambda route: route.abort())
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "sa_fail", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "sa_fail", "pass": "pass"})
        page.goto("/annotate")
        page.wait_for_selector(".sa-stage [role='alert']")
        assert "could not load" in page.text_content(".sa-status")
        page.wait_for_timeout(1500)
        assert page.input_value(".sequence-alignment-container .annotation-data-input") == ""
        body = req.get(f"/get_annotations?instance_id={FIRST}").json()
        assert not (body.get("label_values") or {}).get("regions")
        browser.close()


def test_repeated_sequence_names_are_told_apart_by_row(server):
    b = Browser(server.base_url, "sa_dupnames")
    try:
        b.page.evaluate("""() => { const a = document.querySelector('.sequence-alignment-container')._saAlignment;
            a.seqs[1].name = 'ref'; a.repeated = null; a.renderAdd(); }""")
        names = b.page.evaluate("[...document.querySelectorAll('.sa-add-row select')[0].options].map(o => o.textContent)")
        assert names[:2] == ["ref (1)", "ref (2)"]
        b.page.locator(".sa-add-row select").nth(1).select_option("1")
        b.page.locator(".sa-add-row select").nth(0).select_option("1")
        b.page.click(".sa-add-btn")
        assert b.page.text_content(".sa-table th").startswith("ref (2), columns")
    finally:
        b.close()

def test_fits_a_phone(server):
    with mobile_page("iPhone 13", server.base_url) as page:
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "sa_phone", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "sa_phone", "pass": "pass"})
        page.goto(server.base_url + "/annotate")
        page.wait_for_function("() => { const r = document.querySelector('.sequence-alignment-container'); return r && r._saAlignment && r._saAlignment.msa; }")
        assert not layout_problems(page, reachable=[".sequence-alignment-container .sa-add-btn"])
