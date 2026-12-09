"""
Keyboard use of the annotation page, driven with real keys and clicks:

- Arrows on a radio reached with Tab move the choice and stay on the item
  (they used to change the item); a click on a label followed by an arrow
  still changes the item.
- A closed instructions banner stays closed on the next item (each item is a
  new page, and it used to reopen every time); opening it again carries over.
- The first Tab reaches "Skip to task", and Enter moves focus into the task.
"""

import json
import os
import time
import unittest

import yaml
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import create_test_directory

SCHEME = {"annotation_type": "radio", "name": "tone", "description": "Tone?",
          "labels": ["calm", "tense", "angry"]}


def _chrome():
    options = ChromeOptions()
    for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                "--disable-gpu", "--window-size=1400,1000"):
        options.add_argument(arg)
    options.set_capability("goog:loggingPrefs", {"browser": "SEVERE"})
    return webdriver.Chrome(options=options)


def _project():
    work = os.path.abspath(create_test_directory("annotation_page_keyboard"))
    with open(os.path.join(work, "data.jsonl"), "w") as f:
        for i in range(1, 6):
            f.write(json.dumps({"id": f"k{i}", "text": f"Message {i}"}) + "\n")
    config = {
        "annotation_task_name": "annotation_page_keyboard",
        "task_dir": work,
        "data_files": ["data.jsonl"],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "output_annotation_dir": os.path.join(work, "output"),
        "user_config": {"allow_all_users": True, "users": []},
        "require_password": False,
        "site_dir": "default",
        "alert_time_each_instance": 10000000,
        "annotation_instructions": "Pick the **tone** of each message.",
        "annotation_schemes": [SCHEME],
    }
    path = os.path.join(work, "config.yaml")
    with open(path, "w") as f:
        yaml.safe_dump(config, f)
    return path


class TestAnnotationPageKeyboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = FlaskTestServer(port=find_free_port(preferred_port=9470), debug=False,
                                     config_file=_project())
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=20)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop_server()

    def setUp(self):
        self.driver = _chrome()
        self.addCleanup(self.driver.quit)
        d = self.driver
        d.get(f"{self.server.base_url}/")
        field = WebDriverWait(d, 10).until(
            EC.visibility_of_element_located((By.ID, "login-email")))
        field.send_keys(f"kb_{self._testMethodName}_{int(time.time() * 1000)}")
        d.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(d, 10).until(lambda drv: not drv.find_elements(By.ID, "login-email"))
        self.load()

    def load(self):
        self.driver.get(f"{self.server.base_url}/annotate")
        WebDriverWait(self.driver, 10).until(
            EC.visibility_of_element_located((By.CSS_SELECTOR, "input[name='tone']")))

    def js(self, script, *args):
        return self.driver.execute_script(script, *args)

    def instance_id(self):
        return self.js("var e = document.getElementById('instance_id'); return e && e.value;")

    def active(self):
        return self.js("var a = document.activeElement; return a && (a.id || a.tagName);")

    def checked(self):
        return self.js("return [...document.querySelectorAll('input[name=tone]')]"
                       ".filter(x => x.checked).map(x => x.value);")

    def keys(self, *keys):
        ActionChains(self.driver).send_keys(*keys).perform()

    def tab_to(self, predicate_js, limit=40):
        for _ in range(limit):
            self.keys(Keys.TAB)
            if self.js(f"var a = document.activeElement; return !!({predicate_js});"):
                return
        self.fail(f"Tab never reached {predicate_js}")

    def wait_new_item(self, before):
        WebDriverWait(self.driver, 10).until(lambda d: self.instance_id() not in (None, before))
        WebDriverWait(self.driver, 10).until(
            EC.visibility_of_element_located((By.CSS_SELECTOR, "input[name='tone']")))

    def banner_open(self):
        return self.js("return document.getElementById('annotation-instructions-banner').open;")

    def test_arrows_on_a_keyboard_focused_radio_move_the_choice(self):
        item = self.instance_id()
        self.tab_to("a.name === 'tone'")
        self.keys(Keys.ARROW_RIGHT)
        time.sleep(0.5)
        self.assertEqual(self.instance_id(), item, "the arrow changed the item")
        self.assertEqual(self.checked(), ["tense"])
        self.keys(Keys.ARROW_LEFT)
        time.sleep(0.5)
        self.assertEqual(self.instance_id(), item)
        self.assertEqual(self.checked(), ["calm"])

    def test_an_arrow_after_clicking_a_label_changes_the_item(self):
        item = self.instance_id()
        self.driver.find_element(By.CSS_SELECTOR, "label[for='tone_tense_radio']").click()
        self.assertEqual(self.checked(), ["tense"])
        self.keys(Keys.ARROW_RIGHT)
        self.wait_new_item(item)

    def test_a_closed_banner_stays_closed_on_the_next_item(self):
        self.assertTrue(self.banner_open())
        self.driver.find_element(By.CSS_SELECTOR, "#annotation-instructions-banner summary").click()
        self.assertFalse(self.banner_open())
        item = self.instance_id()
        self.driver.find_element(By.ID, "next-btn").click()
        self.wait_new_item(item)
        self.assertFalse(self.banner_open(), "the banner reopened on the next item")

        self.driver.find_element(By.CSS_SELECTOR, "#annotation-instructions-banner summary").click()
        item = self.instance_id()
        self.driver.find_element(By.ID, "next-btn").click()
        self.wait_new_item(item)
        self.assertTrue(self.banner_open(), "reopening the banner did not carry over")

    def test_first_tab_reaches_skip_to_task_and_enter_moves_into_it(self):
        self.keys(Keys.TAB)
        self.assertEqual(self.active(), "skip-to-task")
        link = self.driver.find_element(By.ID, "skip-to-task")
        self.assertGreaterEqual(link.rect["y"], 0, "the focused skip link is off screen")
        self.keys(Keys.ENTER)
        self.assertEqual(self.active(), "task_layout")
        self.assertNotIn("#", self.driver.current_url)
        self.keys(Keys.TAB)
        self.assertTrue(self.js("return !!document.activeElement.closest('#task_layout');"),
                        "the Tab after skipping left the task")
        self.assertLess(link.rect["y"], 0, "the skip link stayed on screen without focus")


if __name__ == "__main__":
    unittest.main()
