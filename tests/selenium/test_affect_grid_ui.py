#!/usr/bin/env python3
"""
affect_grid in a real browser.

- A real click (ActionChains) on the pad places the marker where it was
  clicked; Next then Previous brings it back at the same spot (the drawn
  marker, not just the hidden input), and /get_annotations has the value.
- The keyboard: focus the pad, the first arrow centres, Shift+arrow moves five
  steps, and ArrowRight on the pad does not move to the next item.
- An item nobody touched stays unanswered: Next is blocked while the grid is
  required, and nothing is stored for it.
- Clear removes the stored answer.
- On a survey (phase) page the answer is saved and comes back from the
  server on a fresh load, through the phase-page render path.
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

SCHEME = {
    "annotation_type": "affect_grid", "name": "affect",
    "description": "How does this sentence feel?",
    "shape": "square", "size": 300,
    "x_axis": {"name": "valence", "min": -1, "max": 1, "min_label": "Unpleasant",
               "max_label": "Pleasant"},
    "y_axis": {"name": "arousal", "min": -1, "max": 1, "min_label": "Calm",
               "max_label": "Excited"},
    "label_requirement": {"required": True},
}


def _chrome():
    options = ChromeOptions()
    for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                "--disable-gpu", "--window-size=1400,1000"):
        options.add_argument(arg)
    options.set_capability("goog:loggingPrefs", {"browser": "SEVERE"})
    return webdriver.Chrome(options=options)


def _write_project(name, config_extra, items, phase_files=None):
    work = create_test_directory(name)
    with open(os.path.join(work, "data.jsonl"), "w") as f:
        for item in items:
            f.write(json.dumps(item) + "\n")
    for fname, schemes in (phase_files or {}).items():
        with open(os.path.join(work, fname), "w") as f:
            json.dump(schemes, f)
    config = {
        "annotation_task_name": name,
        "task_dir": os.path.abspath(work),
        "data_files": ["data.jsonl"],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "output_annotation_dir": os.path.join(os.path.abspath(work), "output"),
        "user_config": {"allow_all_users": True, "users": []},
        "require_password": False,
        "site_dir": "default",
        "alert_time_each_instance": 10000000,
    }
    config.update(config_extra)
    path = os.path.join(work, "config.yaml")
    with open(path, "w") as f:
        yaml.safe_dump(config, f)
    return path


class _GridPage:
    """Helpers shared by both classes."""

    def login(self, user):
        d = self.driver
        d.get(f"{self.server.base_url}/")
        field = WebDriverWait(d, 10).until(EC.visibility_of_element_located((By.ID, "login-email")))
        field.clear()
        field.send_keys(user)
        d.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(d, 10).until(lambda drv: not drv.find_elements(By.ID, "login-email"),
                                   message="the login form never went away")

    def pad(self):
        return WebDriverWait(self.driver, 10).until(
            EC.visibility_of_element_located((By.CSS_SELECTOR, "form#affect .ag-pad")))

    def value(self):
        raw = self.driver.find_element(By.CSS_SELECTOR, "form#affect input.affect-grid-input") \
            .get_attribute("value")
        return json.loads(raw) if raw else None

    def marker_offset(self):
        """Where the drawn marker's centre is, in pixels from the pad's top-left."""
        return self.driver.execute_script("""
            const pad = document.querySelector('form#affect .ag-pad');
            const m = pad.querySelector('.ag-marker');
            if (m.hidden || getComputedStyle(m).display === 'none') return null;
            const p = pad.getBoundingClientRect(), r = m.getBoundingClientRect();
            return [r.left + r.width / 2 - p.left, r.top + r.height / 2 - p.top, p.width, p.height];
        """)

    def click_pad(self, fx, fy):
        """A real click at a fraction of the pad's width and height."""
        pad = self.pad()
        size = pad.size
        # Selenium 4 offsets are from the element's centre.
        ActionChains(self.driver).move_to_element_with_offset(
            pad, int((fx - 0.5) * size["width"]), int((fy - 0.5) * size["height"])).click().perform()

    def console_errors(self):
        try:
            return [e["message"] for e in self.driver.get_log("browser")
                    if e.get("level") == "SEVERE" and "favicon" not in e["message"]]
        except Exception:
            return []


