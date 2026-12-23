"""
Browser test: process_reward step marks are still on screen after navigating back.

Two schemes share the page: the default ``first_error`` mode (one click on the
first wrong step marks earlier steps correct and the rest wrong) and
``per_step`` with ``allow_neutral`` (each step judged on its own, neutral
distinct from unmarked). Marks are made by clicking the step buttons, checked
on the server, then checked on screen after Next -> Previous.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import json

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "process_reward",
        "name": "first_err",
        "description": "Click the first incorrect step",
        "steps_key": "steps",
    },
    {
        "annotation_type": "process_reward",
        "name": "each_step",
        "description": "Rate each step",
        "steps_key": "steps",
        "mode": "per_step",
        "allow_neutral": True,
    },
]

ITEMS = [
    {
        "id": f"trace_{n}",
        "text": f"Trace {n}",
        "steps": [
            {"action": f"Read the failing test ({n})"},
            {"action": "Grep for the helper"},
            {"action": "Delete the assertion"},
            {"action": "Run the suite"},
        ],
    }
    for n in range(3)
]


def _step(index, reward):
    """A human-marked (or unmarked) step as the widget stores it."""
    marked = reward is not None
    return {
        "index": index, "reward": reward,
        "source": "human" if marked else None, "verified": marked,
        "ai_reward": None, "ai_reasoning": "", "confidence": None,
    }


@pytest.mark.playwright
class TestProcessRewardPersistence(BasePlaywrightTest):

    @pytest.fixture
    def prm_server(self, make_server):
        return make_server(SCHEMES, items=ITEMS)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _button(self, page, schema, step, kind):
        return page.locator(
            f"#{schema}-steps .prm-step-card[data-step-index='{step}'] .prm-btn-{kind}")

    def _shown(self, page, schema):
        return page.evaluate("""schema => {
            return Array.from(document.querySelectorAll(
                '#' + schema + '-steps .prm-step-card')).map(card => {
                const sel = card.querySelector('.prm-btn.selected');
                const state = ['prm-correct', 'prm-incorrect', 'prm-neutral', 'prm-unmarked']
                    .filter(c => card.classList.contains(c));
                return {
                    state: state.join(' '),
                    status: card.querySelector('.prm-step-status').textContent,
                    selected: sel ? sel.getAttribute('data-value') : null,
                };
            });
        }""", schema)

    def test_step_marks_survive_navigation(self, page, prm_server):
        self.register_and_login(page, prm_server)
        page.goto(f"{prm_server.base_url}/annotate")
        page.wait_for_selector("#first_err-steps .prm-step-card[data-step-index='3']")
        page.wait_for_selector("#each_step-steps .prm-step-card[data-step-index='3']")
        instance_id = self._instance_id(page)

        # first_error: step 3 is the first wrong one.
        self._button(page, "first_err", 2, "incorrect").click()
        # per_step: correct, neutral, wrong, and step 4 left unmarked.
        self._button(page, "each_step", 0, "correct").click()
        self._button(page, "each_step", 1, "neutral").click()
        self._button(page, "each_step", 2, "incorrect").click()
        self.wait_for_debounce(page)

        stored = self.verify_server_annotations(page, prm_server, instance_id)
        values = stored["label_values"]
        assert json.loads(values["first_err"]["first_err"]) == {
            "steps": [_step(0, 1), _step(1, 1), _step(2, -1), _step(3, -1)],
            "mode": "first_error",
        }, stored
        assert json.loads(values["each_step"]["each_step"]) == {
            "steps": [_step(0, 1), _step(1, 0), _step(2, -1), _step(3, None)],
            "mode": "per_step",
        }, stored

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector("#first_err-steps .prm-step-card[data-step-index='3']")
        page.wait_for_selector("#each_step-steps .prm-step-card[data-step-index='3']")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(500)

        correct = {"state": "prm-correct", "status": "✓ correct", "selected": "1"}
        wrong = {"state": "prm-incorrect", "status": "✗ incorrect", "selected": "-1"}
        neutral = {"state": "prm-neutral", "status": "○ neutral", "selected": "0"}
        unmarked = {"state": "prm-unmarked", "status": "", "selected": None}
        assert self._shown(page, "first_err") == [correct, correct, wrong, wrong]
        assert self._shown(page, "each_step") == [correct, neutral, wrong, unmarked]


INLINE_SCHEMES = [
    {
        "annotation_type": "process_reward",
        "name": "cot_rewards",
        "description": "Verify each reasoning step",
        "steps_key": "cot_steps",
        "step_text_key": "text",
        "mode": "per_step",
        "allow_neutral": True,
        "inline_with_trace": True,
    },
]

INLINE_ITEMS = [
    {
        "id": f"cot_{n}",
        "text": f"How much do 6 notebooks at $3 cost with 25% off? ({n})",
        # The shape cot_segmentation writes, which the cot_trace display reads.
        "cot_steps": [
            {"index": 0, "type": "reasoning", "text": "Base cost is 6 x $3 = $18."},
            {"index": 1, "type": "reasoning",
             "text": "The discount applies because 6 is at least 4."},
            {"index": 2, "type": "reasoning", "text": "25% of $18 is $5.50."},
        ],
    }
    for n in range(3)
]

INLINE_DISPLAY = {
    "instance_display": {
        "fields": [
            {"key": "text", "type": "text", "label": "Problem"},
            {"key": "cot_steps", "type": "cot_trace", "label": "Reasoning"},
        ],
    },
}


@pytest.mark.playwright
class TestProcessRewardInlinePersistence(BasePlaywrightTest):
    """``inline_with_trace`` injects the controls into the trace display and
    restores through a different path (``buildInline``/``initStepModel``)."""

    @pytest.fixture
    def inline_server(self, make_server):
        return make_server(INLINE_SCHEMES, items=INLINE_ITEMS,
                           extra_config=INLINE_DISPLAY)

    def _card(self, step):
        return f"[data-turn-index='{step}'] .prm-step-card.prm-inline"

    def _shown(self, page):
        return page.evaluate("""() => Array.from(document.querySelectorAll(
                '[data-turn-index] .prm-step-card.prm-inline')).map(card => {
            const sel = card.querySelector('.prm-btn.selected');
            const state = ['prm-correct', 'prm-incorrect', 'prm-neutral', 'prm-unmarked']
                .filter(c => card.classList.contains(c));
            return {
                step: card.getAttribute('data-step-index'),
                state: state.join(' '),
                selected: sel ? sel.getAttribute('data-value') : null,
            };
        })""")

    def test_inline_step_marks_survive_navigation(self, page, inline_server):
        self.register_and_login(page, inline_server)
        page.goto(f"{inline_server.base_url}/annotate")
        page.wait_for_selector(self._card(2))
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id

        page.click(self._card(0) + " .prm-btn-correct")
        page.click(self._card(1) + " .prm-btn-neutral")
        page.click(self._card(2) + " .prm-btn-incorrect")
        self.wait_for_debounce(page)

        stored = self.verify_server_annotations(page, inline_server, instance_id)
        assert json.loads(stored["label_values"]["cot_rewards"]["cot_rewards"]) == {
            "steps": [_step(0, 1), _step(1, 0), _step(2, -1)],
            "mode": "per_step",
        }, stored

        # By id: the trace's "Jump to next unverified" button also says "Next".
        page.click("#next-btn")
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        page.click("#prev-btn")
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector(self._card(2))
        page.wait_for_timeout(500)

        assert self._shown(page) == [
            {"step": "0", "state": "prm-correct", "selected": "1"},
            {"step": "1", "state": "prm-neutral", "selected": "0"},
            {"step": "2", "state": "prm-incorrect", "selected": "-1"},
        ]
