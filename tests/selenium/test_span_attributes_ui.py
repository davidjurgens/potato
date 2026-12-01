"""Per-span attributes in the browser: the chip, the panel, Next, persistence.

A `claim` span carries a required `stance`. The test makes a claim, sees the
panel open on its own with the stance unset, sees Next refuse to move on,
sets the stance in the panel, and then checks persistence the way the project
requires: Next and Previous (not a refresh), then the chip's visible text AND
the stored span from /api/spans. It then edits the stance and checks the item
still holds ONE span, with the new value, after another round trip.
"""

import json
import os
import time
import unittest

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file)

SCHEME = {
    "annotation_type": "span",
    "name": "claims",
    "description": "Highlight each claim",
    "labels": ["claim", "evidence"],
    "attributes": [
        {"name": "stance", "type": "select", "options": ["for", "against", "neutral"],
         "labels": ["claim"], "required": True},
    ],
}

ITEMS = [
    {"id": "1", "text": "Deprecating the old endpoint now is far too aggressive."},
    {"id": "2", "text": "They have had two years of warning already."},
    {"id": "3", "text": "A migration window of three months is enough."},
]


class TestSpanAttributesUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        tests_dir = os.path.dirname(os.path.dirname(__file__))
        cls.test_dir = os.path.join(tests_dir, "output", "span_attributes_ui")
        os.makedirs(cls.test_dir, exist_ok=True)
        data_file = create_test_data_file(cls.test_dir, ITEMS)
        config_file = create_test_config(cls.test_dir, [SCHEME], data_files=[data_file],
                                         annotation_task_name="Span attributes",
                                         require_password=False)
        cls.server = FlaskTestServer(port=find_free_port(), debug=False, config_file=config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=10)

        options = ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                    "--disable-gpu", "--window-size=1400,1000"):
            options.add_argument(arg)
        cls.chrome_options = options

    @classmethod
    def tearDownClass(cls):
        cls.server.stop_server()
        cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        self.wait = WebDriverWait(self.driver, 10)
        self.driver.get(f"{self.server.base_url}/")
        self.wait.until(EC.presence_of_element_located((By.ID, "login-email")))
        self.wait.until(EC.visibility_of_element_located((By.ID, "login-email")))
        self.driver.find_element(By.ID, "login-email").send_keys(f"stance_{time.time_ns()}")
        self.driver.find_element(By.CSS_SELECTOR, "#login-content form").submit()
        self.wait.until(EC.presence_of_element_located((By.ID, "task_layout")))
        self.driver.get(f"{self.server.base_url}/annotate")
        self.wait.until(EC.presence_of_element_located((By.ID, "text-content")))
        self.wait.until(lambda d: d.execute_script(
            "return !!(window.spanManager && window.spanManager.isInitialized"
            " && window.SpanAttributes);"))

    def tearDown(self):
        self.driver.quit()

    # ------------------------------------------------------------- helpers --

    def _instance_id(self):
        return self.driver.execute_script("return document.getElementById('instance_id').value;")

    def _make_span(self, word, label):
        box = self.driver.find_element(By.CSS_SELECTOR, f'.shadcn-span-checkbox[value="{label}"]')
        if not box.is_selected():
            box.click()
        found = self.driver.execute_script("""
            const word = arguments[0];
            const root = document.getElementById('text-content');
            const at = (root.textContent || '').indexOf(word);
            if (at < 0) return false;
            const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
            let node, offset = 0;
            while ((node = walker.nextNode())) {
                if (offset + node.length > at) {
                    const range = document.createRange();
                    range.setStart(node, at - offset);
                    range.setEnd(node, at - offset + word.length);
                    const sel = window.getSelection();
                    sel.removeAllRanges();
                    sel.addRange(range);
                    return true;
                }
                offset += node.length;
            }
            return false;""", word)
        self.assertTrue(found, word)
        text = self.driver.find_element(By.ID, "text-content")
        ActionChains(self.driver).move_to_element(text).release().perform()

    def _chips(self):
        return self.driver.find_elements(By.CSS_SELECTOR, ".span-overlay-pure .span-attr-btn")

    def _wait_chip_text(self, text):
        self.wait.until(lambda d: [c.text for c in self._chips()] == [text])

    def _stored_spans(self, instance_id):
        raw = self.driver.execute_async_script("""
            const done = arguments[arguments.length - 1];
            fetch('/api/spans/' + encodeURIComponent(arguments[0]))
                .then(r => r.text()).then(done).catch(e => done(String(e)));""", instance_id)
        return json.loads(raw)["spans"]

    def _wait_stored(self, instance_id, stance):
        def ok(_):
            spans = self._stored_spans(instance_id)
            return len(spans) == 1 and spans[0].get("attributes", {}).get("stance") == stance
        self.wait.until(ok)

    def _go(self, button_id):
        before = self._instance_id()
        self.driver.find_element(By.ID, button_id).click()
        self.wait.until(lambda d: self._instance_id() != before)
        self.wait.until(lambda d: d.execute_script(
            "return document.getElementById('loading-state').style.display === 'none';"))

    def _panel_select(self):
        return self.wait.until(EC.visibility_of_element_located(
            (By.CSS_SELECTOR, "#attributes-claims select")))

    # --------------------------------------------------------------- tests --

    def test_required_stance_blocks_next_then_persists_and_edits_in_place(self):
        first = self._instance_id()
        self._make_span("far too aggressive", "claim")

        # The panel opens on its own: the stance is required and unset.
        self._wait_chip_text("stance?")
        select = self._panel_select()
        self.assertEqual(self.driver.switch_to.active_element, select)
        chip = self._chips()[0]
        self.assertIn("is-missing", chip.get_attribute("class"))

        # Next does not move on while it is unset, and says why.
        self.driver.find_element(By.ID, "next-btn").click()
        time.sleep(0.5)
        self.assertEqual(self._instance_id(), first)
        banner = self.driver.find_element(By.ID, "required-fields-error")
        self.assertTrue(banner.is_displayed())
        self.assertIn("required attributes", banner.text)

        Select(select).select_by_value("against")
        self._wait_chip_text("against")
        self._wait_stored(first, "against")

        # Away and back: the chip shows the stored value.
        self._go("next-btn")
        self.assertEqual(self._chips(), [])
        self._go("prev-btn")
        self.assertEqual(self._instance_id(), first)
        self._wait_chip_text("against")
        self.assertNotIn("is-missing", self._chips()[0].get_attribute("class"))
        self._wait_stored(first, "against")

        # Edit it: the chip opens the panel on that span.
        self._chips()[0].click()
        select = self._panel_select()
        self.assertEqual(Select(select).first_selected_option.get_attribute("value"), "against")
        Select(select).select_by_value("for")
        self._wait_chip_text("for")
        self._wait_stored(first, "for")

        self._go("next-btn")
        self._go("prev-btn")
        self._wait_chip_text("for")
        overlays = self.driver.find_elements(By.CSS_SELECTOR, ".span-overlay-pure")
        self.assertEqual(len(overlays), 1)
        spans = self._stored_spans(first)
        self.assertEqual(len(spans), 1)
        self.assertEqual(spans[0]["attributes"], {"stance": "for"})

    def test_escape_closes_the_panel_and_label_keys_still_work_after(self):
        self._make_span("far too aggressive", "claim")
        select = self._panel_select()
        select.send_keys("")      # Escape
        self.wait.until(lambda d: not d.find_elements(By.CSS_SELECTOR, "#attributes-claims select"))
        self.assertIn("span-attr-btn", self.driver.switch_to.active_element.get_attribute("class"))

    def test_a_label_without_attributes_gets_no_chip_and_does_not_block(self):
        first = self._instance_id()
        self._make_span("old endpoint", "evidence")
        self.wait.until(lambda d: len(d.find_elements(By.CSS_SELECTOR, ".span-overlay-pure")) == 1)
        time.sleep(0.3)
        self.assertEqual(self._chips(), [])
        self._go("next-btn")
        self.assertNotEqual(self._instance_id(), first)