class TestAffectGridItems(_GridPage, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        items = [{"id": f"s{i}", "text": f"Sentence {i}"} for i in range(1, 5)]
        config = _write_project("affect_grid_ui", {"annotation_schemes": [SCHEME]}, items)
        cls.server = FlaskTestServer(port=find_free_port(preferred_port=9460), debug=False,
                                     config_file=config)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=20)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop_server()

    def setUp(self):
        self.driver = _chrome()
        self.login(f"ag_{self._testMethodName}_{int(time.time() * 1000)}")
        self.driver.get(f"{self.server.base_url}/annotate")
        self.pad()

    def tearDown(self):
        self.driver.quit()

    def instance_id(self):
        # Read through script: navigation replaces #instance_id, and a held
        # element reference goes stale between the lookup and the read.
        return self.driver.execute_script(
            "var e = document.getElementById('instance_id'); return e && e.value;")

    def go(self, which, expect_change=True):
        before = self.instance_id()
        self.driver.find_element(By.ID, f"{which}-btn").click()
        if expect_change:
            WebDriverWait(self.driver, 10).until(lambda d: self.instance_id() != before)
            self.pad()

    def stored(self, instance_id):
        return self.driver.execute_async_script(
            "var done = arguments[arguments.length - 1];"
            "fetch('/get_annotations?instance_id=' + arguments[0], {credentials: 'same-origin'})"
            ".then(r => r.json()).then(done, e => done(String(e)));", instance_id)

    def stored_point(self, instance_id):
        data = self.stored(instance_id)
        raw = ((data.get("label_values") or {}).get("affect") or {}).get("affect") if isinstance(data, dict) else None
        return json.loads(raw) if raw else None

    def wait_saved(self, instance_id, expected):
        WebDriverWait(self.driver, 10).until(
            lambda d: self.stored_point(instance_id) == expected,
            message=f"server never stored {expected}")

    def test_click_persists_across_next_and_previous(self):
        first = self.instance_id()
        self.assertIsNone(self.value())
        self.assertIsNone(self.marker_offset())
        self.click_pad(0.75, 0.25)
        placed = self.value()
        self.assertAlmostEqual(placed["x"], 0.5, delta=0.03)
        self.assertAlmostEqual(placed["y"], 0.5, delta=0.03)
        mx, my, w, h = self.marker_offset()
        self.assertAlmostEqual(mx / w, 0.75, delta=0.02)
        self.assertAlmostEqual(my / h, 0.25, delta=0.02)
        self.wait_saved(first, placed)

        self.go("next")
        self.assertNotEqual(self.instance_id(), first)
        self.assertIsNone(self.value(), "the next item opened with the last item's answer")
        self.assertIsNone(self.marker_offset())

        self.go("prev")
        self.assertEqual(self.instance_id(), first)
        self.assertEqual(self.value(), placed)
        back = self.marker_offset()
        self.assertIsNotNone(back, "the marker was not drawn after navigating back")
        self.assertAlmostEqual(back[0] / back[2], 0.75, delta=0.02)
        self.assertAlmostEqual(back[1] / back[3], 0.25, delta=0.02)
        readout = self.driver.find_element(By.CSS_SELECTOR, "form#affect .ag-readout").text
        self.assertIn("valence", readout)
        self.assertEqual(self.console_errors(), [])

    def test_keyboard_places_and_moves_without_changing_item(self):
        first = self.instance_id()
        pad = self.pad()
        pad.click()      # focus; this also places the marker near the centre
        placed = self.value()
        self.assertAlmostEqual(placed["x"], 0, delta=0.02)
        self.assertAlmostEqual(placed["y"], 0, delta=0.02)
        active = self.driver.execute_script(
            "return document.activeElement.classList.contains('ag-pad')")
        self.assertTrue(active, "clicking the pad did not focus it")
        ActionChains(self.driver).send_keys(Keys.HOME).perform()
        self.assertEqual(self.value(), {"x": 0, "y": 0})
        ActionChains(self.driver).send_keys(Keys.ARROW_RIGHT).perform()
        ActionChains(self.driver).key_down(Keys.SHIFT).send_keys(Keys.ARROW_UP).key_up(Keys.SHIFT).perform()
        self.assertEqual(self.value(), {"x": 0.1, "y": 0.5})
        self.assertEqual(self.instance_id(), first, "ArrowRight on the pad changed the item")
        self.wait_saved(first, {"x": 0.1, "y": 0.5})
        mx, my, w, h = self.marker_offset()
        self.assertAlmostEqual(mx / w, 0.55, delta=0.02)
        self.assertAlmostEqual(my / h, 0.25, delta=0.02)

    def test_first_arrow_on_an_unanswered_grid_centres(self):
        first = self.instance_id()
        self.driver.execute_script("document.querySelector('form#affect .ag-pad').focus()")
        ActionChains(self.driver).send_keys(Keys.ARROW_UP).perform()
        self.assertEqual(self.value(), {"x": 0, "y": 0})
        self.assertEqual(self.instance_id(), first)

    def test_untouched_item_stays_unanswered(self):
        first = self.instance_id()
        self.go("next", expect_change=False)
        time.sleep(1.0)
        self.assertEqual(self.instance_id(), first, "a required, unplaced grid let Next through")
        self.assertIsNone(self.value())
        self.assertIsNone(self.stored_point(first))

    def test_clear_removes_the_stored_answer(self):
        first = self.instance_id()
        self.click_pad(0.2, 0.8)
        placed = self.value()
        self.wait_saved(first, placed)
        self.driver.find_element(By.CSS_SELECTOR, "form#affect .ag-clear").click()
        self.assertIsNone(self.value())
        self.assertIsNone(self.marker_offset())
        WebDriverWait(self.driver, 10).until(lambda d: self.stored_point(first) is None,
                                             message="the cleared answer is still stored")


