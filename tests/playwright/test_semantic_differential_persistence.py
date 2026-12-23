"""
Browser test: semantic differential ratings are still on screen after navigating back.

Each adjective pair is a row of radios drawn as round buttons. The test rates
two rows away from the centre point and checks, after navigating back, that
the same buttons are checked and drawn selected, and that nothing else is.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "semantic_differential",
        "name": "impression",
        "description": "Rate the product description",
        "pairs": [["Good", "Bad"], ["Strong", "Weak"], ["Active", "Passive"]],
        "scale_points": 7,
    },
]

EXPECTED = {"Good__Bad": "2", "Strong__Weak": "6"}


@pytest.mark.playwright
class TestSemanticDifferentialPersistence(BasePlaywrightTest):

    @pytest.fixture
    def sd_server(self, make_server):
        return make_server(SCHEMES)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _button(self, page, pair, value):
        return page.locator(
            f".semantic-differential-radio[label_name='{pair}'][value='{value}']"
            " + label.semantic-differential-button")

    def _shown(self, page):
        """Per row: the checked value, and every value drawn as selected.

        "Drawn selected" compares each button's background with the
        first-row-centre button's, so it reads what the annotator sees.
        """
        return page.evaluate("""() => {
            const out = {};
            const plain = getComputedStyle(document.querySelector(
                '.semantic-differential-radio:not(:checked) + .semantic-differential-button:not(.center)'
            )).backgroundColor;
            document.querySelectorAll('.semantic-differential-row').forEach(row => {
                const radios = row.querySelectorAll('.semantic-differential-radio');
                const pair = radios[0].getAttribute('label_name');
                const checked = Array.from(radios).filter(r => r.checked).map(r => r.value);
                const drawn = Array.from(radios).filter(r => !r.nextElementSibling.classList.contains('center')
                    && getComputedStyle(r.nextElementSibling).backgroundColor !== plain)
                    .map(r => r.value);
                out[pair] = {checked, drawn};
            });
            return out;
        }""")

    def test_ratings_survive_navigation(self, page, sd_server):
        self.register_and_login(page, sd_server)
        page.goto(f"{sd_server.base_url}/annotate")
        page.wait_for_selector(".semantic-differential-button")
        page.wait_for_timeout(800)
        instance_id = self._instance_id(page)

        for pair, value in EXPECTED.items():
            self._button(page, pair, value).click()
        self.wait_for_debounce(page, 2000)

        stored = self.verify_server_annotations(page, sd_server, instance_id)
        assert stored.get("label_values", {}).get("impression") == EXPECTED, stored

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector(".semantic-differential-button")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(800)

        assert self._shown(page) == {
            "Good__Bad": {"checked": ["2"], "drawn": ["2"]},
            "Strong__Weak": {"checked": ["6"], "drawn": ["6"]},
            "Active__Passive": {"checked": [], "drawn": []},
        }
