"""
Browser test: the chosen conjoint profile is still chosen after navigating
away and back.

The annotator picks the second of three profiles. On return that profile's
radio must be checked AND its card drawn as the selected one, with the same
attribute values on it as when it was picked -- a radio checked under an
unhighlighted card, or under a card showing other values, is not the answer
the annotator gave.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

PROFILES = [
    {"price": "$10", "battery": "8 h", "weight": "1.2 kg"},
    {"price": "$15", "battery": "12 h", "weight": "1.5 kg"},
    {"price": "$20", "battery": "20 h", "weight": "2.0 kg"},
]

SCHEMES = [
    {
        "annotation_type": "conjoint",
        "name": "choice",
        "description": "Which laptop would you buy?",
        "profiles_field": "profiles",
        "profiles_per_set": 3,
    },
]

ITEMS = [
    {"id": f"set_{i}", "text": f"Choice set {i}", "profiles": PROFILES}
    for i in range(3)
]


@pytest.mark.playwright
class TestConjointPersistence(BasePlaywrightTest):

    @pytest.fixture
    def conjoint_server(self, make_server):
        return make_server(SCHEMES, items=ITEMS)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _wait_for_profiles(self, page):
        page.wait_for_selector(
            "#choice .conjoint-attr-value[data-attr='price']", timeout=10_000)

    def _away_and_back(self, page, instance_id):
        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        self._wait_for_profiles(page)
        page.wait_for_timeout(500)

    def _shown(self, page):
        return page.evaluate("""() => {
            const form = document.getElementById('choice');
            const checked = form.querySelector('.conjoint-radio:checked');
            const selected = Array.from(form.querySelectorAll('.conjoint-profile-card.conjoint-selected'));
            const values = card => {
                const out = {};
                card.querySelectorAll('.conjoint-attr-value').forEach(c => {
                    out[c.dataset.attr] = c.textContent;
                });
                return out;
            };
            return {
                checked: checked ? checked.value : null,
                selectedCards: selected.map(c => c.dataset.profile),
                selectedValues: selected.length ? values(selected[0]) : null,
            };
        }""")

    def test_chosen_profile_survives_navigation(self, page, conjoint_server):
        self.register_and_login(page, conjoint_server)
        page.goto(f"{conjoint_server.base_url}/annotate")
        self._wait_for_profiles(page)
        instance_id = self._instance_id(page)

        page.click("#choice .conjoint-profile-card[data-profile='2'] .conjoint-select-text")
        expected = {
            "checked": "2",
            "selectedCards": ["2"],
            "selectedValues": PROFILES[1],
        }
        # The click itself drew the choice, so a failure below is the restore.
        assert self._shown(page) == expected
        self.wait_for_debounce(page)

        stored = self.verify_server_annotations(page, conjoint_server, instance_id)
        assert stored["label_values"]["choice"] == {"choice": "2"}, stored

        self._away_and_back(page, instance_id)

        shown = self._shown(page)
        assert shown == expected, shown
