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


ASKED = {"annotation_type": "radio", "name": "first", "description": "First?",
         "labels": ["a", "b"]}
GATED = {"annotation_type": "radio", "name": "next", "description": "Next?",
         "labels": ["c", "d"],
         "display_logic": {"show_when": [{"schema": "first", "operator": "not_empty"}]}}
AFTER = {"annotation_type": "radio", "name": "after", "description": "After?",
         "labels": ["e", "f"]}

BOXES = """() => Object.fromEntries(['first', 'next', 'after'].map(n => {
    const b = document.querySelector(`.annotation-form[data-schema-name="${n}"]`)
        .getBoundingClientRect();
    return [n, {top: Math.round(b.top), left: Math.round(b.left),
                width: Math.round(b.width)}];
}))"""


class TestHiddenQuestionTakesNoCell(BasePlaywrightTest):
    """A hidden conditional question used to keep its grid cell: in two columns
    the question after it sat a row lower, beside an empty space."""

    def _open(self, page, server):
        self.register_and_login(page, server)
        page.goto(f"{server.base_url}/annotate")
        page.wait_for_selector("#first input")

    @pytest.mark.parametrize("layout", ["grid", "groups", "pairwise", "flow"])
    def test_the_next_question_takes_the_cell(self, page, make_server, layout):
        if layout == "flow":
            # No layout config at all: .annotation_schema is a wrapping flex row.
            server = make_server([ASKED, GATED, AFTER], num_items=2)
        elif layout == "pairwise":
            # No layout config: the pairwise page builds its own grid.
            server = make_server([PAIR, ASKED, GATED, AFTER], items=[
                {"id": f"p{i}", "text": "Which reply is better?",
                 "responses": [f"one {i}", f"two {i}"]} for i in range(2)])
        else:
            grid = {"grid": {"columns": 2}}
            if layout == "groups":
                grid["groups"] = [{"id": "g", "title": "All",
                                   "schemas": ["first", "next", "after"]}]
            server = make_server([ASKED, GATED, AFTER], num_items=2,
                                 extra_config={"layout": grid})
        self._open(page, server)

        hidden = page.evaluate(BOXES)
        page.locator("#first input[value='a']").check(force=True)
        page.locator('.annotation-form[data-schema-name="next"]').wait_for(
            state="visible", timeout=5000)
        shown = page.evaluate(BOXES)

        # The cell the question appears in is the one the next question held
        # while it was hidden, and that one moves on.
        assert shown["next"] == hidden["after"], (hidden, shown)
        assert shown["after"] != hidden["after"], (hidden, shown)
        # And once shown it is as wide as the question it replaced. In the flex
        # row its wrapper used to shrink to about 100px.
        assert shown["next"]["width"] == pytest.approx(hidden["after"]["width"], abs=2)

    def test_one_column_has_no_extra_gap(self, page, make_server):
        server = make_server([ASKED, GATED, AFTER], num_items=2, extra_config={
            "layout": {"grid": {"columns": 1, "gap": "1rem"}}})
        self._open(page, server)
        gap = page.evaluate("""() => {
            const box = n => document.querySelector(
                `.annotation-form[data-schema-name="${n}"]`).getBoundingClientRect();
            return box('after').top - box('first').bottom;
        }""")
        assert gap == pytest.approx(16, abs=1)


TREE = {"annotation_type": "phylo_tree", "name": "tree", "description": "Mark the branches.",
        "tree_field": "tree", "branch_labels": [{"name": "Foreground"}, {"name": "Background"}],
        "display_logic": {"show_when": [{"schema": "first", "operator": "not_empty"}]}}
TREE_ITEMS = [{"id": f"t{i}", "text": "Mark the ape branches.",
               "tree": "((Human:0.1,Chimp:0.1):0.2,(Mouse:0.3,Rat:0.3):0.1,Fish:0.6);"}
              for i in range(2)]

TREE_LAYOUTS = {
    "flow": None,
    "grid": {"grid": {"columns": 1}},
    "grid_two_columns": {"grid": {"columns": 2}},
    # The tree spans 2 of 3 columns; custom breakpoints set spans with !important.
    "custom_breakpoints_span_two": {"grid": {"columns": 3},
                                    "breakpoints": {"mobile": 400, "tablet": 700}},
}


