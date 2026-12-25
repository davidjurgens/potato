"""A question keeps the wrapper it was rendered in when a layout places it.

`lock_after_answer` and `display_logic` each render a wrapper around the
question: the one holds the "Lock in answer" button, the other is what is hidden
and shown. Both layout paths moved the question alone and left the wrapper
behind, empty. The button never saw an answer, so it stayed disabled, and a
conditional question was visible from the start.
"""

from __future__ import annotations

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

from tests.playwright.test_base import BasePlaywrightTest  # noqa: E402

# core: runs in .github/workflows/playwright-core.yml (front-end PRs, nightly).
pytestmark = [pytest.mark.playwright, pytest.mark.core]


@pytest.fixture
def page():
    """A browser of its own, like the other core tests: they start Playwright
    themselves, which fails in a worker where conftest's shared one runs."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser.new_page()
        browser.close()


FIRST = {"annotation_type": "radio", "name": "first", "description": "First?",
         "labels": ["a", "b"], "lock_after_answer": True, "layout": {"columns": 2}}
NEXT = {"annotation_type": "radio", "name": "next", "description": "Next?",
        "labels": ["c", "d"], "layout": {"columns": 2},
        "display_logic": {"show_when": [{"schema": "first", "operator": "not_empty"}]}}
PAIR = {"annotation_type": "pairwise", "name": "pair", "description": "Better?",
        "items_key": "responses"}

LAYOUTS = {
    "grid": {"grid": {"columns": 2}},
    "custom_breakpoints": {"grid": {"columns": 2},
                           "breakpoints": {"mobile": 400, "tablet": 700}},
    "groups": {"grid": {"columns": 2},
               "groups": [{"id": "g", "title": "Both", "schemas": ["first", "next"]}]},
}

GEOMETRY = """() => {
    const form = n => document.querySelector(`.annotation-form[data-schema-name="${n}"]`);
    const box = e => e.getBoundingClientRect();
    const grid = form('first').closest(
        '.annotation-form-group-content, .annotation-forms-layout, .annotation-forms-grid');
    return {
        // The content box: a group pads its grid.
        grid: grid.clientWidth - parseFloat(getComputedStyle(grid).paddingLeft)
                               - parseFloat(getComputedStyle(grid).paddingRight),
        first: box(form('first').closest('.answer-lock-container') || form('first')).width,
        next: box(form('next').closest('.display-logic-container') || form('next')).width,
    };
}"""


class TestLayoutKeepsWrappers(BasePlaywrightTest):

    def _open(self, page, server):
        self.register_and_login(page, server)
        page.goto(f"{server.base_url}/annotate")
        page.wait_for_selector(".annotation-forms-layout, .annotation-forms-grid",
                               state="attached")
        page.wait_for_selector("#first input")

    def _check_lock_then_next(self, page):
        button = page.locator('[data-lock-schema="first"] .answer-lock-btn')
        gated = page.locator('.annotation-form[data-schema-name="next"]')
        assert button.is_disabled()
        assert not gated.is_visible(), "the conditional question shows before any answer"

        page.locator("#first input[value='a']").check(force=True)
        page.wait_for_function(
            "() => !document.querySelector('[data-lock-schema=first] .answer-lock-btn').disabled",
            timeout=5000)
        button.click()
        gated.wait_for(state="visible", timeout=5000)
        assert page.locator("#first input[value='b']").is_disabled()

    @pytest.mark.parametrize("layout", list(LAYOUTS))
    def test_lock_and_condition_work_in_a_layout(self, page, make_server, layout):
        server = make_server([FIRST, NEXT], num_items=2,
                             extra_config={"layout": LAYOUTS[layout]})
        self._open(page, server)
        self._check_lock_then_next(page)

        # Both questions asked for two columns, which is the whole grid.
        size = page.evaluate(GEOMETRY)
        assert size["first"] == pytest.approx(size["grid"], abs=2)
        assert size["next"] == pytest.approx(size["grid"], abs=2)

    def test_lock_and_condition_work_beside_a_pairwise_question(self, page, make_server):
        """No layout config: the pairwise page builds its own grid."""
        server = make_server([PAIR, FIRST, NEXT], items=[
            {"id": f"p{i}", "text": "Which reply is better?",
             "responses": [f"one {i}", f"two {i}"]} for i in range(2)])
        self._open(page, server)
        self._check_lock_then_next(page)

    def test_layout_order_places_the_wrapper(self, page, make_server):
        server = make_server([FIRST, NEXT], num_items=2, extra_config={
            "layout": {"grid": {"columns": 1}, "order": ["next", "first"]}})
        self._open(page, server)
        self._check_lock_then_next(page)
        tops = page.evaluate("""() => ['next', 'first'].map(n => document.querySelector(
            `.annotation-form[data-schema-name="${n}"]`).getBoundingClientRect().top)""")
        assert tops[0] < tops[1]
