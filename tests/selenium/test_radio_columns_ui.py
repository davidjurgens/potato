"""
radio display_config.num_columns in a browser: a 16-option radio in a grid.

At desktop width the options sit four to a row, filled row by row; under
640 px the grid uses two columns, and the page never scrolls sideways. A
click and a number key still pick an option, and the pick is saved.
"""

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

LABELS = ["wood", "metal", "glass", "plastic", "fabric", "leather", "paper", "rubber",
          "ceramic", "stone", "foam", "cork", "sponge", "felt", "silicone", "cardboard"]


class TestRadioColumnsUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("radio_columns_ui")
        port = find_free_port(preferred_port=9417)
        data_file = create_test_data_file(cls.test_dir, [{"id": "m1", "text": "A cold smooth object."},
                                                         {"id": "m2", "text": "Another."}])
        cls.config_file = create_test_config(
            cls.test_dir,
            [{"annotation_type": "radio", "name": "material", "description": "Material",
              "labels": LABELS, "sequential_key_binding": True,
              "display_config": {"num_columns": 4}}],
            data_files=[data_file], port=port, annotation_task_name="test_radio_columns_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)
        cls.drivers = []

    @classmethod
    def _cleanup(cls):
        for driver in getattr(cls, "drivers", []):
            driver.quit()
        if getattr(cls, "server", None) is not None:
            cls.server.stop_server()
        if getattr(cls, "test_dir", None):
            cleanup_test_directory(cls.test_dir)

    def _open(self, width, user):
        options = ChromeOptions()
        for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", f"--window-size={width},1200"):
            options.add_argument(flag)
        driver = webdriver.Chrome(options=options)
        self.drivers.append(driver)
        driver.get(f"{self.server.base_url}/")
        WebDriverWait(driver, 30).until(EC.presence_of_element_located((By.NAME, "email")))
        driver.find_element(By.NAME, "email").send_keys(user)
        for field in driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".shadcn-radio-options.columns")))
        return driver

    def _rows(self, driver):
        """The option labels, grouped by the row they render in."""
        tops = driver.execute_script(
            "return [...document.querySelectorAll('.shadcn-radio-options > *')]"
            ".filter(e => e.offsetParent !== null)"
            ".map(e => [Math.round(e.getBoundingClientRect().top), e.querySelector('input').value]);")
        rows = {}
        for top, value in tops:
            rows.setdefault(top, []).append(value)
        return [rows[t] for t in sorted(rows)]

    def test_four_columns_on_a_desktop(self):
        driver = self._open(1400, "wide_user")
        rows = self._rows(driver)
        self.assertEqual(rows[0], LABELS[:4])
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(len(r) == 4 for r in rows))

        driver.find_element(By.CSS_SELECTOR, "input[value='ceramic']").click()
        driver.find_element(By.TAG_NAME, "body").send_keys("2")
        time.sleep(1.8)
        session = requests.Session()
        for cookie in driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        stored = session.get(f"{self.server.base_url}/get_annotations",
                             params={"instance_id": "m1"}).json().get("label_values") or {}
        self.assertEqual(stored.get("material"), {"metal": "metal"})

    def test_two_columns_on_a_narrow_screen(self):
        driver = self._open(560, "narrow_user")
        rows = self._rows(driver)
        self.assertEqual(rows[0], LABELS[:2])
        self.assertTrue(all(len(r) == 2 for r in rows))
        self.assertLessEqual(driver.execute_script("return document.documentElement.scrollWidth"),
                             driver.execute_script("return window.innerWidth"))


if __name__ == "__main__":
    unittest.main()
