"""
Browser test: error_span marks are still on screen after navigating back.

Errors are marked the way a rater does it: drag the mouse across a phrase in
the scheme's text, pick a type and severity in the popup, and Save. The
server must hold the exact errors, and after Next -> Previous the text must
show the same marks (extent, severity class), the error list the same
entries, and the score the same value.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import json

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "error_span",
        "name": "mqm",
        "description": "Mark translation errors",
        "error_types": [
            {"name": "Accuracy", "subtypes": ["Mistranslation", "Omission"]},
            {"name": "Fluency"},
        ],
    },
]

TEXT = "The cat sleep on the mat while the dog barks loudly."

ITEMS = [{"id": "doc_0", "text": TEXT}] + [
    {"id": f"doc_{n}", "text": f"Another sentence number {n}."} for n in (1, 2)
]


@pytest.mark.playwright
class TestErrorSpanPersistence(BasePlaywrightTest):

    @pytest.fixture
    def es_server(self, make_server):
        return make_server(SCHEMES, items=ITEMS)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _drag_select(self, page, phrase):
        """Press the mouse on the first character of *phrase* in the scheme's
        text and release it on the last, like a rater selecting it."""
        box = page.evaluate("""phrase => {
            // The phrase sits in one text node; earlier marks split the text.
            const box = document.getElementById('mqm-text');
            const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
            let node, at = -1;
            while ((node = walker.nextNode()) && (at = node.textContent.indexOf(phrase)) < 0) {}
            const charRect = i => {
                const r = document.createRange();
                r.setStart(node, i); r.setEnd(node, i + 1);
                return r.getBoundingClientRect();
            };
            const first = charRect(at), last = charRect(at + phrase.length - 1);
            return {x0: first.left + 1, y0: first.top + first.height / 2,
                    x1: last.right - 1, y1: last.top + last.height / 2};
        }""", phrase)
        page.mouse.move(box["x0"], box["y0"])
        page.mouse.down()
        page.mouse.move(box["x1"], box["y1"], steps=8)
        page.mouse.up()
        page.wait_for_selector("#mqm-popup", state="visible")

    def _mark(self, page, phrase, error_type, severity):
        self._drag_select(page, phrase)
        assert page.inner_text("#mqm-popup-selection") == f"“{phrase}”"
        page.select_option("#mqm-popup-type", error_type)
        page.click(f"#mqm-popup input[name='error-span-severity-mqm'][value='{severity}']")
        page.click("#mqm-popup .error-span-popup-save")
        page.wait_for_selector("#mqm-popup", state="hidden")

    def test_marked_errors_survive_navigation(self, page, es_server):
        self.register_and_login(page, es_server)
        page.goto(f"{es_server.base_url}/annotate")
        page.wait_for_function(
            "t => (document.getElementById('mqm-text') || {}).textContent === t",
            arg=TEXT)
        instance_id = self._instance_id(page)
        assert instance_id == "doc_0"

        self._mark(page, "sleep", "Fluency", "Minor")
        self._mark(page, "dog barks", "Accuracy::Mistranslation", "Major")
        self.wait_for_debounce(page)

        stored = self.verify_server_annotations(page, es_server, instance_id)
        assert json.loads(stored["label_values"]["mqm"]["mqm"]) == {
            "errors": [
                {"start": 8, "end": 13, "text": "sleep", "type": "Fluency",
                 "subtype": "", "severity": "Minor"},
                {"start": 35, "end": 44, "text": "dog barks", "type": "Accuracy",
                 "subtype": "Mistranslation", "severity": "Major"},
            ],
            "score": 94,
        }, stored

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector("#mqm-text .error-span-marked")
        # Let every post-load step (populateInputValues, instance-ready) run.
        page.wait_for_timeout(500)

        shown = page.evaluate("""() => ({
            text: document.getElementById('mqm-text').textContent,
            marks: Array.from(document.querySelectorAll('#mqm-text .error-span-marked'))
                .map(m => [m.textContent, m.className, m.title]),
            list: Array.from(document.querySelectorAll(
                '#mqm-error-items .error-span-list-item'))
                .map(li => li.querySelector('.error-span-list-text').textContent + ' | ' +
                           li.querySelector('.error-span-list-type').textContent + ' | ' +
                           li.querySelector('.error-span-list-severity').textContent),
            score: document.getElementById('mqm-score-value').textContent,
        })""")
        assert shown == {
            "text": TEXT,
            "marks": [
                ["sleep", "error-span-marked error-span-sev-minor", "Fluency, Minor"],
                ["dog barks", "error-span-marked error-span-sev-major",
                 "Accuracy/Mistranslation, Major"],
            ],
            "list": ['"sleep" | Fluency | Minor',
                     '"dog barks" | Accuracy/Mistranslation | Major'],
            "score": "94",
        }, shown
