"""
Browser test: a visual analogue scale mark is still on screen after navigating back.

The scale starts at its midpoint (50.0), so the test moves it to 80: a restore
that left it at the rendered default fails. ``show_value`` is on, so the
readout is checked too, in the one-decimal form the widget formats it to,
and it has to read "—" on an item nobody has marked.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "vas",
        "name": "pain",
        "description": "How much pain does the speaker describe?",
        "left_label": "None",
        "right_label": "Worst imaginable",
        "show_value": True,
        "precision": 1,
    },
]


@pytest.mark.playwright
class TestVasPersistence(BasePlaywrightTest):

    @pytest.fixture
    def vas_server(self, make_server):
        return make_server(SCHEMES)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _shown(self, page):
        return page.evaluate("""() => {
            const input = document.querySelector('.vas-input[schema="pain"]');
            const readout = input.closest('form').querySelector('.vas-readout');
            return {value: input.value, readout: readout.textContent.trim()};
        }""")

    def test_mark_survives_navigation(self, page, vas_server):
        self.register_and_login(page, vas_server)
        page.goto(f"{vas_server.base_url}/annotate")
        page.wait_for_selector(".vas-input")
        page.wait_for_timeout(800)
        instance_id = self._instance_id(page)
        # Unmarked: the thumb sits at its starting point, the readout is empty.
        # annotation.js used to write the starting value ("50") into it.
        assert self._shown(page) == {"value": "50", "readout": "—"}

        # Keyboard on the scale: End takes it to 100, PageDown twice to 80.
        page.locator(".vas-input").focus()
        page.keyboard.press("End")
        page.keyboard.press("PageDown")
        page.keyboard.press("PageDown")
        assert self._shown(page) == {"value": "80", "readout": "80.0"}
        self.wait_for_debounce(page, 2000)

        stored = self.verify_server_annotations(page, vas_server, instance_id)
        assert stored.get("label_values", {}).get("pain") == {"pain": "80"}, stored

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        page.wait_for_selector(".vas-input")
        page.wait_for_timeout(800)
        assert self._shown(page) == {"value": "50", "readout": "—"}
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector(".vas-input")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(800)

        assert self._shown(page) == {"value": "80", "readout": "80.0"}
