"""
math_input in a real browser, on the math-proof-grading example, with real
keyboard input:

* typing ``1/2`` in the math field makes a fraction, the hidden answer holds
  its LaTeX, and the server stores it; after navigating away and back the
  field shows the fraction again;
* digits typed in the field do not fire the page's label shortcuts (the
  radio on the same page has keys 1-3);
* Clear empties the answer, on the page and on the server;
* with MathLive blocked, a plain LaTeX box takes the answer instead;
* the page fits a phone.
"""

import json
import os
import shutil

import pytest

pytest.importorskip("playwright.sync_api")

from potato.server_utils.schemas.math_input import braced_latex  # noqa: E402
from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.mobile import layout_problems, mobile_page  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

pytestmark = pytest.mark.playwright

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(REPO, "examples", "text", "math-proof-grading")
IGNORE = shutil.ignore_patterns("annotation_output", "*.sqlite*", ".potato_cache", "layouts",
                                "__pycache__")
FIRST, SECOND = "series-telescoping", "integration-by-parts"


@pytest.fixture(scope="module")
def server():
    work = os.path.join(create_test_directory("math_input_ui"), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    import yaml
    path = os.path.join(work, "config.yaml")
    with open(path) as f:
        cfg = yaml.safe_load(f)
    # The math field and a radio with number-key shortcuts on one page.
    keep = []
    for s in cfg["annotation_schemes"]:
        if s["name"] == "verdict":
            s["sequential_key_binding"] = True
            keep.append(s)
        elif s["annotation_type"] == "math_input":
            keep.append(s)
    cfg["annotation_schemes"] = keep
    with open(path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    srv = FlaskTestServer(config_file=path)
    if not srv.start():
        pytest.fail("could not start the math-proof-grading project")
    yield srv
    srv.stop()


class Browser:
    def __init__(self, base_url, user, block_mathlive=False):
        from playwright.sync_api import sync_playwright
        self.p = sync_playwright().start()
        self.browser = self.p.chromium.launch()
        self.page = self.browser.new_page(base_url=base_url, viewport={"width": 1280, "height": 1100})
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        try:
            if block_mathlive:
                self.page.route("**/vendor/mathlive-*/**", lambda route: route.abort())
            req = self.page.context.request
            req.post(f"{base_url}/register", form={"action": "signup", "email": user, "pass": "pass"})
            req.post(f"{base_url}/auth", form={"action": "login", "email": user, "pass": "pass"})
            self.page.goto("/annotate")
            self.page.wait_for_selector(".math-input-container")
        except Exception:
            self.close()
            raise

    def field(self):
        self.page.wait_for_selector(".math-input-container math-field.mi-field")
        return self.page.locator(".math-input-container math-field.mi-field")

    def type_math(self, text):
        """Focus the field, then type at a person's pace: keys sent in the
        same instant as the click arrive before MathLive has focused."""
        self.field().click()
        self.page.wait_for_timeout(200)
        self.page.keyboard.type(text, delay=50)
        self.page.wait_for_timeout(300)

    def hidden(self):
        raw = self.page.input_value(".math-input-container .annotation-data-input")
        return json.loads(raw) if raw else None

    def stored(self, instance_id):
        body = self.page.context.request.get(f"/get_annotations?instance_id={instance_id}").json()
        raw = (body.get("label_values") or {}).get("exact_answer", {}).get("_data")
        return json.loads(raw) if raw else None

    def go(self, button):
        self.page.click(button)
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_selector(".math-input-container")

    def close(self):
        self.browser.close()
        self.p.stop()


def test_a_typed_fraction_is_stored_and_comes_back(server):
    b = Browser(server.base_url, "mi_typed")
    try:
        b.type_math("1/2")
        # MathLive writes \frac12; the scorer reads it as \frac{1}{2}.
        assert braced_latex(b.hidden()["latex"]) == "\\frac{1}{2}"
        assert "1" in b.hidden()["ascii_math"] and "2" in b.hidden()["ascii_math"]
        # Typing "1" in the field is not the radio's shortcut for its first option ...
        assert b.page.locator("input[name*='verdict']:checked").count() == 0
        # ... though the shortcuts work on this page: "2" outside the field.
        b.page.click("h1, .annotation-task-name, body", position={"x": 5, "y": 5})
        b.page.keyboard.press("2")
        b.page.wait_for_timeout(300)
        assert b.page.locator("input[name*='verdict']:checked").count() == 1
        b.page.wait_for_timeout(1500)       # the save debounce
        assert braced_latex(b.stored(FIRST)["latex"]) == "\\frac{1}{2}"
        b.go("#next-btn")
        b.go("#prev-btn")
        b.field()
        b.page.wait_for_timeout(300)
        assert braced_latex(b.page.evaluate(
            "document.querySelector('.math-input-container math-field').value")) == "\\frac{1}{2}"
        assert not b.errors, b.errors
    finally:
        b.close()


def test_tab_leaves_the_field_in_page_order(server):
    """MathLive moves focus itself on Tab, and from a field added after load
    it jumped to the top of the page. Forward goes to Clear; back, to what
    precedes the field."""
    b = Browser(server.base_url, "mi_tab")
    try:
        b.type_math("3")
        b.page.keyboard.press("End")
        b.page.keyboard.press("Tab")
        assert b.page.evaluate("document.activeElement.getAttribute('data-mi-action')") == "clear"
        b.page.keyboard.press("Shift+Tab")
        assert b.page.evaluate("document.activeElement.tagName") == "MATH-FIELD"
        b.page.keyboard.press("Home")
        b.page.keyboard.press("Shift+Tab")
        active = b.page.evaluate("document.activeElement.tagName")
        assert active not in ("MATH-FIELD", "BODY")
        assert b.page.evaluate("""(() => {
            const a = document.activeElement, f = document.querySelector('math-field');
            return !!(a.compareDocumentPosition(f) & Node.DOCUMENT_POSITION_FOLLOWING);
        })()"""), "Shift+Tab should land before the field"
    finally:
        b.close()


def test_clear_empties_the_answer(server):
    b = Browser(server.base_url, "mi_clear")
    try:
        b.type_math("3")
        b.page.wait_for_timeout(1500)
        assert b.stored(FIRST)["latex"] == "3"
        b.page.click(".math-input-container [data-mi-action='clear']")
        b.page.wait_for_timeout(1500)
        # Written as an empty answer, so the save carries it and the server
        # forgets the "3"; it still counts as unanswered.
        assert b.hidden() == {"latex": "", "ascii_math": ""}
        assert b.page.evaluate("document.querySelector('.math-input-container math-field').value") == ""
        assert (b.stored(FIRST) or {}).get("latex") == ""
    finally:
        b.close()


def test_without_mathlive_a_latex_box_takes_the_answer(server):
    b = Browser(server.base_url, "mi_fallback", block_mathlive=True)
    try:
        b.page.wait_for_selector(".math-input-container .mi-fallback:not([hidden])")
        b.page.fill(".math-input-container .mi-fallback-input", "\\frac{1}{2}")
        b.page.wait_for_timeout(1500)
        assert b.hidden()["latex"] == "\\frac{1}{2}"
        assert b.stored(FIRST)["latex"] == "\\frac{1}{2}"
    finally:
        b.close()


def test_fits_a_phone(server):
    with mobile_page("iPhone 13", server.base_url) as page:
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "mi_phone", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "mi_phone", "pass": "pass"})
        page.goto(server.base_url + "/annotate")
        page.wait_for_selector(".math-input-container math-field.mi-field")
        assert not layout_problems(page, reachable=[".math-input-container [data-mi-action='clear']"])


