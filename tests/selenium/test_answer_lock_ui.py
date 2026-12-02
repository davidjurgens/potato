"""
lock_after_answer in a browser.

The scheme's "Lock in answer" button is enabled only once there is an
answer. The question that depends on it (display_logic) stays hidden until
the answer is locked, the locked scheme is read-only, and it stays locked
after navigating away and back.
"""

import json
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


class TestAnswerLockUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("answer_lock_ui")
        schemes = [
            {"annotation_type": "radio", "name": "overall", "description": "Which clip is better?",
             "labels": ["A", "B", "Tie"], "lock_after_answer": True},
            {"annotation_type": "multiselect", "name": "reasons", "description": "Why?",
             "labels": ["clarity", "naturalness"],
             "display_logic": {"show_when": [{"schema": "overall", "operator": "not_empty"}]}},
        ]
        port = find_free_port(preferred_port=9386)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "p1", "text": "First pair."}, {"id": "p2", "text": "Second pair."}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            # A name of its own: the generated page template is a file named
            # after the task, and parallel workers with the default name
            # overwrote each other's.
            annotation_task_name="test_answer_lock_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)

        options = ChromeOptions()
        for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", "--window-size=1400,1200"):
            options.add_argument(flag)
        cls.driver = webdriver.Chrome(options=options)
        cls.driver.get(f"{cls.server.base_url}/")
        WebDriverWait(cls.driver, 30).until(EC.presence_of_element_located((By.NAME, "email")))
        cls.driver.find_element(By.NAME, "email").send_keys("lock_ui_user")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".answer-lock-btn")))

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

    def _wait(self, condition, message, timeout=10):
        WebDriverWait(self.driver, timeout).until(lambda d: condition(), message=message)

    def _instance_id(self):
        return self.driver.execute_script(
            "var e = document.getElementById('instance_id'); return e && e.value;")

    def _reasons_visible(self):
        return self.driver.find_element(By.CSS_SELECTOR, "form#reasons").is_displayed()

    def _radio(self, label):
        return self.driver.find_element(By.CSS_SELECTOR, f"input[name='overall'][value='{label}']")

    def _stored(self, instance_id):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": instance_id})
        return r.json().get("label_values") or {}

    def test_lock_reveals_the_next_question_and_freezes_the_answer(self):
        self._wait(lambda: self._instance_id() == "p1", "not on p1")
        button = self.driver.find_element(By.CSS_SELECTOR, ".answer-lock-btn")
        self.assertFalse(button.is_enabled(), "the lock button is enabled with no answer")
        self.assertFalse(self._reasons_visible())

        self.driver.find_element(By.CSS_SELECTOR, "label[for='overall_A_radio'], input[name='overall'][value='A']").click()
        self._wait(lambda: button.is_enabled(), "an answer did not enable the lock button")
        self.assertFalse(self._reasons_visible(),
                         "the dependent question appeared before the answer was locked")

        button.click()
        self._wait(self._reasons_visible, "locking did not reveal the dependent question")
        self.assertTrue(self._radio("A").is_selected())
        self.assertFalse(self._radio("B").is_enabled(), "a locked scheme's options are still enabled")
        self.assertEqual(self.driver.find_element(By.CSS_SELECTOR, ".answer-lock-status").text,
                         "Answer locked in.")
        self.assertIn("overall", self._stored("p1"))

        # A keyboard shortcut does not change it either.
        self.driver.execute_script("""
            var b = document.querySelector("input[name='overall'][value='B']");
            if (b && b.getAttribute('data-key')) {
                var k = b.getAttribute('data-key');
                document.body.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true}));
                document.body.dispatchEvent(new KeyboardEvent('keyup', {key: k, bubbles: true}));
            }""")
        self.assertTrue(self._radio("A").is_selected())

        # The dependent question still saves.
        self.driver.find_element(By.CSS_SELECTOR, "input[name='reasons:::clarity']").click()
        self._wait(lambda: "reasons" in self._stored("p1"), "the dependent answer did not save")
        self.assertEqual(self._stored("p1")["overall"], {"A": "A"})

        # Away and back: still locked.
        self.driver.find_element(By.ID, "next-btn").click()
        self._wait(lambda: self._instance_id() == "p2", "Next did not move")
        self._wait(lambda: not self._radio("B").get_attribute("disabled"),
                   "the next item came up locked")
        self.assertFalse(self._reasons_visible())
        self.driver.find_element(By.ID, "prev-btn").click()
        self._wait(lambda: self._instance_id() == "p1", "Prev did not move")
        self._wait(lambda: self._radio("B").get_attribute("disabled"), "the lock did not come back")
        self.assertTrue(self._radio("A").is_selected())
        # display_logic fades a revealed question in; Selenium reads opacity 0 as hidden.
        self._wait(self._reasons_visible, "the dependent question did not come back")
        self.assertTrue(self.driver.find_element(By.CSS_SELECTOR, ".answer-lock-btn").get_attribute("hidden"))


if __name__ == "__main__":
    unittest.main()
