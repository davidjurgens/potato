#!/usr/bin/env python3
"""
Selenium tests for the annotation-page pieces of QDA batch E:

- "Show layers": hiding one span scheme's highlights, kept across a reload.
- Coding stripes: one margin column per code, overlapping codes side by side,
  hidden layers left out, and the margin given back when switched off.
- AI code suggestions in the codebook tray: Suggest, Accept, and the accepted
  span still there after navigating away and back.
- Image codebook: a code added from the tray at runtime is selectable in the
  image palette, and a box drawn with it is saved under that code.

The AI endpoint is replaced in-process (FlaskTestServer runs the app in this
process) by one that returns a fixed reply, so the test covers Potato's
handling of the reply and the tray, not a model.
"""

import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

T1 = ("Interviewer: How do you get to the clinic?\n"
      "Pat: The commute is long. I take two buses and the commute eats my morning.\n"
      "Interviewer: And the cost?\nPat: The copay went up again.")
ITEMS = [{"id": "t1", "text": T1}, {"id": "t2", "text": "Pat: The nurse listened to me."}]
SCHEMES = [
    {"name": "codes", "description": "Codes", "annotation_type": "span", "codebook": True,
     "labels": [{"name": "access", "description": "Getting to care"},
                {"name": "cost", "description": "Money"}]},
    {"name": "tone", "description": "Tone", "annotation_type": "span",
     "labels": ["positive", "negative"]},
]


def _chrome(width=1400):
    o = ChromeOptions()
    for a in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
              "--disable-gpu", f"--window-size={width},1000"):
        o.add_argument(a)
    return o


def _span(schema, name, phrase):
    start = T1.index(phrase)
    return {"schema": schema, "name": name, "title": name, "start": start,
            "end": start + len(phrase), "value": phrase, "target_field": ""}


class _FakeEndpoint:
    def query(self, prompt, output_format=None):
        return json.dumps({"suggestions": [
            {"code": "cost", "quote": "The copay went up again.", "reason": "A price rise."}]})


class _ServerCase(unittest.TestCase):
    ITEMS = ITEMS
    SCHEMES = SCHEMES
    EXTRA = {}
    NAME = "qda_batch_e"

    @classmethod
    def setUpClass(cls):
        from tests.helpers.flask_test_setup import FlaskTestServer
        from tests.helpers.port_manager import find_free_port
        from tests.helpers.test_utils import create_test_config, create_test_data_file
        tests_dir = Path(__file__).parent.parent
        cls.test_dir = os.path.join(tests_dir, "output", f"{cls.NAME}_{int(time.time())}")
        os.makedirs(cls.test_dir, exist_ok=True)
        cls.prepare(cls.test_dir)
        data_file = create_test_data_file(cls.test_dir, cls.ITEMS)
        cls.config_file = create_test_config(
            cls.test_dir, cls.SCHEMES, data_files=[data_file],
            annotation_task_name=f"{cls.NAME} UI", require_password=False,
            additional_config=dict({"qda_mode": {"enabled": True}}, **cls.EXTRA))
        cls.server = FlaskTestServer(port=find_free_port(), debug=False,
                                     config_file=cls.config_file)
        assert cls.server.start_server(), "server did not start"
        cls.server._wait_for_server_ready(timeout=10)

    @classmethod
    def prepare(cls, test_dir):
        pass

    @classmethod
    def tearDownClass(cls):
        from tests.helpers.test_utils import cleanup_test_directory
        if hasattr(cls, "server"):
            cls.server.stop_server()
        if hasattr(cls, "test_dir"):
            cleanup_test_directory(cls.test_dir)

    def start(self, width=1400):
        self.driver = webdriver.Chrome(options=_chrome(width))
        self.wait = WebDriverWait(self.driver, 15)
        self.driver.get(f"{self.server.base_url}/")
        self.wait.until(EC.presence_of_element_located((By.ID, "login-email")))
        self.driver.find_element(By.ID, "login-email").send_keys(f"c{int(time.time() * 1000)}")
        self.driver.find_element(By.CSS_SELECTOR, "#login-content form").submit()
        self.wait.until(EC.presence_of_element_located((By.ID, "instance_id")))

    def tearDown(self):
        if getattr(self, "driver", None):
            self.driver.quit()

    def post(self, url, body):
        return self.driver.execute_async_script("""
            const done = arguments[arguments.length - 1];
            fetch(arguments[0], {method: 'POST', headers: {'Content-Type': 'application/json'},
                                 body: JSON.stringify(arguments[1])})
              .then(r => r.json().then(j => done([r.status, j]))).catch(e => done([0, String(e)]));
        """, url, body)

    def get_json(self, url):
        return self.driver.execute_async_script("""
            const done = arguments[arguments.length - 1];
            fetch(arguments[0]).then(r => r.json()).then(done).catch(e => done(String(e)));
        """, url)

    def close_notes(self):
        close = self.driver.find_elements(By.ID, "memo-panel-close")
        if close and close[0].is_displayed():
            close[0].click()

    def reload_annotate(self):
        self.driver.get(f"{self.server.base_url}/annotate")
        self.wait.until(EC.presence_of_element_located((By.ID, "instance_id")))

    def click(self, element):
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", element)
        element.click()