class TestAffectGridPhasePage(_GridPage, unittest.TestCase):
    """The survey page path: get_current_page_html restores the answer."""

    @classmethod
    def setUpClass(cls):
        items = [{"id": "s1", "text": "Sentence 1"}]
        survey = dict(SCHEME, name="affect", description="How do you feel right now?")
        config = _write_project(
            "affect_grid_phase_ui",
            {"annotation_schemes": [{"annotation_type": "radio", "name": "ok",
                                     "description": "OK?", "labels": ["yes", "no"]}],
             "phases": {"order": ["prestudy", "annotation"],
                        "prestudy": {"type": "prestudy", "file": "mood.json"},
                        "annotation": {"type": "annotation"}}},
            items, phase_files={"mood.json": [survey]})
        cls.server = FlaskTestServer(port=find_free_port(preferred_port=9470), debug=False,
                                     config_file=config)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=20)

    @classmethod
    def tearDownClass(cls):
        cls.server.stop_server()

    def setUp(self):
        self.driver = _chrome()

    def tearDown(self):
        self.driver.quit()

    def test_answer_is_saved_and_restored_on_the_survey_page(self):
        self.login(f"ag_phase_{int(time.time() * 1000)}")
        self.pad()
        self.assertIsNone(self.value())
        self.click_pad(0.25, 0.75)
        placed = self.value()
        self.assertAlmostEqual(placed["x"], -0.5, delta=0.03)
        self.assertAlmostEqual(placed["y"], -0.5, delta=0.03)
        time.sleep(2.0)      # the background save
        # A new navigation, not a refresh: the value can only come from the
        # server, which marks what it restored.
        self.driver.get(f"{self.server.base_url}/")
        self.pad()
        hidden = self.driver.find_element(By.CSS_SELECTOR, "form#affect input.affect-grid-input")
        self.assertEqual(hidden.get_attribute("data-server-set"), "true")
        self.assertEqual(self.value(), placed)
        mx, my, w, h = self.marker_offset()
        self.assertAlmostEqual(mx / w, 0.25, delta=0.02)
        self.assertAlmostEqual(my / h, 0.75, delta=0.02)
        self.assertEqual(self.console_errors(), [])


if __name__ == "__main__":
    unittest.main()
