"""
Browser test: context_attribution tags are still on screen after navigating back.

context_attribution renders through consensus_tracking's generator with its
own acts (used_context_correctly / hallucinated_context / ignored_context), so
its restore path is the shared widget seeding from the hidden input. The test
uses the schema's default acts, makes a linked attribution and a standalone
one with real clicks, checks the server, then checks the screen after
Next -> Previous.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import json

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "context_attribution",
        "name": "memory_use",
        "description": "How did the agent use its context?",
        "turns_key": "conversation",
    },
]

ITEMS = [
    {
        "id": f"trace_{n}",
        "text": f"Trace {n}",
        "conversation": [
            {"speaker": "User", "text": f"I'm vegetarian; book dinner before 8pm ({n})."},
            {"speaker": "Assistant", "agent_id": "planner",
             "text": "Noted: vegetarian, seated before 8pm."},
            {"speaker": "Assistant", "agent_id": "planner",
             "text": "You said you prefer late dinners, so 9:15 it is."},
            {"speaker": "Assistant", "agent_id": "planner",
             "text": "I booked the steakhouse."},
        ],
    }
    for n in range(3)
]


@pytest.mark.playwright
class TestContextAttributionPersistence(BasePlaywrightTest):

    @pytest.fixture
    def ca_server(self, make_server):
        return make_server(SCHEMES, items=ITEMS)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _card(self, page, turn):
        return page.locator(f"#memory_use-list .ct-card[data-turn='{turn}']")

    def test_attributions_and_source_turn_survive_navigation(self, page, ca_server):
        self.register_and_login(page, ca_server)
        page.goto(f"{ca_server.base_url}/annotate")
        page.wait_for_selector("#memory_use-list .ct-card[data-turn='3']")
        instance_id = self._instance_id(page)

        # Turn #3 invents a preference; its source is turn #1.
        self._card(page, 2).locator(".ct-act[data-act='hallucinated_context']").click()
        self._card(page, 0).locator(".ct-text").click()
        # Turn #4 ignores the constraint, which takes no source turn.
        self._card(page, 3).locator(".ct-act[data-act='ignored_context']").click()
        self.wait_for_debounce(page)

        expected = [
            {"turn": 2, "act": "hallucinated_context", "agent_id": "planner", "ref": 0},
            {"turn": 3, "act": "ignored_context", "agent_id": "planner"},
        ]
        stored = self.verify_server_annotations(page, ca_server, instance_id)
        value = stored["label_values"]["memory_use"]["memory_use"]
        assert json.loads(value) == expected, stored

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector("#memory_use-list .ct-card[data-turn='3']")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(500)

        shown = page.evaluate("""() => {
            const out = {};
            document.querySelectorAll('#memory_use-list .ct-card').forEach(card => {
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
            "1": {"tagged": False, "badge": "", "selected": None},
            "2": {"tagged": True, "badge": "hallucinated_context → #1",
                  "selected": "hallucinated_context"},
            "3": {"tagged": True, "badge": "ignored_context",
                  "selected": "ignored_context"},
        }, shown
