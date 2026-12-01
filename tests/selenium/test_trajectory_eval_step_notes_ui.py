"""
``trajectory_eval`` with ``step_notes: always``: a note typed on a step the
annotator called correct is saved, survives the step being re-marked, and is
back on screen after Next -> Previous.

Before ``step_notes``, the only free text on a step was the rationale inside
the error panel, which a correct step never shows and which is deleted when a
step is re-marked correct.
"""

import json
import os
import time
import unittest

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

NOTE = "Right call, but it searched twice."
ITEMS = [
    {"id": "trace_a", "task": "Find the weather.",
     "steps": [{"action": "search_web('weather')"}, {"action": "click_result(0)"},
               {"action": "write_file('w.txt')"}]},
    {"id": "trace_b", "task": "Book a table.",
     "steps": [{"action": "open_site()"}, {"action": "fill_form()"}]},
]


class TestTrajectoryEvalStepNotesUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = create_test_directory("trajectory_eval_step_notes_ui")
        data_file = create_test_data_file(cls.test_dir, ITEMS)
        config_file = create_test_config(
            cls.test_dir,
            [{"annotation_type": "trajectory_eval", "name": "step_eval",
              "description": "Evaluate each step", "steps_key": "steps",
              "step_text_key": "action", "step_notes": "always",
              "error_types": [{"name": "reasoning"}, {"name": "execution"}]}],
            data_files=[data_file],
            item_properties={"id_key": "id", "text_key": "task"})
        cls.port = find_free_port()
        cls.server = FlaskTestServer(port=cls.port, debug=False, config_file=config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)

        cls.chrome_options = ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                    "--disable-gpu", "--window-size=1400,1000"):
            cls.chrome_options.add_argument(arg)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.stop_server()
        cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        self.user = f"notes_user_{int(time.time() * 1000)}"

    def tearDown(self):
        self.driver.quit()

    # ------------------------------------------------------------------ helpers

    def _login(self):
        d = self.driver
        d.get(f"{self.server.base_url}/")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.ID, "login-email")))
        d.find_element(By.ID, "login-email").send_keys(self.user)
        d.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(d, 15).until(EC.visibility_of_element_located((By.ID, "main-content")))
        self._wait_for_cards()

    def _wait_for_cards(self):
        WebDriverWait(self.driver, 15).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, '.traj-step-card[data-step-index="0"] .traj-note')))

    def _card(self, idx):
        return self.driver.find_element(
            By.CSS_SELECTOR, f'.traj-step-card[data-step-index="{idx}"]')

    def _note(self, idx):
        return self._card(idx).find_element(By.CSS_SELECTOR, ".traj-note")

    def _button(self, idx, value):
        return self._card(idx).find_element(
            By.CSS_SELECTOR, f'.traj-correctness-btn[data-value="{value}"]')

    def _click(self, element):
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", element)
        element.click()

    def _instance_id(self):
        # Read through script: the page is replaced on Next, so a held element
        # goes stale mid-wait.
        return self.driver.execute_script(
            "var el = document.getElementById('instance_id');"
            "return el ? el.value : null;")

    def _stored_steps(self, instance_id):
        """The steps the server holds, fetched with the browser's session."""
        body = self.driver.execute_async_script(
            "var done = arguments[arguments.length - 1];"
            "fetch('/get_annotations?instance_id=' + encodeURIComponent(arguments[0]),"
            "      {credentials: 'same-origin'})"
            "  .then(function(r) { return r.text(); }).then(done)"
            "  .catch(function(e) { done('ERR ' + e); });", instance_id)
        data = json.loads(body)
        raw = data["label_values"]["step_eval"]["step_eval"]
        return json.loads(raw)["steps"]

    # -------------------------------------------------------------------- tests

    def test_a_note_on_a_correct_step_persists(self):
        d = self.driver
        self._login()
        first_item = self._instance_id()

        # Every step has a visible note box; the error panel stays shut.
        for idx in range(3):
            self.assertTrue(self._note(idx).is_displayed())
        self._click(self._button(0, "correct"))
        self.assertFalse(d.find_element(By.ID, "step_eval-error-0").is_displayed())

        note = self._note(0)
        self._click(note)
        note.send_keys(NOTE)

        # Re-marking the step wrong and back to correct (which clears the
        # rationale) and toggling the verdict off must all leave the note.
        self._click(self._button(0, "incorrect"))
        self._click(self._button(0, "correct"))
        self._click(self._button(0, "correct"))   # toggles the verdict off
        self.assertEqual(self._note(0).get_attribute("value"), NOTE)
        self._click(self._button(0, "correct"))
        time.sleep(1.5)  # save debounce

        steps = self._stored_steps(first_item)
        self.assertEqual(steps[0].get("note"), NOTE)
        self.assertEqual(steps[0].get("correctness"), "correct")
        self.assertNotIn("rationale", steps[0])
        self.assertNotIn("note", steps[1])

        # Next: a different trace, with empty note boxes.
        d.execute_script("document.getElementById('next-btn').click();")
        WebDriverWait(d, 15).until(lambda drv: self._instance_id() != first_item)
        self._wait_for_cards()
        time.sleep(1.0)
        self.assertEqual(self._note(0).get_attribute("value"), "")

        # Previous: the note and the verdict are back on screen.
        d.execute_script("document.getElementById('prev-btn').click();")
        WebDriverWait(d, 15).until(lambda drv: self._instance_id() == first_item)
        self._wait_for_cards()
        time.sleep(1.5)
        self.assertEqual(self._note(0).get_attribute("value"), NOTE)
        self.assertTrue(self._note(0).is_displayed())
        self.assertIn("selected", self._button(0, "correct").get_attribute("class"))
        self.assertEqual(self._stored_steps(first_item)[0].get("note"), NOTE)

    def test_clearing_a_note_removes_it(self):
        self._login()
        item = self._instance_id()
        note = self._note(1)
        self._click(note)
        note.send_keys("temporary")
        time.sleep(1.5)
        self.assertEqual(self._stored_steps(item)[1].get("note"), "temporary")
        note.send_keys("\b" * len("temporary"))
        time.sleep(1.5)
        self.assertNotIn("note", self._stored_steps(item)[1])


if __name__ == "__main__":
    unittest.main()