class TestLayersAndStripes(_ServerCase):
    NAME = "qda_layers_stripes"

    def setUp(self):
        self.start()
        status, _ = self.post("/updateinstance", {
            "instance_id": "t1", "annotations": {}, "span_annotations": [
                _span("codes", "access", "The commute is long. I take two buses"),
                _span("codes", "cost", "The copay went up again."),
                _span("tone", "negative", "commute eats my morning")]})
        self.assertEqual(status, 200)
        self.reload_annotate()
        self.wait.until(lambda d: len(d.find_elements(
            By.CSS_SELECTOR, "#span-overlays .span-overlay-pure")) == 3)
        self.close_notes()

    def visible(self, schema):
        return self.driver.execute_script("""
            return Array.from(document.querySelectorAll(
                '#span-overlays .span-overlay-pure[data-schema="' + arguments[0] + '"]'))
              .filter(o => getComputedStyle(o).display !== 'none').length;""", schema)

    def layer_box(self, schema):
        return self.driver.find_element(
            By.CSS_SELECTOR, f'#span-layers-bar input[data-schema="{schema}"]')

    def stripes(self):
        return self.driver.execute_script("""
            return Array.from(document.querySelectorAll('#coding-stripes .coding-stripe'))
              .map(b => [b.title, b.style.left]);""")

    def counts(self):
        return self.visible("tone"), self.visible("codes")

    def test_hiding_a_layer_survives_reload(self):
        self.wait.until(lambda d: d.find_elements(By.ID, "span-layers-bar"))
        self.click(self.layer_box("tone"))
        self.wait.until(lambda d: self.counts() == (0, 2))
        self.reload_annotate()
        self.wait.until(lambda d: d.find_elements(By.ID, "span-layers-bar"))
        self.wait.until(lambda d: len(d.find_elements(
            By.CSS_SELECTOR, "#span-overlays .span-overlay-pure")) == 3)
        self.assertFalse(self.layer_box("tone").is_selected())
        self.wait.until(lambda d: self.counts() == (0, 2))
        self.click(self.layer_box("tone"))
        self.wait.until(lambda d: self.counts() == (1, 2))

    def test_stripes_one_column_per_code(self):
        switch = self.driver.find_element(By.CSS_SELECTOR, "#coding-stripes-switch input")
        self.click(switch)
        self.wait.until(lambda d: len(self.stripes()) == 3)
        columns = dict(self.stripes())
        # access and negative overlap in the text; they get different columns.
        self.assertEqual(len(set(columns.values())), 3, columns)
        legend = self.driver.find_element(By.ID, "coding-stripes-legend").text
        self.assertIn("access, cost, negative", legend)
        # The text gave up the margin, so no highlight runs under the stripes.
        overflow = self.driver.execute_script("""
            var box = document.getElementById('text-content').getBoundingClientRect();
            return Array.from(document.querySelectorAll('#span-overlays .span-overlay-pure *'))
              .some(e => { var r = e.getBoundingClientRect();
                           return r.width && r.right > box.right + 1; });""")
        self.assertFalse(overflow)
        # A hidden layer's codes leave the margin.
        self.click(self.layer_box("tone"))
        self.wait.until(lambda d: len(self.stripes()) == 2)
        self.assertNotIn("negative", dict(self.stripes()))
        # Off gives the margin back.
        self.click(self.driver.find_element(By.CSS_SELECTOR, "#coding-stripes-switch input"))
        self.wait.until(lambda d: not self.stripes())
        self.assertFalse(self.driver.execute_script(
            "return document.getElementById('text-content').classList.contains('has-coding-stripes')"))


