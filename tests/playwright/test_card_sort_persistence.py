"""
Browser test: sorted cards are still in their groups after navigating away
and back.

The annotator drags three of four cards into two groups and leaves one
unsorted. On return each card must sit in the group it was dropped in, the
unsorted one must still be in the source list (and only there), and the group
counters must agree -- not merely the hidden input holding the JSON.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import json

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "card_sort",
        "name": "sort",
        "description": "Sort the foods",
        "mode": "closed",
        "groups": ["Fruit", "Vegetable"],
        "items_field": "foods",
    },
]

ITEMS = [
    {"id": f"foods_{i}", "text": f"Item {i}",
     "foods": ["Apple", "Carrot", "Banana", "Leek"]}
    for i in range(3)
]


@pytest.mark.playwright
class TestCardSortPersistence(BasePlaywrightTest):

    @pytest.fixture
    def sort_server(self, make_server):
        return make_server(SCHEMES, items=ITEMS)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _wait_for_cards(self, page):
        page.wait_for_selector("#sort .card-sort-card", timeout=10_000)

    def _away_and_back(self, page, instance_id):
        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        self._wait_for_cards(page)
        page.wait_for_timeout(500)

    def _drag(self, page, card, group):
        page.locator(f"#sort .card-sort-card:text-is('{card}')").drag_to(
            page.locator(f"#sort .card-sort-group[data-group='{group}'] .card-sort-group-items"))

    def _layout(self, page):
        return page.evaluate("""() => {
            const texts = el => Array.from(el.querySelectorAll('.card-sort-card'))
                .map(c => c.textContent.trim());
            const out = {source: texts(document.getElementById('sort-source-items'))};
            document.querySelectorAll('#sort-groups .card-sort-group').forEach(g => {
                out[g.dataset.group] = {
                    cards: texts(g.querySelector('.card-sort-group-items')),
                    count: g.querySelector('.card-sort-group-count').textContent,
                };
            });
            return out;
        }""")

    def test_card_positions_survive_navigation(self, page, sort_server):
        self.register_and_login(page, sort_server)
        page.goto(f"{sort_server.base_url}/annotate")
        self._wait_for_cards(page)
        instance_id = self._instance_id(page)

        self._drag(page, "Apple", "Fruit")
        self._drag(page, "Carrot", "Vegetable")
        self._drag(page, "Banana", "Fruit")
        expected = {
            "source": ["Leek"],
            "Fruit": {"cards": ["Apple", "Banana"], "count": "2"},
            "Vegetable": {"cards": ["Carrot"], "count": "1"},
        }
        # The drags themselves landed, so a failure below is the restore.
        assert self._layout(page) == expected
        self.wait_for_debounce(page)

        stored = self.verify_server_annotations(page, sort_server, instance_id)
        assert json.loads(stored["label_values"]["sort"]["sort"]) == {
            "Fruit": ["Apple", "Banana"], "Vegetable": ["Carrot"]}, stored

        self._away_and_back(page, instance_id)

        shown = self._layout(page)
        assert shown == expected, shown

    def test_a_restored_card_can_be_moved_to_another_group(self, page, sort_server):
        """A card put back by the restore is dragged out of the group it is in.

        The restore moves the source list's cards into their groups, and those
        cards still said they came from the source list. Dragging one on to
        another group then removed a same-named card from the source list (none
        there) and added a copy to the target, so the card showed in both groups
        and the next save stored it twice.
        """
        self.register_and_login(page, sort_server)
        page.goto(f"{sort_server.base_url}/annotate")
        self._wait_for_cards(page)
        instance_id = self._instance_id(page)

        self._drag(page, "Apple", "Fruit")
        self._drag(page, "Carrot", "Vegetable")
        self.wait_for_debounce(page)
        self._away_and_back(page, instance_id)

        self._drag(page, "Apple", "Vegetable")
        self.wait_for_debounce(page)

        expected = {
            "source": ["Banana", "Leek"],
            "Fruit": {"cards": [], "count": "0"},
            "Vegetable": {"cards": ["Carrot", "Apple"], "count": "2"},
        }
        assert self._layout(page) == expected
        stored = self.verify_server_annotations(page, sort_server, instance_id)
        assert json.loads(stored["label_values"]["sort"]["sort"]) == {
            "Fruit": [], "Vegetable": ["Carrot", "Apple"]}, stored

    def test_a_restored_card_can_be_sent_back_by_keyboard(self, page, sort_server):
        """The keyboard path reads the same group: a restored card is not "already
        in" the unsorted list, and its spoken label names the group it is in."""
        self.register_and_login(page, sort_server)
        page.goto(f"{sort_server.base_url}/annotate")
        self._wait_for_cards(page)
        instance_id = self._instance_id(page)

        self._drag(page, "Apple", "Fruit")
        self.wait_for_debounce(page)
        self._away_and_back(page, instance_id)

        apple = page.locator("#sort .card-sort-card:text-is('Apple')")
        assert apple.get_attribute("aria-label").startswith("Apple. In Fruit.")
        apple.focus()
        page.keyboard.press("Enter")
        page.locator("#sort-source-items").focus()
        page.keyboard.press("Enter")
        self.wait_for_debounce(page)

        assert self._layout(page) == {
            "source": ["Carrot", "Banana", "Leek", "Apple"],
            "Fruit": {"cards": [], "count": "0"},
            "Vegetable": {"cards": [], "count": "0"},
        }
        stored = self.verify_server_annotations(page, sort_server, instance_id)
        assert json.loads(stored["label_values"]["sort"]["sort"]) == {
            "Fruit": [], "Vegetable": []}, stored
