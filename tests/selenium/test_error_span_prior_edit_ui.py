"""
error_span in a browser: earlier errors load, and any error can be edited.

MQM re-annotation has a rater review an earlier annotation and correct it:
change an error's type, severity or extent. The widget could only add and
delete. A second scheme has no error_types, so its popup asks for a severity
alone (Contrastive ESA).
"""

import json
import time
import unittest

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory,
)

TEXT = "The cat sleep on the mat today."


class TestErrorSpanPriorEdit(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("error_span_prior_edit")
        schemes = [
            {"annotation_type": "error_span", "name": "mqm", "description": "MQM errors",
             "error_types": [{"name": "Accuracy"}, {"name": "Fluency"}]},
            {"annotation_type": "error_span", "name": "esa", "description": "Severity only"},
        ]
        port = find_free_port(preferred_port=9383)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "e1", "text": TEXT,
             "earlier": {"mqm": [{"text": "sleep", "type": "Fluency", "severity": "Minor"}]}},
            {"id": "e2", "text": "A second sentence."}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            # A name of its own: the generated page template is a file named
            # after the task, and parallel workers with the default name
            # overwrote each other's.
            annotation_task_name="test_error_span_prior_edit_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []},
            additional_config={"pre_annotation": {"enabled": True, "field": "earlier",
                                                  "allow_modification": True}})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)

        options = ChromeOptions()
        for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", "--window-size=1400,1400"):
            options.add_argument(flag)
        cls.driver = webdriver.Chrome(options=options)
        cls.driver.get(f"{cls.server.base_url}/")
        WebDriverWait(cls.driver, 30).until(EC.presence_of_element_located((By.NAME, "email")))
        cls.driver.find_element(By.NAME, "email").send_keys("mqm_reviewer")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.ID, "mqm-text")))

    @classmethod
    def _cleanup(cls):
        """Registered with addClassCleanup, which runs even when setUpClass
        fails: a failed setup otherwise leaked its browser and server."""
        if getattr(cls, "driver", None) is not None:
            cls.driver.quit()
        if getattr(cls, "server", None) is not None:
            cls.server.stop_server()
        if getattr(cls, "test_dir", None):
            cleanup_test_directory(cls.test_dir)

    # -- helpers ---------------------------------------------------------

    def _wait(self, condition, message, timeout=10):
        WebDriverWait(self.driver, timeout).until(lambda d: condition(), message=message)

    def _instance_id(self):
        return self.driver.execute_script(
            "var e = document.getElementById('instance_id'); return e && e.value;")

    def _open_first(self):
        self.driver.get(f"{self.server.base_url}/annotate")
        self._wait(lambda: self._instance_id() in ("e1", "e2"), "page did not load")
        if self._instance_id() != "e1":
            self.driver.find_element(By.ID, "prev-btn").click()
            self._wait(lambda: self._instance_id() == "e1", "did not reach e1")
        self._wait(lambda: self.driver.find_element(By.ID, "mqm-text").text.strip() == TEXT,
                   "error_span text did not load")

    def _select(self, scheme, phrase):
        """Select *phrase* in the scheme's text and release the mouse."""
        self.driver.execute_script("""
            var box = document.getElementById(arguments[0] + '-text');
            var walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
            var full = box.textContent, at = full.indexOf(arguments[1]);
            var startNode, startOff, endNode, endOff, seen = 0, n;
            while ((n = walker.nextNode())) {
                var len = n.textContent.length;
                if (startNode === undefined && at < seen + len) { startNode = n; startOff = at - seen; }
                if (at + arguments[1].length <= seen + len) { endNode = n; endOff = at + arguments[1].length - seen; break; }
                seen += len;
            }
            var range = document.createRange();
            range.setStart(startNode, startOff); range.setEnd(endNode, endOff);
            var sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
            box.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
        """, scheme, phrase)

    def _stored(self, scheme):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": "e1"})
        value = (r.json().get("label_values") or {}).get(scheme, {}).get(scheme)
        return json.loads(value)["errors"] if value else None

    # -- tests -----------------------------------------------------------

    def test_1_an_earlier_error_loads_marked_as_earlier(self):
        self._open_first()
        mark = self.driver.find_element(By.CSS_SELECTOR, "#mqm-text .error-span-marked")
        self.assertEqual(mark.text, "sleep")
        self.assertIn("error-span-prior", mark.get_attribute("class"))
        self.assertIn("earlier", self.driver.find_element(By.ID, "mqm-error-items").text)
        time.sleep(2)
        self.assertIsNone(self._stored("mqm"), "an untouched prelabel was saved on arrival")

    def test_2_an_earlier_error_can_change_severity_and_extent(self):
        self._open_first()
        self.driver.find_element(By.CSS_SELECTOR, "#mqm-text .error-span-marked").click()
        self._wait(lambda: self.driver.find_element(By.ID, "mqm-popup").is_displayed(),
                   "clicking the mark did not open the popup")
        self.assertEqual(self.driver.find_element(By.ID, "mqm-popup-header").text, "Edit error")
        self.assertEqual(self.driver.find_element(By.ID, "mqm-popup-type").get_attribute("value"),
                         "Fluency")
        minor = self.driver.find_element(By.CSS_SELECTOR, "input[name='error-span-severity-mqm'][value='Minor']")
        self.assertTrue(minor.is_selected())

        self.driver.find_element(
            By.CSS_SELECTOR, "input[name='error-span-severity-mqm'][value='Major']").click()
        self._select("mqm", "cat sleep")
        self.assertEqual(self.driver.find_element(By.ID, "mqm-popup-selection").text, "“cat sleep”")
        self.assertTrue(self.driver.find_element(
            By.CSS_SELECTOR, "input[name='error-span-severity-mqm'][value='Major']").is_selected(),
            "changing the extent reset the severity")
        self.driver.find_element(By.CSS_SELECTOR, "#mqm-popup .error-span-popup-save").click()

        self._wait(lambda: self._stored("mqm") is not None, "the edit was not saved")
        self.assertEqual(self._stored("mqm"), [{
            "start": 4, "end": 13, "text": "cat sleep", "type": "Fluency", "subtype": "",
            "severity": "Major", "prior": True, "revised": True}])

        # Navigate away and back: the edit is what comes back.
        self.driver.find_element(By.ID, "next-btn").click()
        self._wait(lambda: self._instance_id() == "e2", "Next did not move")
        self.driver.find_element(By.ID, "prev-btn").click()
        self._wait(lambda: self._instance_id() == "e1", "Prev did not move")
        self._wait(lambda: self.driver.find_elements(By.CSS_SELECTOR, "#mqm-text .error-span-marked"),
                   "no mark after returning")
        mark = self.driver.find_element(By.CSS_SELECTOR, "#mqm-text .error-span-marked")
        self.assertEqual(mark.text, "cat sleep")
        self.assertIn("error-span-sev-major", mark.get_attribute("class"))
        self.assertIn("earlier, changed", self.driver.find_element(By.ID, "mqm-error-items").text)

    def test_3_the_list_edit_button_opens_the_same_error(self):
        self._open_first()
        self._wait(lambda: self.driver.find_elements(By.CSS_SELECTOR, "#mqm-error-items .error-span-edit-btn"),
                   "no edit button")
        self.driver.find_element(By.CSS_SELECTOR, "#mqm-error-items .error-span-edit-btn").click()
        self._wait(lambda: self.driver.find_element(By.ID, "mqm-popup").is_displayed(), "popup closed")
        self.driver.find_element(By.ID, "mqm-popup-type").send_keys("Accuracy")
        self.driver.find_element(By.CSS_SELECTOR, "#mqm-popup .error-span-popup-save").click()
        self._wait(lambda: (self._stored("mqm") or [{}])[0].get("type") == "Accuracy",
                   "the type change was not saved")
        self.assertEqual(len(self._stored("mqm")), 1, "editing added an error instead of replacing it")

    def test_4_a_scheme_without_types_asks_for_severity_only(self):
        self._open_first()
        self.assertEqual(self.driver.find_elements(By.ID, "esa-popup-type"), [])
        self._select("esa", "today")
        self._wait(lambda: self.driver.find_element(By.ID, "esa-popup").is_displayed(), "no popup")
        self.driver.find_element(By.CSS_SELECTOR, "#esa-popup .error-span-popup-save").click()
        self.assertEqual(self.driver.find_element(By.ID, "esa-popup-message").text, "Choose a severity.")
        self.driver.find_element(
            By.CSS_SELECTOR, "input[name='error-span-severity-esa'][value='Critical']").click()
        self.driver.find_element(By.CSS_SELECTOR, "#esa-popup .error-span-popup-save").click()
        self._wait(lambda: self._stored("esa") is not None, "the error was not saved")
        self.assertEqual(self._stored("esa"), [{
            "start": 25, "end": 30, "text": "today", "type": "", "subtype": "",
            "severity": "Critical"}])


if __name__ == "__main__":
    unittest.main()