class TestCodeSuggestions(_ServerCase):
    NAME = "qda_suggest"
    EXTRA = {"ai_support": {"enabled": True, "endpoint_type": "openai",
                            "ai_config": {"model": "x", "api_key": "EMPTY",
                                          "base_url": "http://127.0.0.1:9/v1"}}}

    @classmethod
    def setUpClass(cls):
        cls.patcher = patch("potato.codebook.suggest._endpoint", return_value=_FakeEndpoint())
        cls.patcher.start()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls.patcher.stop()

    def test_accepting_a_suggestion_codes_the_passage(self):
        self.start()
        # QDA Mode opens Notes by default. The Codebook tab sits at the Notes
        # panel's edge, and opening it puts Notes away.
        self.wait.until(EC.visibility_of_element_located((By.ID, "memo-panel")))
        toggle = self.wait.until(EC.element_to_be_clickable((By.ID, "cb-panel-toggle")))
        toggle.click()
        self.assertFalse(self.driver.find_element(By.ID, "memo-panel").is_displayed())
        self.assertTrue(self.driver.find_element(By.ID, "memo-panel-toggle").is_displayed())
        button = self.wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, ".cb-suggest-btn")))
        button.click()
        item = self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, ".cb-suggest-item")))
        self.assertIn("cost", item.text)
        self.assertIn("The copay went up again.", item.text)
        self.assertIn("A price rise.", item.text)
        item.find_element(By.CSS_SELECTOR, ".cb-suggest-accept").click()
        self.wait.until(lambda d: not d.find_elements(By.CSS_SELECTOR, ".cb-suggest-item"))
        self.wait.until(lambda d: d.find_elements(
            By.CSS_SELECTOR, '#span-overlays .span-overlay-pure[data-label="cost"]'))
        # Stored on the server, under the coder.
        segs = self.get_json("/api/codebook/segments?code=codes%3A%3Acost")
        self.assertEqual([s["text"] for s in segs["segments"]], ["The copay went up again."])
        # Away and back: the highlight is drawn from what was saved.
        self.post("/annotate", {"action": "next_instance"})
        self.reload_annotate()
        self.assertEqual(self.driver.find_element(By.ID, "instance_id").get_attribute("value"), "t2")
        self.post("/annotate", {"action": "prev_instance"})
        self.reload_annotate()
        self.assertEqual(self.driver.find_element(By.ID, "instance_id").get_attribute("value"), "t1")
        self.wait.until(lambda d: d.find_elements(
            By.CSS_SELECTOR, '#span-overlays .span-overlay-pure[data-label="cost"]'))


    def test_narrow_screens_start_with_notes_closed(self):
        """Below 1024px the Notes panel covers most of the page, Codebook tab
        included, so it does not open on its own there."""
        self.start(width=900)
        self.assertFalse(self.driver.find_element(By.ID, "memo-panel").is_displayed())
        self.wait.until(EC.element_to_be_clickable((By.ID, "cb-panel-toggle"))).click()
        self.wait.until(EC.visibility_of_element_located((By.ID, "cb-panel")))
        self.driver.find_element(By.ID, "cb-panel-close").click()
        notes = self.wait.until(EC.element_to_be_clickable((By.ID, "memo-panel-toggle")))
        notes.click()
        self.assertEqual(self.driver.switch_to.active_element.get_attribute("id"), "memo-new-body")
        self.driver.switch_to.active_element.send_keys(Keys.ESCAPE)
        self.wait.until(lambda d: not d.find_element(By.ID, "memo-panel").is_displayed())
        self.assertEqual(self.driver.switch_to.active_element.get_attribute("id"),
                         "memo-panel-toggle")


