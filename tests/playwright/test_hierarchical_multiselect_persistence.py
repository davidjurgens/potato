"""
Browser test: hierarchical_multiselect choices are still ticked after
navigating away and back.

The annotator opens a collapsed branch, ticks a nested leaf and a top-level
leaf, and the page must show both ticked again on return -- with the nested
one's branch open, and the selected-label tags drawn -- not merely hold the
comma-joined value in the hidden input.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "hierarchical_multiselect",
        "name": "topic",
        "description": "Pick every topic that applies",
        "taxonomy": {
            "Animals": {
                "Mammals": ["Dog", "Cat"],
                "Birds": ["Eagle"],
            },
            "Plants": ["Tree", "Fern"],
        },
    },
]


@pytest.mark.playwright
class TestHierarchicalMultiselectPersistence(BasePlaywrightTest):

    @pytest.fixture
    def hier_server(self, make_server):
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
        page.wait_for_selector("#hier-tree-topic .hier-checkbox")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(500)

    def test_nested_and_top_level_choices_survive_navigation(self, page, hier_server):
        self.register_and_login(page, hier_server)
        page.goto(f"{hier_server.base_url}/annotate")
        page.wait_for_selector("#hier-tree-topic .hier-checkbox")
        instance_id = self._instance_id(page)

        tree = page.locator("#hier-tree-topic")
        # Open Animals > Mammals, then tick Dog; open Plants, tick Tree.
        tree.locator(".hier-node[data-node-id='Animals'] > .hier-node-row .hier-toggle").click()
        tree.locator(".hier-node[data-node-id='Animals.Mammals'] > .hier-node-row .hier-toggle").click()
        tree.locator(".hier-checkbox[value='Dog']").click()
        tree.locator(".hier-node[data-node-id='Plants'] > .hier-node-row .hier-toggle").click()
        tree.locator(".hier-checkbox[value='Tree']").click()
        self.wait_for_debounce(page)

        stored = self.verify_server_annotations(page, hier_server, instance_id)
        assert stored["label_values"]["topic"] == {"selected_labels": "Dog,Tree"}, stored

        self._away_and_back(page, instance_id)

        shown = page.evaluate("""() => {
            const tree = document.getElementById('hier-tree-topic');
            const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
            const checked = Array.from(tree.querySelectorAll('.hier-checkbox:checked'));
            return {
                checked: checked.map(cb => cb.value),
                checkedVisible: checked.map(cb => visible(cb)),
                tags: Array.from(document.querySelectorAll('#hier-tags-topic .hier-tag'))
                    .map(t => t.textContent),
                mammalsOpen: tree.querySelector(
                    ".hier-node[data-node-id='Animals.Mammals'] > .hier-node-row .hier-toggle")
                    .getAttribute('aria-expanded'),
            };
        }""")
        assert shown == {
            "checked": ["Dog", "Tree"],
            "checkedVisible": [True, True],
            "tags": ["Dog", "Tree"],
            "mammalsOpen": "true",
        }, shown
