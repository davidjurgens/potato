"""Selenium UI tests for the retrieval_relevance schema.

An annotator grades each document a RAG agent retrieved. The checks: the
items render from the item's ``retrieval`` field, a grade is stored as the
JSON answer the metrics read, a chunk that shares a document's id shares its
grade, and the grades survive navigating away and back.
"""

import json
import time
import unittest

import requests
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.chrome.options import Options as ChromeOptions


def _set(items, query):
    return {"kind": "document", "stage": "retrieved", "ranked": True,
            "status": "available", "query": query, "run_id": "r", "items": items}


class TestRetrievalRelevanceUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.helpers.flask_test_setup import FlaskTestServer
        from tests.helpers.test_utils import (
            create_test_directory, create_test_config, create_test_data_file)
        from tests.helpers.port_manager import find_free_port

        cls.test_dir = create_test_directory("retrieval_relevance_ui")
        data = [
            {"id": "q1", "question": "How long is the X200 warranty?",
             "conversation": [
                 {"speaker": "User", "text": "How long is the X200 warranty?"},
                 {"speaker": "Retrieval", "text": "Retrieved 3 document(s)", "retrieval_index": 0},
                 {"speaker": "Assistant", "text": "Two years."}],
             "retrieval": [_set([
                 {"id": "doc-warranty", "content": "The X200 carries a two-year warranty.", "score": 0.91},
                 {"id": "doc-faq", "content": "Shipping takes 3-5 days.", "score": 0.44},
                 {"id": "doc-warranty", "content": "Warranty claims need a receipt.", "score": 0.40},
             ], "X200 warranty")]},
            {"id": "q2", "question": "Return policy?",
             "conversation": [{"speaker": "User", "text": "Return policy?"}],
             # Ids that are Object.prototype names: trace data can carry
             # any string, and a plain {} map breaks on these.
             "retrieval": [_set([{"id": "doc-returns", "content": "30 days."},
                                 {"id": "hasOwnProperty", "content": "A"},
                                 {"id": "__proto__", "content": "B"},
                                 {"id": "constructor", "content": "C"}], "returns")]},
        ]
        data_file = create_test_data_file(cls.test_dir, data)
        schemes = [{"annotation_type": "retrieval_relevance", "name": "doc_rel",
                    "description": "Does each document help answer the question?"}]
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file],
            annotation_task_name="retrieval_relevance_ui",
            item_properties={"id_key": "id", "text_key": "question"},
            additional_config={"instance_display": {
                "fields": [{"key": "conversation", "type": "agent_trace"}]}})
        port = find_free_port(preferred_port=9047)
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "server failed to start"
        cls.server._wait_for_server_ready(timeout=10)
        cls.chrome_options = ChromeOptions()
        for a in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                  "--disable-gpu", "--window-size=1920,1080"):
            cls.chrome_options.add_argument(a)
        cls.chrome_options.set_capability("goog:loggingPrefs", {"browser": "ALL"})

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.stop_server()
        if hasattr(cls, "test_dir"):
            from tests.helpers.test_utils import cleanup_test_directory
            cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        self.addCleanup(self.driver.quit)
        d = self.driver
        self.user = f"rr_{int(time.time() * 1000)}"
        d.get(f"{self.server.base_url}/")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.ID, "login-email")))
        d.find_element(By.ID, "login-email").send_keys(self.user)
        d.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(d, 15).until(EC.visibility_of_element_located((By.ID, "main-content")))
        d.get(f"{self.server.base_url}/annotate")
        WebDriverWait(d, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "#doc_rel .rr-item")))

    def _button(self, row, grade):
        rows = self.driver.find_elements(By.CSS_SELECTOR, "#doc_rel .rr-item")
        return rows[row].find_element(By.CSS_SELECTOR, f'.rr-grade[data-grade="{grade}"]')

    def _wait_for_text(self, text):
        """Wait for the next page's scheme to list ``text``. Read by script:
        an element found on the old page goes stale while the next loads."""
        WebDriverWait(self.driver, 10).until(lambda drv: text in drv.execute_script(
            "var e = document.querySelector('#doc_rel .rr-sets'); return e ? e.textContent : '';"))

    def _click(self, element):
        """A real click, after scrolling the element into view. The page
        scrolls smoothly, so the scroll is made instant: a click during the
        animation lands where the element was."""
        self.driver.execute_script(
            "arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", element)
        element.click()

    def _stored(self, instance_id="q1"):
        """The answer the server holds, read the way an export reads it."""
        cookies = {c["name"]: c["value"] for c in self.driver.get_cookies()}
        r = requests.get(f"{self.server.base_url}/get_annotations",
                         params={"instance_id": instance_id}, cookies=cookies, timeout=10)
        assert r.ok, r.text
        return r.json()

    def test_items_render_in_rank_order_with_the_query(self):
        d = self.driver
        ids = [e.text for e in d.find_elements(By.CSS_SELECTOR, "#doc_rel .rr-id")]
        assert ids == ["doc-warranty", "doc-faq", "doc-warranty"]
        assert "X200 warranty" in d.find_element(By.CSS_SELECTOR, "#doc_rel .rr-query").text
        assert d.find_element(By.CSS_SELECTOR, "#doc_rel .rr-progress").text == "0 of 2 judged"
        # The trace display lists the same items under the Retrieval turn.
        listed = d.find_elements(By.CSS_SELECTOR, ".agent-trace-retrieval .retrieval-id")
        assert [e.get_attribute("textContent") for e in listed] == ids

    def test_a_grade_is_shared_by_chunks_of_one_document(self):
        self._click(self._button(0, 1))
        first, third = self._button(0, 1), self._button(2, 1)
        assert first.get_attribute("aria-pressed") == "true"
        assert third.get_attribute("aria-pressed") == "true", "chunk of the same document not painted"
        assert self.driver.find_element(By.CSS_SELECTOR, "#doc_rel .rr-progress").text == "1 of 2 judged"
        # Clicking the pressed grade again clears the judgement.
        self._click(self._button(2, 1))
        assert self._button(0, 1).get_attribute("aria-pressed") == "false"

    def test_grades_persist_after_navigate_away_and_back(self):
        d = self.driver
        self._click(self._button(0, 1))
        self._click(self._button(1, 0))
        time.sleep(2.0)
        stored = self._stored()
        answer = json.loads(stored["label_values"]["doc_rel"]["doc_rel"])
        assert answer["kind"] == "retrieval_relevance"
        assert answer["relevance"] == {"doc-warranty": 1, "doc-faq": 0}

        self._click(d.find_element(By.ID, "next-btn"))
        self._wait_for_text("doc-returns")
        self._click(d.find_element(By.ID, "prev-btn"))
        self._wait_for_text("doc-warranty")
        assert self._button(0, 1).get_attribute("aria-pressed") == "true"
        assert "selected" in self._button(0, 1).get_attribute("class")
        assert self._button(1, 0).get_attribute("aria-pressed") == "true"
        assert self._button(1, 1).get_attribute("aria-pressed") == "false"

    def test_ids_named_like_object_builtins_are_ordinary_documents(self):
        d = self.driver
        self._click(d.find_element(By.ID, "next-btn"))
        self._wait_for_text("doc-returns")

        def row(item_id):
            return d.find_element(By.CSS_SELECTOR, f'#doc_rel .rr-item[data-item-id="{item_id}"]')

        def grade(item_id, g):
            return row(item_id).find_element(By.CSS_SELECTOR, f'.rr-grade[data-grade="{g}"]')

        progress = d.find_element(By.CSS_SELECTOR, "#doc_rel .rr-progress").text
        assert progress == "0 of 4 judged", progress   # "constructor" is not already judged
        for item_id, g in (("hasOwnProperty", 1), ("__proto__", 1), ("constructor", 0)):
            self._click(grade(item_id, g))
            assert grade(item_id, g).get_attribute("aria-pressed") == "true", item_id
        assert d.find_element(By.CSS_SELECTOR, "#doc_rel .rr-progress").text == "3 of 4 judged"
        time.sleep(2.0)
        answer = json.loads(self._stored("q2")["label_values"]["doc_rel"]["doc_rel"])
        assert answer["relevance"] == {"hasOwnProperty": 1, "__proto__": 1, "constructor": 0}

        self._click(d.find_element(By.ID, "prev-btn"))
        self._wait_for_text("doc-warranty")
        self._click(d.find_element(By.ID, "next-btn"))
        self._wait_for_text("doc-returns")
        for item_id, g in (("hasOwnProperty", 1), ("__proto__", 1), ("constructor", 0)):
            assert grade(item_id, g).get_attribute("aria-pressed") == "true", f"{item_id} not restored"
        assert grade("doc-returns", 1).get_attribute("aria-pressed") == "false"
        errors = [e for e in d.get_log("browser")
                  if e["level"] == "SEVERE" and "favicon" not in e["message"]]
        assert not errors, errors


if __name__ == "__main__":
    unittest.main()
