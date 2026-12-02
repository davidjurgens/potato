"""
cursor_reveal finish_button: comprehension questions appear after the reading.

MoTR studies show the questions only once the passage has been read. The
reading is stored when the reader presses the finish button, and a question
gated by display_logic `not_empty` on the reading appears then. The text is
hidden after finishing, and the finished state comes back after navigation.
"""

import json
import time
import unittest

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory,
)

TEXT = "The committee postponed the vote until the auditors had finished"


class TestCursorRevealFinishUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("cursor_reveal_finish_ui")
        schemes = [
            {"annotation_type": "cursor_reveal", "name": "reading", "description": "Read",
             "radius": 10, "blur": 5, "finish_button": True},
            {"annotation_type": "radio", "name": "question", "description": "Was the vote held?",
             "labels": ["yes", "no"],
             "display_logic": {"show_when": [{"schema": "reading", "operator": "not_empty"}]}},
        ]
        port = find_free_port(preferred_port=9419)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "r1", "text": TEXT, "question": "Did the committee vote at once?"},
            {"id": "r2", "text": "Another short text.", "question": "Second question?"}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            annotation_task_name="test_cursor_reveal_finish_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []},
            additional_config={"instance_display": {"fields": [
                {"key": "question", "type": "text", "label": "Question",
                 "display_logic": {"show_when": [{"schema": "reading", "operator": "not_empty"}]}}]}})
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
        cls.driver.find_element(By.NAME, "email").send_keys("reader")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".cursor-reveal-word")))

    @classmethod
    def _cleanup(cls):
        if getattr(cls, "driver", None) is not None:
            cls.driver.quit()
        if getattr(cls, "server", None) is not None:
            cls.server.stop_server()
        if getattr(cls, "test_dir", None):
            cleanup_test_directory(cls.test_dir)

    def _wait(self, condition, message, timeout=15):
        WebDriverWait(self.driver, timeout).until(lambda d: condition(), message=message)

    def _instance(self):
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id'); return e ? e.value : null;")

    def _stored(self):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": "r1"})
        return r.json().get("label_values") or {}

    def _shown(self):
        """(answer buttons shown, the item's question text shown)."""
        answers = self.driver.find_element(By.CSS_SELECTOR, "input[value='yes']").is_displayed()
        text = self.driver.execute_script(
            "const f = document.querySelector('.display-field-gated');"
            "return !!(f && f.offsetParent !== null && f.getBoundingClientRect().height > 0"
            " && f.textContent.includes('?'));")
        return answers, text

    def _question_visible(self):
        """Both shown. Waits use this; the two may appear a frame apart."""
        return self._shown() == (True, True)

    def _question_hidden(self):
        return self._shown() == (False, False)

    def _center(self, element):
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", element)
        return element

    def test_questions_after_the_reading(self):
        self._wait(lambda: self._instance() == "r1", "not on r1")
        self.assertTrue(self._question_hidden(), f"the question shows before the reading: {self._shown()}")
        words = self.driver.find_elements(By.CSS_SELECTOR, ".cursor-reveal-word")
        self._center(words[0])
        chain = ActionChains(self.driver)
        for word in words[:5]:
            chain.move_to_element(word).pause(0.1)
        chain.perform()

        # Leaving the text does not store the reading yet.
        finish = self.driver.find_element(By.CSS_SELECTOR, ".cursor-reveal-finish")
        ActionChains(self.driver).move_to_element(finish).perform()
        time.sleep(1.5)
        self.assertNotIn("reading", self._stored())
        self.assertTrue(self._question_hidden(), f"the question shows before finishing: {self._shown()}")

        finish.click()
        self._wait(self._question_visible, "the question did not appear after finishing")
        self.assertFalse(self.driver.find_element(By.CSS_SELECTOR, ".cursor-reveal-text").is_displayed(),
                         "the text is still shown after finishing")
        self.assertEqual(finish.text, "Finished")
        self._wait(lambda: "reading" in self._stored(), "the reading was not saved")
        reading = json.loads(self._stored()["reading"]["reading"])
        self.assertTrue(reading["finished"])
        self.assertEqual(sorted({s[3] for s in reading["samples"] if s[3] >= 0}), [0, 1, 2, 3, 4])

        self._center(self.driver.find_element(By.CSS_SELECTOR, "input[value='no']")).click()
        self._wait(lambda: (self._stored().get("question") or {}).get("no"), "the answer was not saved")

        self._center(self.driver.find_element(By.ID, "next-btn")).click()
        self._wait(lambda: self._instance() == "r2", "Next did not move")
        self.assertTrue(self._question_hidden(), f"the question shows on the next item: {self._shown()}")
        self.assertEqual(self.driver.find_element(By.CSS_SELECTOR, ".cursor-reveal-finish").text,
                         "I've finished reading")
        self.assertTrue(self.driver.find_element(By.CSS_SELECTOR, ".cursor-reveal-text").is_displayed())

        self._center(self.driver.find_element(By.ID, "prev-btn")).click()
        self._wait(lambda: self._instance() == "r1", "Prev did not move")
        self._wait(self._question_visible, "the question is hidden on return")
        self.assertTrue(self.driver.find_element(By.CSS_SELECTOR, "input[value='no']").is_selected())
        self.assertEqual(self.driver.find_element(By.CSS_SELECTOR, ".cursor-reveal-finish").text, "Finished")
        self.assertFalse(self.driver.find_element(By.CSS_SELECTOR, ".cursor-reveal-text").is_displayed())


if __name__ == "__main__":
    unittest.main()
