"""
Selenium: "Nothing to mark here" on a required span question.

Ticking the box answers the question in the browser (Next goes through), the
answer is stored on the server, and the box is ticked again after navigating
away and back (Next, then Previous; a refresh would let the browser restore
form state on its own).
"""
import time
import unittest

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)


class TestNothingOptionUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        opts = ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                    "--disable-gpu", "--window-size=1400,1000"):
            opts.add_argument(arg)
        cls.chrome_options = opts
        cls.test_dir = create_test_directory("nothing_option_ui")
        create_test_data_file(cls.test_dir, [
            {"id": "1", "text": "The sky is blue."},
            {"id": "2", "text": "Alice met Bob."},
        ])
        cls.config_path = create_test_config(cls.test_dir, [
            {"annotation_type": "span", "name": "ents", "labels": ["PER"],
             "description": "Mark people", "required": True},
        ])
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
        self.user = f"nothing_ui_{time.time_ns()}"
        self.driver = webdriver.Chrome(options=self.chrome_options)
        d = self.driver
        d.get(f"{self.server.base_url}/")
        time.sleep(0.5)
        d.find_element(By.NAME, "email").send_keys(self.user)
        for pw in d.find_elements(By.NAME, "pass"):
            pw.send_keys("password123")
        d.find_element(By.CSS_SELECTOR, "button[type='submit'], input[type='submit']").click()
        time.sleep(1)
        d.get(f"{self.server.base_url}/annotate")
        time.sleep(1)

    def tearDown(self):
        self.driver.quit()

    def _instance_id(self):
        return self.driver.execute_script(
            "var e = document.getElementById('instance_id'); return e && e.value;")

    def _box(self):
        return self.driver.find_element(By.CSS_SELECTOR, "input.nothing-here-checkbox")

    def _click(self, by, value):
        el = self.driver.find_element(by, value)
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
        el.click()
        time.sleep(2)

    def test_ticked_box_answers_and_survives_navigation(self):
        from potato.user_state_management import get_user_state_manager
        first = self._instance_id()

        # Nothing ticked: Next stays on the item, the question is marked.
        self._click(By.ID, "next-btn")
        self.assertEqual(self._instance_id(), first)
        form = self.driver.find_element(By.CSS_SELECTOR, ".annotation-form[data-schema-name='ents']")
        self.assertIn("required-unfilled", form.get_attribute("class"))

        # Tick it (a real click on its label) and move on.
        self._click(By.CSS_SELECTOR, "label.nothing-option-label")
        self.assertTrue(self._box().is_selected())
        self._click(By.ID, "next-btn")
        self.assertNotEqual(self._instance_id(), first)

        state = get_user_state_manager().get_user_state(self.user)
        self.assertEqual(state.get_nothing_schemas(first), {"ents"})

        # Back: ticked again, from the server.
        self._click(By.ID, "prev-btn")
        self.assertEqual(self._instance_id(), first)
        self.assertTrue(self._box().is_selected())

        # Unticking clears the stored answer.
        self._click(By.CSS_SELECTOR, "label.nothing-option-label")
        self.assertFalse(self._box().is_selected())
        time.sleep(1)
        self.assertEqual(state.get_nothing_schemas(first), set())


if __name__ == "__main__":
    unittest.main()
