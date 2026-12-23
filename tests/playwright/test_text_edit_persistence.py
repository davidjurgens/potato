"""
Browser test: a text_edit correction is still in the editor after navigating
away and back.

The annotator rewrites the pre-filled draft. On return the editor must show
the edited text -- not the original draft it is pre-filled with -- and the
edit-distance counters and word diff must describe that edit.

The existing ``test_text_edit_accept_unchanged_ui.py`` covers a line left as
it was, where the restored and the pre-filled text are the same string; it
cannot tell a restore from a fresh pre-fill.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import json

import pytest

from tests.playwright.test_base import BasePlaywrightTest

ORIGINAL = "the cat sat on the mat"
EDITED = "the dog sat on the red mat"

SCHEMES = [
    {
        "annotation_type": "text_edit",
        "name": "fix",
        "description": "Correct the draft",
        "source_field": "draft",
    },
]

ITEMS = [
    {"id": f"draft_{i}", "text": f"Item {i}", "draft": ORIGINAL}
    for i in range(3)
]


@pytest.mark.playwright
class TestTextEditPersistence(BasePlaywrightTest):

    @pytest.fixture
    def edit_server(self, make_server):
        return make_server(SCHEMES, items=ITEMS)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _wait_for_editor(self, page):
        page.wait_for_function(
            "() => { const e = document.getElementById('fix-editor');"
            " return !!(e && e.value.trim()); }", timeout=10_000)

    def _away_and_back(self, page, instance_id):
        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        self._wait_for_editor(page)
        page.wait_for_timeout(500)

    def test_edited_text_survives_navigation(self, page, edit_server):
        self.register_and_login(page, edit_server)
        page.goto(f"{edit_server.base_url}/annotate")
        self._wait_for_editor(page)
        instance_id = self._instance_id(page)

        page.click("#fix-editor")
        page.fill("#fix-editor", EDITED)
        self.wait_for_debounce(page)

        stored = self.verify_server_annotations(page, edit_server, instance_id)
        record = json.loads(stored["label_values"]["fix"]["fix"])
        assert record == {
            "edited_text": EDITED,
            "original_text": ORIGINAL,
            "edit_distance_chars": 7,
            "edit_distance_words": 2,
        }, record

        self._away_and_back(page, instance_id)

        shown = page.evaluate("""() => {
            const diff = document.getElementById('fix-diff-content');
            const words = cls => Array.from(diff.querySelectorAll(cls))
                .map(s => s.textContent);
            return {
                editor: document.getElementById('fix-editor').value,
                source: document.getElementById('fix-source-text').textContent,
                words: document.getElementById('fix-word-dist').textContent,
                chars: document.getElementById('fix-char-dist').textContent,
                inserted: words('.text-edit-diff-ins'),
                deleted: words('.text-edit-diff-del'),
            };
        }""")
        assert shown == {
            "editor": EDITED,
            "source": ORIGINAL,
            "words": "2",
            "chars": "7",
            "inserted": ["dog", "red"],
            "deleted": ["cat"],
        }, shown