class TestHiddenWidgetKeepsItsWidth(BasePlaywrightTest):
    """A phylo_tree sizes its drawing to its card when the page loads, while it
    is still hidden. Taken out of the layout with display: none it had no width
    then and stayed at its 240px minimum once shown."""

    @pytest.mark.parametrize("motion", ["full", "reduced"])
    @pytest.mark.parametrize("layout", list(TREE_LAYOUTS))
    def test_the_tree_fills_its_card_once_shown(self, page, make_server, layout, motion):
        extra = {"layout": TREE_LAYOUTS[layout]} if TREE_LAYOUTS[layout] else {}
        tree = dict(TREE, layout={"columns": 2}) if "span_two" in layout else TREE
        server = make_server([ASKED, tree], items=TREE_ITEMS, extra_config=extra)
        page.emulate_media(reduced_motion="reduce" if motion == "reduced" else "no-preference")
        self.register_and_login(page, server)
        page.goto(f"{server.base_url}/annotate")
        page.wait_for_selector("#first input")
        page.wait_for_selector('.annotation-form[data-schema-name="tree"] .pt-stage svg',
                               state="attached", timeout=10000)

        page.locator("#first input[value='a']").check(force=True)
        page.locator('.annotation-form[data-schema-name="tree"]').wait_for(
            state="visible", timeout=5000)
        size = page.evaluate("""() => {
            const stage = document.querySelector(
                '.annotation-form[data-schema-name="tree"] .pt-stage');
            return {stage: stage.clientWidth,
                    svg: Number(stage.querySelector('svg').getAttribute('width'))};
        }""")
        assert size["stage"] > 300, size
        assert size["svg"] == pytest.approx(size["stage"] - 16, abs=4), size


NOTES = {"annotation_type": "text", "name": "notes", "description": "Notes?",
         "display_logic": {"show_when": [{"schema": "first", "operator": "not_empty"}]}}


class TestWrapperWidthInFlow(BasePlaywrightTest):

    def test_a_radio_inside_the_question_does_not_make_it_compact(self, page, make_server):
        """segment-questions.js puts radio forms inside an audio or video form.
        Those must not size the audio form's wrapper as a compact question."""
        server = make_server([ASKED, NOTES, AFTER], num_items=2)
        self.register_and_login(page, server)
        page.goto(f"{server.base_url}/annotate")
        page.wait_for_selector("#first input")
        page.locator("#first input[value='a']").check(force=True)
        notes = page.locator('.annotation-form[data-schema-name="notes"]')
        notes.wait_for(state="visible", timeout=5000)
        width = """() => document.querySelector('.annotation-form[data-schema-name="notes"]')
            .closest('.display-logic-container').getBoundingClientRect().width"""
        row = page.evaluate("""() => document.querySelector('.annotation-form[data-schema-name="notes"]')
            .closest('.annotation_schema').clientWidth""")
        assert page.evaluate(width) == pytest.approx(row, abs=2)

        page.evaluate("""() => {
            const nested = document.createElement('div');
            nested.className = 'shadcn-radio-container';
            document.querySelector('.annotation-form[data-schema-name="notes"]').appendChild(nested);
        }""")
        assert page.evaluate(width) == pytest.approx(row, abs=2)


ENTITIES = {"annotation_type": "span", "name": "entities", "description": "Entities",
            "labels": ["PERSON", "TRIGGER"],
            "display_logic": {"show_when": [{"schema": "first", "operator": "not_empty"}]}}
EVENTS = {"annotation_type": "event_annotation", "name": "events", "description": "Events",
          "span_schema": "entities",
          "event_types": [{"type": "MEET", "trigger_labels": ["TRIGGER"],
                           "arguments": [{"role": "who", "entity_types": ["PERSON"]}]}]}


class TestHiddenSpanBesideEvents(BasePlaywrightTest):

    def test_a_hidden_span_question_is_measured_at_the_row_width(self, page, make_server):
        """The span and event pairing rule gave the hidden wrapper width: auto,
        a fraction of the row. Hidden, it takes the row's width like every
        hidden question in the default flow: what it gets once shown depends
        on the questions beside it, and it never gets more than the row."""
        server = make_server([ASKED, ENTITIES, EVENTS], num_items=2)
        self.register_and_login(page, server)
        page.goto(f"{server.base_url}/annotate")
        page.wait_for_selector("#first input")
        size = page.evaluate("""() => {
            const wrap = document.querySelector('.annotation-form[data-schema-name="entities"]')
                .closest('.display-logic-container');
            return {hidden: wrap.getBoundingClientRect().width,
                    row: wrap.closest('.annotation_schema').clientWidth};
        }""")
        assert size["hidden"] == pytest.approx(size["row"], abs=2), size
