"""
Browser test: rubric_eval scores are still selected after navigating away and
back.

The annotator scores two criteria on different points of the scale. On return
each criterion's row must show the radio for the score given, and only that
one -- a restore that put both rows' answers into one group, or matched by
value across rows, would show the wrong cell.

Persistence is checked by navigating away and back, never ``page.reload()``
(browsers cache form state across a refresh).
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest

SCHEMES = [
    {
        "annotation_type": "rubric_eval",
        "name": "rubric",
        "description": "Score the response on each criterion",
        "criteria": [
            {"name": "clarity", "description": "Is it easy to follow?"},
            {"name": "accuracy", "description": "Is it correct?"},
            {"name": "tone", "description": "Is the tone right?"},
        ],
    },
]


@pytest.mark.playwright
class TestRubricEvalPersistence(BasePlaywrightTest):

    @pytest.fixture
    def rubric_server(self, make_server):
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
        page.wait_for_selector(".rubric-radio")
        page.wait_for_timeout(500)

    def test_scores_survive_navigation(self, page, rubric_server):
        self.register_and_login(page, rubric_server)
        page.goto(f"{rubric_server.base_url}/annotate")
        page.wait_for_selector(".rubric-radio")
        instance_id = self._instance_id(page)

        page.click("input.rubric-radio[name='rubric:::clarity'][value='4']")
        page.click("input.rubric-radio[name='rubric:::accuracy'][value='2']")
        # tone is left unscored on purpose.
        self.wait_for_debounce(page)

        stored = self.verify_server_annotations(page, rubric_server, instance_id)
        assert stored["label_values"]["rubric"] == {
            "clarity": "4", "accuracy": "2"}, stored

        self._away_and_back(page, instance_id)

        shown = page.evaluate("""() => {
            const out = {};
            document.querySelectorAll('.rubric-criterion-row').forEach(row => {
                const name = row.querySelector('.rubric-criterion-name').textContent.trim();
                out[name] = Array.from(row.querySelectorAll('.rubric-radio:checked'))
                    .map(r => r.value);
            });
            return out;
        }""")
        assert shown == {"clarity": ["4"], "accuracy": ["2"], "tone": []}, shown
