"""
Browser test: a range_slider range is still on screen after navigating back.

The widget opens unset (thumbs at the ends, no band, no numbers) and is drawn
by its own script from two hidden inputs, so the hidden inputs being right
says nothing about what the annotator sees. The test sets 20-70 with the
keyboard and checks the thumbs, the band and the numbers after coming back.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "range_slider",
        "name": "age_range",
        "description": "What age range is the speaker?",
        "min_value": 0,
        "max_value": 100,
        "step": 1,
        "left_label": "0",
        "right_label": "100",
    },
]

UNSET = {
    "unset": True, "thumb_low": "0%", "thumb_high": "100%",
    "low_text": "0", "high_text": "100",
}


@pytest.mark.playwright
class TestRangeSliderPersistence(BasePlaywrightTest):

    @pytest.fixture
    def rs_server(self, make_server):
        return make_server(SCHEMES)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _shown(self, page, full=False):
        shown = page.evaluate("""() => {
            const $ = id => document.getElementById(id);
            const fill = $('range-slider-fill-age_range');
            return {
                unset: $('range-slider-track-age_range').classList.contains('range-slider-unset'),
                thumb_low: $('range-slider-thumb-low-age_range').style.left,
                thumb_high: $('range-slider-thumb-high-age_range').style.left,
                fill: [fill.style.left, fill.style.width],
                low_text: $('range-slider-low-val-age_range').textContent.trim(),
                high_text: $('range-slider-high-val-age_range').textContent.trim(),
                aria: [$('range-slider-thumb-low-age_range').getAttribute('aria-valuenow'),
                       $('range-slider-thumb-high-age_range').getAttribute('aria-valuenow')],
            };
        }""")
        if not full:
            shown = {k: shown[k] for k in UNSET}
        return shown

    def _wait_loaded(self, page):
        page.wait_for_selector("#range-slider-thumb-low-age_range")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(800)

    def test_range_survives_navigation(self, page, rs_server):
        self.register_and_login(page, rs_server)
        page.goto(f"{rs_server.base_url}/annotate")
        self._wait_loaded(page)
        instance_id = self._instance_id(page)
        assert self._shown(page) == UNSET

        # Keyboard on the thumbs: Shift+Arrow moves ten steps.
        page.locator("#range-slider-thumb-low-age_range").focus()
        page.keyboard.press("Shift+ArrowRight")
        page.keyboard.press("Shift+ArrowRight")
        page.locator("#range-slider-thumb-high-age_range").focus()
        for _ in range(3):
            page.keyboard.press("Shift+ArrowLeft")
        self.wait_for_debounce(page, 2000)

        stored = self.verify_server_annotations(page, rs_server, instance_id)
        assert stored.get("label_values", {}).get("age_range") == {
            "range_low": "20", "range_high": "70"}, stored

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self._wait_loaded(page)
        # The next item is unanswered and must look it.
        assert self._shown(page) == UNSET
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        self._wait_loaded(page)

        assert self._shown(page, full=True) == {
            "unset": False,
            "thumb_low": "20%",
            "thumb_high": "70%",
            "fill": ["20%", "50%"],
            "low_text": "20",
            "high_text": "70",
            "aria": ["20", "70"],
        }