def test_a_command_still_being_typed_is_saved_when_the_field_is_left(server):
    """`\\alpha` before its Space is not in the field's value; leaving the
    field (as clicking Next does) finishes it and saves again."""
    b = Browser(server.base_url, "mi_pending")
    try:
        b.type_math("5\\alpha")
        b.page.click(".math-input-container .mi-title")
        b.page.wait_for_timeout(300)
        stored = b.hidden()
        assert "\\alpha" in stored["latex"], stored
        assert stored["latex"].startswith("5")
    finally:
        b.close()


def test_the_empty_field_spans_the_question(server):
    """The scheme is a flex item; left to size itself, the empty field was a
    sliver about 110 px wide that grew as you typed."""
    b = Browser(server.base_url, "mi_width")
    try:
        b.field()
        widths = b.page.evaluate("""() => {
            const c = document.querySelector('.math-input-container');
            const f = c.querySelector('math-field');
            return [f.getBoundingClientRect().width, c.parentElement.getBoundingClientRect().width];
        }""")
        assert widths[0] > 0.6 * widths[1], widths
    finally:
        b.close()


def test_math_reads_left_to_right_on_a_right_to_left_page(server):
    b = Browser(server.base_url, "mi_rtl")
    try:
        b.field()
        b.page.evaluate("document.documentElement.setAttribute('dir', 'rtl')")
        dirs = b.page.evaluate("""() => [
            getComputedStyle(document.querySelector('.math-input-container math-field')).direction,
            getComputedStyle(document.querySelector('.math-input-container .mi-fallback-input')).direction]""")
        assert dirs == ["ltr", "ltr"]
    finally:
        b.close()


def test_tab_while_a_command_is_being_typed_finishes_it_and_moves_on(server):
    b = Browser(server.base_url, "mi_tabpending")
    try:
        b.type_math("5\\alpha")
        b.page.keyboard.press("Tab")
        b.page.wait_for_timeout(200)
        assert "\\alpha" in b.hidden()["latex"]
        # One more Tab at most (MathLive may first leave the command's slot).
        if b.page.evaluate("document.activeElement.tagName") == "MATH-FIELD":
            b.page.keyboard.press("Tab")
        assert b.page.evaluate("document.activeElement.getAttribute('data-mi-action')") == "clear"
    finally:
        b.close()