class TestImageCodebook(_ServerCase):
    NAME = "qda_image_codebook"
    ITEMS = [{"id": "p1", "image_url": "/media/one.png"},
             {"id": "p2", "image_url": "/media/two.png"}]
    SCHEMES = [{"name": "boxes", "description": "Box each animal",
                "annotation_type": "image_annotation", "source_field": "image_url",
                "tools": ["bbox"], "codebook": True,
                "labels": [{"name": "deer", "color": "#f58231"}]}]
    EXTRA = {"item_properties": {"id_key": "id", "text_key": "image_url"}}

    @classmethod
    def prepare(cls, test_dir):
        from PIL import Image
        os.makedirs(os.path.join(test_dir, "media"), exist_ok=True)
        for name, colour in (("one", (90, 140, 90)), ("two", (120, 100, 80))):
            Image.new("RGB", (640, 480), colour).save(os.path.join(test_dir, "media", f"{name}.png"))

    def palette(self):
        return [b for b in self.driver.find_elements(
            By.CSS_SELECTOR, ".image-annotation-container [data-label]") if b.is_displayed()]

    def test_code_added_from_the_tray_draws_and_saves(self):
        self.start()
        self.wait.until(lambda d: any(b.get_attribute("data-label") == "deer"
                                      for b in self.palette()))
        self.wait.until(EC.element_to_be_clickable((By.ID, "cb-panel-toggle"))).click()
        field = self.wait.until(EC.visibility_of_element_located(
            (By.CSS_SELECTOR, "#cb-panel input[placeholder^='Add a code']")))
        field.send_keys("fox")
        self.driver.find_element(By.ID, "cb-add-btn").click()
        self.wait.until(lambda d: any(b.get_attribute("data-label") == "fox" for b in self.palette()))
        self.driver.find_element(By.ID, "cb-panel-close").click()
        fox = [b for b in self.palette() if b.get_attribute("data-label") == "fox"][0]
        self.click(fox)
        canvas = self.driver.find_element(By.CLASS_NAME, "upper-canvas")
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", canvas)
        w, h = canvas.size["width"], canvas.size["height"]
        (ActionChains(self.driver)
         .move_to_element_with_offset(canvas, int(-w / 6), int(-h / 6))
         .click_and_hold().move_by_offset(90, 70).release().perform())
        iid = self.driver.find_element(By.ID, "instance_id").get_attribute("value")

        def saved():
            ann = self.get_json(f"/get_annotations?instance_id={iid}")
            return "fox" in json.dumps(ann)
        WebDriverWait(self.driver, 10).until(lambda d: saved())
        # Away and back: the box is restored with its code.
        self.post("/annotate", {"action": "next_instance"})
        self.reload_annotate()
        self.post("/annotate", {"action": "prev_instance"})
        self.reload_annotate()
        self.assertEqual(self.driver.find_element(By.ID, "instance_id").get_attribute("value"), iid)
        WebDriverWait(self.driver, 10).until(lambda d: d.execute_script("""
            var c = document.querySelector('.image-annotation-container');
            var m = c && c.annotationManager;
            var raw = m && m._serializeAnnotations && m._serializeAnnotations();
            var list = typeof raw === 'string' ? JSON.parse(raw || '[]') : (raw || []);
            return list.some(a => a.label === 'fox' && a.type === 'bbox');"""))
        # And the palette shows the code it was drawn with.
        self.assertTrue(any(b.get_attribute("data-label") == "fox" for b in self.palette()))


if __name__ == "__main__":
    unittest.main()
