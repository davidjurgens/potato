"""
Browser test: a soft_label distribution is still on screen after navigating back.

The sliders start at an even split (34/33/33), so the test moves all three
away from it: a restore that left the page at its rendered default, or one
that put the numbers back in a different proportion, fails.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "soft_label",
        "name": "stance",
        "description": "How likely is each stance?",
        "labels": ["favor", "against", "neutral"],
        "total": 100,
    },
]

EXPECTED = {"favor": "60", "against": "25", "neutral": "15"}


@pytest.mark.playwright
class TestSoftLabelPersistence(BasePlaywrightTest):

    @pytest.fixture
    def sl_server(self, make_server):
        return make_server(SCHEMES)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _slider(self, page, label):
        return page.locator(f".soft-label-slider[label_name='{label}']")

    def _shown(self, page):
        return page.evaluate("""() => {
            const out = {sliders: {}, readouts: {}, bars: {}};
            document.querySelectorAll('.soft-label-slider').forEach((s, i) => {
                const name = s.getAttribute('label_name');
                out.sliders[name] = s.value;
                out.readouts[name] = document.getElementById(
                    'soft-label-val-' + s.id).textContent.trim();
                out.bars[name] = document.getElementById(
                    'soft-label-bar-stance-' + i).style.width;
            });
            out.allocated = document.getElementById(
                'soft-label-allocated-stance').textContent.replace(/\\s+/g, ' ').trim();
            out.remaining = document.getElementById(
                'soft-label-remaining-stance').textContent.replace(/\\s+/g, ' ').trim();
            return out;
        }""")

    def test_distribution_survives_navigation(self, page, sl_server):
        self.register_and_login(page, sl_server)
        page.goto(f"{sl_server.base_url}/annotate")
        page.wait_for_selector(".soft-label-slider")
        page.wait_for_timeout(800)
        instance_id = self._instance_id(page)

        # Keyboard on the sliders: End puts all the mass on "favor", then each
        # ArrowUp on another label takes one point from the rest.
        self._slider(page, "favor").focus()
        page.keyboard.press("End")
        self._slider(page, "against").focus()
        for _ in range(25):
            page.keyboard.press("ArrowUp")
        self._slider(page, "neutral").focus()
        for _ in range(15):
            page.keyboard.press("ArrowUp")
        assert self._shown(page)["sliders"] == EXPECTED
        self.wait_for_debounce(page, 2000)

        stored = self.verify_server_annotations(page, sl_server, instance_id)
        assert stored.get("label_values", {}).get("stance") == EXPECTED, stored

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector(".soft-label-slider")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(800)

        assert self._shown(page) == {
            "sliders": EXPECTED,
            "readouts": EXPECTED,
            "bars": {"favor": "60%", "against": "25%", "neutral": "15%"},
            "allocated": "Allocated: 100 / 100",
            "remaining": "Remaining: 0",
        }

    def test_a_restored_distribution_is_not_redistributed(self, page, sl_server):
        """Restoring sets the sliders one at a time, each with an input event.

        The widget took every input event for a drag and moved the other
        sliders to keep the sum, so between one slider being set and the next
        the siblings were rewritten from numbers about to be replaced: a
        teammate's 20/30/50 arrived on screen as something else. Navigation
        hid it because the server renders every value before the restore
        events fire; a live update (``potatoApplyRemoteLabels``, what
        collab.js calls) sets them in sequence from the old distribution.
        """
        self.register_and_login(page, sl_server)
        page.goto(f"{sl_server.base_url}/annotate")
        page.wait_for_selector(".soft-label-slider")
        page.wait_for_timeout(800)

        self._slider(page, "favor").focus()
        page.keyboard.press("End")
        self._slider(page, "against").focus()
        for _ in range(25):
            page.keyboard.press("ArrowUp")
        self._slider(page, "neutral").focus()
        for _ in range(15):
            page.keyboard.press("ArrowUp")
        assert self._shown(page)["sliders"] == EXPECTED

        incoming = {"favor": "20", "against": "30", "neutral": "50"}
        page.evaluate("d => window.potatoApplyRemoteLabels({stance: d})", incoming)

        shown = self._shown(page)
        assert shown["sliders"] == incoming, shown
        assert shown["readouts"] == incoming, shown
        assert shown["allocated"] == "Allocated: 100 / 100", shown

        # A teammate clears the answer: every slider is restored as '', which
        # a range input shows as its midpoint (50/50/50, "150 / 100"). The
        # widget goes back to its starting split instead.
        page.evaluate("() => window.potatoApplyRemoteLabels({stance: null})")
        page.wait_for_timeout(100)
        shown = self._shown(page)
        start = {"favor": "34", "against": "33", "neutral": "33"}
        assert shown["sliders"] == start, shown
        assert shown["readouts"] == start, shown
        assert shown["allocated"] == "Allocated: 100 / 100", shown
