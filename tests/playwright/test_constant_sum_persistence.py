"""
Browser test: a constant_sum allocation is still on screen after navigating back.

Both input modes are covered. Number boxes start empty and sliders start at
``min_per_item`` (0), so every value entered differs from what a reset would
show. The "Allocated" line is checked too: it is drawn by the widget's own
script, which only runs when something fires an input event.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

LABELS = ["price", "quality", "service"]

NUMBER_SCHEMES = [
    {
        "annotation_type": "constant_sum",
        "name": "budget",
        "description": "Split 100 points by importance",
        "labels": LABELS,
        "total_points": 100,
    },
]

SLIDER_SCHEMES = [
    {
        "annotation_type": "constant_sum",
        "name": "budget",
        "description": "Split 100 points by importance",
        "labels": LABELS,
        "total_points": 100,
        "input_type": "slider",
    },
]


@pytest.mark.playwright
class TestConstantSumPersistence(BasePlaywrightTest):

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _input(self, page, label):
        return page.locator(f"[data-constant-sum-group='budget'][label_name='{label}']")

    def _shown(self, page):
        return page.evaluate("""() => {
            const out = {values: {}, readouts: {}};
            document.querySelectorAll('[data-constant-sum-group="budget"]').forEach(inp => {
                const name = inp.getAttribute('label_name');
                out.values[name] = inp.value;
                const r = document.getElementById('constant-sum-val-' + inp.id);
                if (r) out.readouts[name] = r.textContent.trim();
            });
            const alloc = document.getElementById('constant-sum-allocated-budget');
            out.allocated = alloc.textContent.replace(/\\s+/g, ' ').trim();
            out.remaining = document.getElementById('constant-sum-remaining-budget')
                .textContent.replace(/\\s+/g, ' ').trim();
            return out;
        }""")

    def _away_and_back(self, page, instance_id):
        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector("[data-constant-sum-group='budget']")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(800)

    def test_number_allocation_survives_navigation(self, page, make_server):
        srv = make_server(NUMBER_SCHEMES)
        self.register_and_login(page, srv)
        page.goto(f"{srv.base_url}/annotate")
        page.wait_for_selector(".constant-sum-number")
        page.wait_for_timeout(800)
        instance_id = self._instance_id(page)

        for label, points in (("price", "50"), ("quality", "30"), ("service", "20")):
            self._input(page, label).click()
            page.keyboard.type(points)
        expected = {"price": "50", "quality": "30", "service": "20"}
        assert self._shown(page)["values"] == expected
        self.wait_for_debounce(page, 2000)

        stored = self.verify_server_annotations(page, srv, instance_id)
        assert stored.get("label_values", {}).get("budget") == expected, stored

        self._away_and_back(page, instance_id)

        assert self._shown(page) == {
            "values": expected,
            "readouts": {},
            "allocated": "Allocated: 100 / 100",
            "remaining": "Remaining: 0",
        }

    def test_slider_allocation_survives_navigation(self, page, make_server):
        srv = make_server(SLIDER_SCHEMES)
        self.register_and_login(page, srv)
        page.goto(f"{srv.base_url}/annotate")
        page.wait_for_selector(".constant-sum-slider")
        page.wait_for_timeout(800)
        instance_id = self._instance_id(page)

        # Keyboard on the sliders: one point per ArrowUp.
        for label, presses in (("price", 40), ("quality", 35)):
            self._input(page, label).focus()
            for _ in range(presses):
                page.keyboard.press("ArrowUp")
        # Moving one slider of a budget answers the whole budget, so the
        # untouched one is stored as its 0.
        expected = {"price": "40", "quality": "35", "service": "0"}
        assert self._shown(page)["values"] == expected
        self.wait_for_debounce(page, 2000)

        stored = self.verify_server_annotations(page, srv, instance_id)
        assert stored.get("label_values", {}).get("budget") == expected, stored

        self._away_and_back(page, instance_id)

        assert self._shown(page) == {
            "values": expected,
            "readouts": expected,
            "allocated": "Allocated: 75 / 100",
            "remaining": "Remaining: 25",
        }
