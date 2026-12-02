"""
Parent shapes in a browser: a step box names the question box it belongs to.

HG-Bench draws step boxes inside a question box, in order, and checks the
containment at annotation time. A ``type: shape`` attribute picks the parent
(from a list, or by clicking it on the image), ``contained`` flags a child
outside its parent, and ``ordered`` numbers the children 1, 2, 3 ...
"""

import json
import os
import shutil
import time
import unittest

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory,
)

IMAGE = os.path.join(os.path.dirname(__file__), "..", "data", "test_image_400x300.png")


class TestParentShapeUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("parent_shape_ui")
        media = os.path.join(cls.test_dir, "media")
        os.makedirs(media, exist_ok=True)
        shutil.copy(IMAGE, os.path.join(media, "page.png"))
        schemes = [{
            "annotation_type": "image_annotation",
            "name": "layout",
            "description": "Box each question, then each step inside it",
            "source_field": "image",
            "tools": ["bbox"],
            "labels": [{"name": "question", "color": "#2563eb"},
                       {"name": "step", "color": "#16a34a"}],
            "attributes": [
                {"name": "parent", "type": "shape", "labels": ["step"],
                 "parent_labels": ["question"], "contained": True, "ordered": True,
                 "required": True},
            ],
        }]
        port = find_free_port(preferred_port=9395)
        data_file = create_test_data_file(
            cls.test_dir, [{"id": f"page_{n}", "image": "/media/page.png"} for n in (1, 2)])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            # A name of its own: the generated page template is a file named
            # after the task, and parallel workers with the default name
            # overwrote each other's.
            annotation_task_name="test_parent_shape_ui",
            item_properties={"id_key": "id", "text_key": "image"},
            user_config={"allow_all_users": True, "users": []},
            additional_config={"media_directory": "media"})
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
        cls.driver.find_element(By.NAME, "email").send_keys("parent_shape_user")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(lambda d: d.execute_script(
            "const c = document.querySelector('.image-annotation-container');"
            "return !!(c && c.annotationManager && c.annotationManager.image);"))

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

    # ------------------------------------------------------------------ helpers
    def _wait(self, condition, message, timeout=10):
        WebDriverWait(self.driver, timeout).until(lambda d: condition(), message=message)

    def _instance(self):
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id'); return e ? e.value : null;")

    def _point(self, fx, fy):
        """Offset from the upper canvas's centre to a point at (fx, fy) of the image (0..1)."""
        return self.driver.execute_script("""
            const m = document.querySelector('.image-annotation-container').annotationManager;
            const img = m.image, vt = m.canvas.viewportTransform;
            const el = m.canvas.upperCanvasEl.getBoundingClientRect();
            const p = fabric.util.transformPoint({x: img.left + img.width * img.scaleX * arguments[0],
                                                  y: img.top + img.height * img.scaleY * arguments[1]}, vt);
            return [Math.round(p.x - el.width / 2), Math.round(p.y - el.height / 2)];
        """, fx, fy)

    def _label(self, name):
        self.driver.find_element(
            By.CSS_SELECTOR, f".image-annotation-container .label-btn[data-label='{name}']").click()

    def _drag(self, start, end):
        upper = self.driver.find_element(By.CSS_SELECTOR, ".upper-canvas")
        x0, y0 = self._point(*start)
        x1, y1 = self._point(*end)
        (ActionChains(self.driver).move_to_element_with_offset(upper, x0, y0).click_and_hold()
            .move_to_element_with_offset(upper, (x0 + x1) // 2, (y0 + y1) // 2)
            .move_to_element_with_offset(upper, x1, y1).release().perform())
        time.sleep(0.4)

    def _click_at(self, fx, fy):
        upper = self.driver.find_element(By.CSS_SELECTOR, ".upper-canvas")
        ActionChains(self.driver).move_to_element_with_offset(upper, *self._point(fx, fy)).click().perform()
        time.sleep(0.3)

    def _shapes(self):
        return self.driver.execute_script("""
            const m = document.querySelector('.image-annotation-container').annotationManager;
            return m.canvas.getObjects().filter(o => o.annotationData).map(o => ({
                id: o.annotationData.id, label: o.annotationData.label,
                attributes: o.annotationData.attributes || {}}));""")

    def _reason(self):
        return self.driver.execute_script(
            "const f = document.querySelector('form.image-annotation');"
            "return f.getAttribute('data-incomplete-reason') || '';")

    def _stored(self, instance_id):
        raw = self.driver.execute_async_script(
            "const done = arguments[arguments.length - 1];"
            "fetch('/get_annotations?instance_id=' + encodeURIComponent(arguments[0]))"
            ".then(r => r.json()).then(done).catch(e => done({error: String(e)}));", instance_id)
        value = ((raw.get("label_values") or {}).get("layout") or {}).get("_data")
        return json.loads(value) if value else []

    # -------------------------------------------------------------------- tests
    def test_steps_name_their_question_and_are_checked(self):
        self._wait(lambda: self._instance() == "page_1", "not on page_1")
        self._label("question")
        self._drag((0.05, 0.05), (0.60, 0.60))
        self._label("step")
        self._drag((0.10, 0.10), (0.30, 0.25))
        shapes = self._shapes()
        self.assertEqual([s["label"] for s in shapes], ["question", "step"],
                         "the step could not be drawn inside the question")
        self.assertIn("1 object still needs required attributes", self._reason())

        # The panel lists the question as a possible parent.
        select = Select(self.driver.find_element(By.CSS_SELECTOR, ".object-attribute-panel select"))
        self.assertEqual([o.text for o in select.options], ["—", "question 1"])
        select.select_by_visible_text("question 1")
        self._wait(lambda: self._shapes()[1]["attributes"].get("parent") == self._shapes()[0]["id"],
                   "choosing the parent did not set it")
        self.assertEqual(self._shapes()[1]["attributes"]["parent_order"], 1)
        self._wait(lambda: self._reason() == "", "a complete step still blocks the item")

        # A second step, outside the question, picked on the image.
        self._drag((0.70, 0.70), (0.90, 0.90))
        self.driver.find_element(By.CSS_SELECTOR, ".object-attribute-panel .attribute-pick-btn").click()
        self._click_at(0.45, 0.45)   # inside the question, outside the first step
        self._wait(lambda: self._shapes()[2]["attributes"].get("parent") == self._shapes()[0]["id"],
                   "picking the question on the image did not set the parent")
        self.assertEqual(self._shapes()[2]["attributes"]["parent_order"], 2)
        self._wait(lambda: "outside its parent" in self._reason(),
                   "a step outside its question was not flagged")
        self.assertIn("is not inside question 1",
                      self.driver.find_element(By.CSS_SELECTOR, ".object-attribute-panel").text)

        # Two steps numbered 1 and 1 are flagged too.
        order = self.driver.find_element(By.CSS_SELECTOR, ".object-attribute-panel .attribute-order")
        order.click()
        order.send_keys(Keys.BACKSPACE, Keys.BACKSPACE, "1", Keys.TAB)
        self._wait(lambda: "numbered 1, 2, 3" in self._reason(), "a repeated order was not flagged")

        # Next refuses while the item is flagged.
        next_btn = self.driver.find_element(By.ID, "next-btn")
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", next_btn)
        next_btn.click()
        time.sleep(1)
        self.assertEqual(self._instance(), "page_1")

        # Delete the stray step: the rest is complete and saves.
        self.driver.execute_script("""
            const m = document.querySelector('.image-annotation-container').annotationManager;
            const o = m.canvas.getObjects().filter(x => x.annotationData)[2];
            m.canvas.setActiveObject(o); m.canvas.requestRenderAll();""")
        self.driver.find_element(By.CSS_SELECTOR, ".image-annotation-container .delete-btn").click()
        self._wait(lambda: self._reason() == "", "deleting the stray step left the item flagged")
        self._wait(lambda: len(self._stored("page_1")) == 2, "the shapes were not saved")
        stored = {s["label"]: s for s in self._stored("page_1")}
        self.assertEqual(stored["step"]["attributes"],
                         {"parent": stored["question"]["id"], "parent_order": 1})

        # Away and back: the step still names its question in the panel.
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})",
                                   self.driver.find_element(By.ID, "next-btn"))
        self.driver.find_element(By.ID, "next-btn").click()
        self._wait(lambda: self._instance() == "page_2", "Next did not move")
        self.driver.find_element(By.ID, "prev-btn").click()
        self._wait(lambda: self._instance() == "page_1", "Prev did not move")
        WebDriverWait(self.driver, 15).until(lambda d: d.execute_script(
            "const c = document.querySelector('.image-annotation-container');"
            "return !!(c && c.annotationManager && c.annotationManager.image"
            " && c.annotationManager.canvas.getObjects().filter(o => o.annotationData).length === 2);"))
        self.driver.find_element(By.CSS_SELECTOR, ".label-btn[data-label='question']").click()
        self._click_at(0.20, 0.17)   # the step
        select = Select(self.driver.find_element(By.CSS_SELECTOR, ".object-attribute-panel select"))
        self.assertEqual(select.first_selected_option.text, "question 1")


if __name__ == "__main__":
    unittest.main()
