"""
click_reveal in a browser: a blurred image, clicks reveal sharp circles.

Each click draws the sharp image inside a circle on the canvas over the
blurred one and is stored with its position and time; clicks past max_clicks
do nothing; the revealed circles come back after navigating away and back.
"""

import json
import os
import shutil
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

IMAGE = os.path.join(os.path.dirname(__file__), "..", "data", "test_image_400x300.png")


class TestClickRevealUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("click_reveal_ui")
        media = os.path.join(cls.test_dir, "media")
        os.makedirs(media, exist_ok=True)
        shutil.copy(IMAGE, os.path.join(media, "scene.png"))
        schemes = [{"annotation_type": "click_reveal", "name": "attention",
                    "description": "Click where you want to look", "source_field": "image",
                    "max_clicks": 3, "radius": 0.08}]
        port = find_free_port(preferred_port=9401)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "s1", "text": "Scene 1", "image": "/media/scene.png"},
            {"id": "s2", "text": "Scene 2", "image": "/media/scene.png"}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            # A name of its own: the generated page template is a file named
            # after the task, and parallel workers with the default name
            # overwrote each other's.
            annotation_task_name="test_click_reveal_ui",
            item_properties={"id_key": "id", "text_key": "text"},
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
        cls.driver.find_element(By.NAME, "email").send_keys("viewer_one")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".click-reveal-stage")))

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

    def _instance(self):
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id'); return e ? e.value : null;")

    def _loaded(self):
        return self.driver.execute_script(
            "const i = document.querySelector('.click-reveal-blurred');"
            "return !!(i && i.complete && i.naturalWidth > 0);")

    def _click(self, fx, fy):
        image = self.driver.find_element(By.CSS_SELECTOR, ".click-reveal-blurred")
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", image)
        w, h = image.size["width"], image.size["height"]
        ActionChains(self.driver).move_to_element_with_offset(
            image, int(w * (fx - 0.5)), int(h * (fy - 0.5))).click().perform()
        time.sleep(0.2)

    def _painted_at(self, fx, fy):
        """Alpha of the reveal canvas at a point of the image (0 = still blurred)."""
        return self.driver.execute_script("""
            const c = document.querySelector('.click-reveal-canvas');
            const x = Math.floor(c.width * arguments[0]), y = Math.floor(c.height * arguments[1]);
            return c.getContext('2d').getImageData(x, y, 1, 1).data[3];""", fx, fy)

    def _stored(self, instance_id):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": instance_id})
        value = ((r.json().get("label_values") or {}).get("attention") or {}).get("clicks")
        return json.loads(value) if value else None

    def test_clicks_reveal_and_are_stored_with_their_times(self):
        self._wait(lambda: self._instance() == "s1" and self._loaded(), "the image did not load")
        self.assertEqual(self._painted_at(0.25, 0.25), 0)
        self._click(0.25, 0.25)
        self.assertGreater(self._painted_at(0.25, 0.25), 0, "the click revealed nothing")
        self.assertEqual(self._painted_at(0.75, 0.75), 0, "more than the circle was revealed")
        self._click(0.75, 0.75)
        self._click(0.5, 0.5)
        self._click(0.1, 0.9)        # past max_clicks: ignored
        self.assertEqual(self._painted_at(0.1, 0.9), 0)
        self.assertIn("All 3 clicks used", self.driver.find_element(By.CSS_SELECTOR, ".click-reveal-status").text)

        self._wait(lambda: self._stored("s1") and len(self._stored("s1")["clicks"]) == 3,
                   "the clicks were not saved")
        stored = self._stored("s1")
        self.assertEqual((stored["width"], stored["height"]), (400, 300))
        [first, second, third] = stored["clicks"]
        self.assertAlmostEqual(first["x"], 0.25, delta=0.02)
        self.assertAlmostEqual(first["y"], 0.25, delta=0.02)
        self.assertLessEqual(first["t"], second["t"])
        self.assertLessEqual(second["t"], third["t"])

        self.driver.find_element(By.ID, "next-btn").click()
        self._wait(lambda: self._instance() == "s2" and self._loaded(), "Next did not move")
        self.assertEqual(self._painted_at(0.25, 0.25), 0, "the next item came up revealed")
        self.driver.find_element(By.ID, "prev-btn").click()
        self._wait(lambda: self._instance() == "s1" and self._loaded(), "Prev did not move")
        self._wait(lambda: self._painted_at(0.25, 0.25) > 0, "the reveals did not come back")
        self.assertGreater(self._painted_at(0.75, 0.75), 0)


if __name__ == "__main__":
    unittest.main()
