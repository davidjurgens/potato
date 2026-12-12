#!/usr/bin/env python3
"""
Selenium test for the coded-segments page (/codebook/segments).

Drives the real gestures: the tray link, picking a code, filtering by case,
and "Open item", which must land the annotator on that item in /annotate.
Segments are saved through /updateinstance from the signed-in browser
session, so the page reads real saved work.
"""

import os
import time
import unittest
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

ITEMS = [
    {"id": "a1", "text": "The bus never came and the clinic was far away.",
     "participant_id": "P1"},
    {"id": "a2", "text": "The bill was more than my rent.", "participant_id": "P2"},
    {"id": "a3", "text": "Nobody at the desk would explain the fee.", "participant_id": "P2"},
]
SCHEMES = [{
    "name": "codes", "description": "Codes", "annotation_type": "span",
    "codebook": True, "labels": ["access", "cost"],
}]


def _chrome():
    o = ChromeOptions()
    for a in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
              "--disable-gpu", "--window-size=1400,1000"):
        o.add_argument(a)
    return o


def _span(name, item, phrase):
    start = item["text"].index(phrase)
    return {"schema": "codes", "name": name, "title": name, "start": start,
            "end": start + len(phrase), "value": phrase}


class TestCodedSegmentsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.helpers.flask_test_setup import FlaskTestServer
        from tests.helpers.port_manager import find_free_port
        from tests.helpers.test_utils import create_test_config, create_test_data_file
        tests_dir = Path(__file__).parent.parent
        cls.test_dir = os.path.join(tests_dir, "output", f"cb_segments_{int(time.time())}")
        os.makedirs(cls.test_dir, exist_ok=True)
        data_file = create_test_data_file(cls.test_dir, ITEMS)
        cls.config_file = create_test_config(
            cls.test_dir, SCHEMES, data_files=[data_file],
            annotation_task_name="Coded segments UI", require_password=False,
            additional_config={"qda_mode": {"enabled": True}})
        cls.port = find_free_port()
        cls.server = FlaskTestServer(port=cls.port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "server did not start"
        cls.server._wait_for_server_ready(timeout=10)

    @classmethod
    def tearDownClass(cls):
        from tests.helpers.test_utils import cleanup_test_directory
        if hasattr(cls, "server"):
            cls.server.stop_server()
        if hasattr(cls, "test_dir"):
            cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=_chrome())
        self.wait = WebDriverWait(self.driver, 15)
        base = self.server.base_url
        self.driver.get(f"{base}/")
        self.wait.until(EC.presence_of_element_located((By.ID, "login-email")))
        self.driver.find_element(By.ID, "login-email").send_keys(f"coder_{int(time.time() * 1000)}")
        self.driver.find_element(By.CSS_SELECTOR, "#login-content form").submit()
        self.wait.until(EC.presence_of_element_located((By.ID, "instance_id")))
        self.wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, ".cb-fullpage-link"))
        self.tray_hrefs = [a.get_attribute("href") for a in
                           self.driver.find_elements(By.CSS_SELECTOR, ".cb-fullpage-link")]
        by_id = {i["id"]: i for i in ITEMS}
        saves = {
            "a1": [_span("access", by_id["a1"], "The bus never came"),
                   _span("access", by_id["a1"], "the clinic was far away")],
            "a2": [_span("cost", by_id["a2"], "The bill was more than my rent")],
            "a3": [_span("cost", by_id["a3"], "explain the fee")],
        }
        for iid, spans in saves.items():
            status = self.driver.execute_async_script("""
                const done = arguments[arguments.length - 1];
                fetch('/updateinstance', {method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({instance_id: arguments[0], annotations: {},
                                          span_annotations: arguments[1]})})
                  .then(r => done(r.status)).catch(() => done(0));
            """, iid, spans)
            self.assertEqual(status, 200)

    def tearDown(self):
        self.driver.quit()

    def _open_page(self):
        self.driver.get(f"{self.server.base_url}/codebook/segments")
        self.wait.until(lambda d: d.find_elements(By.CSS_SELECTOR, ".cbs-seg"))

    def _codes(self):
        return {b.get_attribute("data-code"): b
                for b in self.driver.find_elements(By.CSS_SELECTOR, ".cbs-code-btn")}

    def test_tray_links_to_the_page(self):
        # Read before setUp's saves finished the coder's queue; a finished
        # coder sees the completion page, which has no tray.
        self.assertTrue(any(h.endswith("/codebook/segments") for h in self.tray_hrefs),
                        self.tray_hrefs)

    def test_picking_a_code_lists_its_passages(self):
        self._open_page()
        self.assertEqual(self.driver.find_element(By.ID, "cbs-summary").text, "4 segments")
        self._codes()["codes::access"].click()
        self.wait.until(lambda d: d.find_element(By.ID, "cbs-summary").text == "2 segments")
        marks = sorted(m.text for m in self.driver.find_elements(By.CSS_SELECTOR, ".cbs-seg mark"))
        self.assertEqual(marks, ["The bus never came", "the clinic was far away"])
        self.assertEqual(self._codes()["codes::access"].get_attribute("aria-pressed"), "true")
        self.assertIn("code=codes%3A%3Aaccess", self.driver.current_url)

    def test_case_filter(self):
        self._open_page()
        Select(self.driver.find_element(By.ID, "cbs-case")).select_by_visible_text("P2")
        self.wait.until(lambda d: d.find_element(By.ID, "cbs-summary").text == "2 segments")
        items = {e.text for e in self.driver.find_elements(By.CSS_SELECTOR, ".cbs-seg-item")}
        self.assertEqual(items, {"Item a2", "Item a3"})

    def test_open_item_lands_on_that_item(self):
        self._open_page()
        self._codes()["codes::cost"].click()
        self.wait.until(lambda d: d.find_element(By.ID, "cbs-summary").text == "2 segments")
        seg = next(s for s in self.driver.find_elements(By.CSS_SELECTOR, ".cbs-seg")
                   if s.find_element(By.CSS_SELECTOR, ".cbs-seg-item").text == "Item a3")
        seg.find_element(By.CSS_SELECTOR, ".cbs-go").click()
        self.wait.until(lambda d: d.current_url.rstrip("/").endswith("/annotate"))
        self.wait.until(lambda d: d.find_element(By.ID, "instance_id").get_attribute("value") == "a3")
