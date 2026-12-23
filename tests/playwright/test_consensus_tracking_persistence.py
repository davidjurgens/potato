"""
Browser test: consensus_tracking tags are still on screen after navigating back.

The widget draws its turn cards from the item's ``conversation`` field and
seeds its tags from the hidden input before wiring events. Tags are made with
real clicks (an act button, then the referenced turn's card for a linked act),
checked on the server, and then checked on screen after Next -> Previous.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import json

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "consensus_tracking",
        "name": "deliberation",
        "description": "Tag each turn of the discussion",
        "turns_key": "conversation",
    },
]

ITEMS = [
    {
        "id": f"discussion_{n}",
        "text": f"Discussion {n}",
        "conversation": [
            {"speaker": "alice", "text": f"Let's ship option A ({n})."},
            {"speaker": "bob", "text": "Agreed, A is the safer choice."},
            {"speaker": "carol", "text": "Then A it is."},
        ],
    }
    for n in range(3)
]


@pytest.mark.playwright
class TestConsensusTrackingPersistence(BasePlaywrightTest):

    @pytest.fixture
    def ct_server(self, make_server):
        return make_server(SCHEMES, items=ITEMS)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _card(self, page, turn):
        return page.locator(f"#deliberation-list .ct-card[data-turn='{turn}']")

    def test_tags_and_reference_survive_navigation(self, page, ct_server):
        self.register_and_login(page, ct_server)
        page.goto(f"{ct_server.base_url}/annotate")
        page.wait_for_selector("#deliberation-list .ct-card[data-turn='2']")
        instance_id = self._instance_id(page)

        # Turn #2 agrees with turn #1: the linked act, then a click on #1.
        self._card(page, 1).locator(".ct-act[data-act='agreement']").click()
        self._card(page, 0).locator(".ct-text").click()
        # Turn #3 is a decision, which stands alone.
        self._card(page, 2).locator(".ct-act[data-act='decision']").click()
        self.wait_for_debounce(page)

        expected = [
            {"turn": 1, "act": "agreement", "agent_id": "bob", "ref": 0},
            {"turn": 2, "act": "decision", "agent_id": "carol"},
        ]
        stored = self.verify_server_annotations(page, ct_server, instance_id)
        value = stored["label_values"]["deliberation"]["deliberation"]
        assert json.loads(value) == expected, stored

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector("#deliberation-list .ct-card[data-turn='2']")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(500)

        shown = page.evaluate("""() => {
            const out = {};
            document.querySelectorAll('#deliberation-list .ct-card').forEach(card => {
                const sel = card.querySelector('.ct-act.selected');
                out[card.getAttribute('data-turn')] = {
                    tagged: card.classList.contains('ct-tagged'),
                    badge: card.querySelector('.ct-tag-badge').textContent,
                    selected: sel ? sel.getAttribute('data-act') : null,
                };
            });
            return out;
        }""")
        assert shown == {
            "0": {"tagged": False, "badge": "", "selected": None},
            "1": {"tagged": True, "badge": "agreement → #1", "selected": "agreement"},
            "2": {"tagged": True, "badge": "decision", "selected": "decision"},
        }, shown
