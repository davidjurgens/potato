"""
Browser test: a confidence rating is still on screen after navigating back.

Both modes are covered. The slider starts at its midpoint (50), so the test
moves it to 73: a restore that left it at the rendered default fails. The
Likert mode is a row of radios drawn as buttons, so the test checks the
button is drawn selected, not only that the radio is checked.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "confidence",
        "name": "conf_slider",
        "description": "How sure are you?",
        "scale_type": "slider",
    },
    {
        "annotation_type": "confidence",
        "name": "conf_likert",
        "description": "How sure are you, on a scale?",
        "scale_type": "likert",
    },
]


@pytest.mark.playwright
class TestConfidencePersistence(BasePlaywrightTest):

    @pytest.fixture
    def conf_server(self, make_server):
        return make_server(SCHEMES)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _away_and_back(self, page, instance_id):
        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector(".confidence-slider")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(800)

    def _shown(self, page):
        return page.evaluate("""() => {
            const slider = document.querySelector('.confidence-slider');
            const readout = document.getElementById('confidence-val-' + slider.id);
            const checked = document.querySelector(
                '.confidence-radio[schema="conf_likert"]:checked');
            const bg = v => getComputedStyle(document.querySelector(
                '.confidence-radio[schema="conf_likert"][value="' + v + '"]'
                + ' ~ .confidence-likert-button')).backgroundColor;
            return {
                slider: slider.value,
                readout: readout.textContent.trim(),
                likert: checked ? checked.value : null,
                likert_drawn_selected: !!checked && bg(checked.value) !== bg('1'),
            };
        }""")

    def test_slider_and_likert_survive_navigation(self, page, conf_server):
        self.register_and_login(page, conf_server)
        page.goto(f"{conf_server.base_url}/annotate")
        page.wait_for_selector(".confidence-slider")
        page.wait_for_timeout(800)
        instance_id = self._instance_id(page)

        # Keyboard on the slider: End takes it to 100, then 27 steps down.
        page.locator(".confidence-slider").focus()
        page.keyboard.press("End")
        for _ in range(27):
            page.keyboard.press("ArrowDown")
        # A real click on the "Confident" button (value 4).
        page.click(".confidence-likert-option:has(input[value='4'])")
        assert self._shown(page)["slider"] == "73"
        self.wait_for_debounce(page, 2000)

        stored = self.verify_server_annotations(page, conf_server, instance_id)
        values = stored.get("label_values", {})
        assert values.get("conf_slider") == {"confidence_level": "73"}, stored
        assert values.get("conf_likert") == {"4": "4"}, stored

        self._away_and_back(page, instance_id)

        assert self._shown(page) == {
            "slider": "73",
            "readout": "73",
            "likert": "4",
            "likert_drawn_selected": True,
        }
