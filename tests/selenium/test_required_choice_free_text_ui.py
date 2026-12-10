"""
Selenium tests: a required multiselect, and has_free_response text, in the
client-side required check.

Before the fix, an empty required multiselect passed the check in the
browser. The server then refused the page with HTTP 400, and the annotator
saw only "Navigation failed". And free text alone did not answer a required
radio in the browser, although the server accepts it.
"""
import time
import unittest

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options as ChromeOptions

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.test_utils import (
    create_test_directory,
    create_test_data_file,
    create_test_config,
    cleanup_test_directory,
)
from tests.helpers.port_manager import find_free_port


class TestRequiredChoiceFreeTextUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        chrome_options = ChromeOptions()
        chrome_options.add_argument("--headless=new")
        chrome_options.add_argument("--no-sandbox")
        chrome_options.add_argument("--disable-dev-shm-usage")
        chrome_options.add_argument("--disable-gpu")
        chrome_options.add_argument("--window-size=1920,1080")
        cls.chrome_options = chrome_options

        cls.test_dir = create_test_directory("req_choice_free_text_ui")
        create_test_data_file(cls.test_dir, [
            {"id": "1", "text": "First item"},
            {"id": "2", "text": "Second item"},
        ])
        cls.config_path = create_test_config(
            cls.test_dir,
            [
                {
                    "annotation_type": "radio",
                    "name": "stance",
                    "labels": ["agree", "disagree"],
                    "description": "Stance",
                    "required": True,
                    "has_free_response": {"instruction": "Other"},
                },
                {
                    "annotation_type": "multiselect",
                    "name": "sources",
                    "labels": ["news", "friends", "work"],
                    "description": "Sources",
                    "required": True,
                    "has_free_response": {"instruction": "Other"},
                },
            ],
        )
        cls.server = FlaskTestServer(port=find_free_port(), debug=False,
                                     config_file=cls.config_path)
        assert cls.server.start_server(), "Failed to start server"
        cls.server._wait_for_server_ready(timeout=10)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.stop_server()
        cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        d = self.driver
        d.get(f"{self.server.base_url}/")
        time.sleep(0.5)
        d.find_element(By.NAME, "email").send_keys(f"choice_free_{time.time_ns()}")
        for pw in d.find_elements(By.NAME, "pass"):
            pw.send_keys("password123")
        d.find_element(By.CSS_SELECTOR,
                       "button[type='submit'], input[type='submit']").click()
        time.sleep(1)
        d.get(f"{self.server.base_url}/annotate")
        time.sleep(1)

    def tearDown(self):
        self.driver.quit()

    def _instance_id(self):
        return self.driver.execute_script(
            "var e = document.getElementById('instance_id'); return e && e.value;")

    def _form(self, schema):
        return self.driver.find_element(
            By.CSS_SELECTOR, f".annotation-form[data-schema-name='{schema}']")

    def _free_input(self, schema):
        return self._form(schema).find_element(
            By.CSS_SELECTOR,
            ".shadcn-radio-free-input, .shadcn-multiselect-free-input")

    def _next(self):
        self.driver.find_element(By.ID, "next-btn").click()
        time.sleep(2)

    def test_empty_multiselect_is_marked_and_blocks_next(self):
        first = self._instance_id()
        self._form("stance").find_element(By.CSS_SELECTOR, "input[type='radio']").click()
        time.sleep(0.5)
        self._next()

        self.assertEqual(self._instance_id(), first)
        self.assertIn("required-unfilled", self._form("sources").get_attribute("class"))
        self.assertNotIn("required-unfilled", self._form("stance").get_attribute("class"))
        self.assertNotIn("Navigation failed", self.driver.page_source)

    def test_free_text_alone_answers_radio_and_multiselect(self):
        first = self._instance_id()
        self._free_input("stance").send_keys("neither")
        self._free_input("sources").send_keys("a podcast")
        time.sleep(1)
        self._next()

        self.assertNotEqual(self._instance_id(), first)
        self.assertEqual(
            self.driver.find_elements(By.CSS_SELECTOR, ".required-unfilled"), [])


if __name__ == "__main__":
    unittest.main()
