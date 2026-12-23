"""
Browser test: an extractive_qa answer is still highlighted after navigating
away and back.

The annotator drags across a word in the passage. On return the page must
show that word highlighted in the passage and named as the selected answer,
not merely hold the offsets in the hidden input.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import json

import pytest

from tests.playwright.test_base import BasePlaywrightTest

PASSAGE = "The Eiffel Tower stands in Paris and was finished in 1889."
ANSWER = "Paris"

SCHEMES = [
    {
        "annotation_type": "extractive_qa",
        "name": "qa",
        "description": "Highlight the answer in the passage",
        "question_field": "question",
        "passage_field": "passage",
    },
]

ITEMS = [
    {
        "id": f"qa_{i}",
        "text": f"Item {i}",
        "question": "Where is the Eiffel Tower?",
        "passage": PASSAGE,
    }
    for i in range(3)
]


@pytest.mark.playwright
class TestExtractiveQaPersistence(BasePlaywrightTest):

    @pytest.fixture
    def qa_server(self, make_server):
        return make_server(SCHEMES, items=ITEMS)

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
        page.wait_for_function(
            "() => { const p = document.getElementById('qa-passage'); return !!(p && p.textContent.trim().length > 0); }", timeout=10_000)
        page.wait_for_timeout(500)

    def _drag_select(self, page, text):
        """Drag the mouse across ``text`` inside the passage."""
        box = page.evaluate("""(needle) => {
            const el = document.getElementById('qa-passage');
            const node = el.firstChild;
            const start = node.textContent.indexOf(needle);
            const r = document.createRange();
            r.setStart(node, start);
            r.setEnd(node, start + needle.length);
            const b = r.getBoundingClientRect();
            return {x: b.left, y: b.top, w: b.width, h: b.height};
        }""", text)
        y = box["y"] + box["h"] / 2
        page.mouse.move(box["x"] + 1, y)
        page.mouse.down()
        page.mouse.move(box["x"] + box["w"] / 2, y)
        page.mouse.move(box["x"] + box["w"] - 1, y)
        page.mouse.up()

    def test_highlighted_answer_survives_navigation(self, page, qa_server):
        self.register_and_login(page, qa_server)
        page.goto(f"{qa_server.base_url}/annotate")
        page.wait_for_function(
            "() => { const p = document.getElementById('qa-passage'); return !!(p && p.textContent.trim().length > 0); }", timeout=10_000)
        instance_id = self._instance_id(page)

        self._drag_select(page, ANSWER)
        self.wait_for_debounce(page)

        start = PASSAGE.index(ANSWER)
        stored = self.verify_server_annotations(page, qa_server, instance_id)
        record = json.loads(stored["label_values"]["qa"]["qa"])
        assert record == {
            "answer_text": ANSWER,
            "start": start,
            "end": start + len(ANSWER),
            "unanswerable": False,
        }, record

        self._away_and_back(page, instance_id)

        shown = page.evaluate("""() => {
            const passage = document.getElementById('qa-passage');
            const marks = Array.from(passage.querySelectorAll('.eqa-highlight'));
            // Offset of the highlight inside the passage text, so a mark on
            // the wrong occurrence (or the wrong place) does not pass.
            let offset = null;
            if (marks.length) {
                const r = document.createRange();
                r.setStart(passage, 0);
                r.setEndBefore(marks[0]);
                offset = r.toString().length;
            }
            return {
                passage: passage.textContent,
                highlights: marks.map(m => m.textContent),
                offset: offset,
                answer: document.getElementById('qa-answer-text').textContent,
            };
        }""")
        assert shown == {
            "passage": PASSAGE,
            "highlights": [ANSWER],
            "offset": start,
            "answer": ANSWER,
        }, shown
