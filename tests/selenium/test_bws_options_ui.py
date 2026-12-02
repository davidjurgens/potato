"""
BWS over each item's own options, in a browser.

Image options render as images, an item with fewer options than tuple_size
shows only the tiles it has, the item's own text stays on screen, and the
choice survives navigating away and back.
"""

import base64
import unittest
import zlib
import struct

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


def _png(rgb):
    """A 4x4 PNG of one colour, as a data: URL."""
    raw = b"".join(b"\x00" + bytes(rgb) * 4 for _ in range(4))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(png).decode()


class TestBwsOptionsUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("bws_options_ui")
        schemes = [{"annotation_type": "bws", "name": "pick", "description": "Best and worst",
                    "options_field": "options", "tuple_size": 4}]
        port = find_free_port(preferred_port=9393)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "v1", "text": "Which rendering is most faithful to the prompt?",
             "options": [{"id": "m1", "image": _png((200, 30, 30)), "text": "Model 1"},
                         {"id": "m2", "image": _png((30, 200, 30)), "text": "Model 2"},
                         {"id": "m3", "image": _png((30, 30, 200)), "text": "Model 3"}]},
            {"id": "v2", "text": "Second prompt.",
             "options": ["one", "two", "three", "four"]}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            # A name of its own: the generated page template is a file named
            # after the task, and parallel workers with the default name
            # overwrote each other's.
            annotation_task_name="test_bws_options_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []})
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
        cls.driver.find_element(By.NAME, "email").send_keys("bws_opts_user")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".bws-item")))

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

    def _instance_id(self):
        return self.driver.execute_script(
            "var e = document.getElementById('instance_id'); return e && e.value;")

    def _visible_tiles(self, role):
        return [t.get_attribute("data-value") for t in
                self.driver.find_elements(By.CSS_SELECTOR, f".bws-{role}-tile") if t.is_displayed()]

    def _click(self, css):
        el = self.driver.find_element(By.CSS_SELECTOR, css)
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", el)
        el.click()

    def _stored(self, instance_id):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": instance_id})
        return (r.json().get("label_values") or {}).get("pick", {})

    def test_image_options_and_the_tiles_an_item_has(self):
        self._wait(lambda: self._instance_id() == "v1", "not on v1")
        images = self.driver.find_elements(By.CSS_SELECTOR, ".bws-item-image")
        self.assertEqual(len(images), 3)
        self._wait(lambda: all(self.driver.execute_script(
            "return arguments[0].complete && arguments[0].naturalWidth > 0", i) for i in images),
            "an option image did not load")
        self.assertEqual([i.get_attribute("alt") for i in images], ["Model 1", "Model 2", "Model 3"])
        self.assertEqual(self._visible_tiles("best"), ["A", "B", "C"])
        self.assertEqual(self._visible_tiles("worst"), ["A", "B", "C"])
        self.assertIn("most faithful", self.driver.find_element(By.TAG_NAME, "body").text,
                      "the item's own text was hidden")

        self._click(".bws-best-tile[data-value='B']")
        self._click(".bws-worst-tile[data-value='C']")
        self._wait(lambda: self._stored("v1") == {"best": "B", "worst": "C"}, "the choice was not saved")

        self._click("#next-btn")
        self._wait(lambda: self._instance_id() == "v2", "Next did not move")
        self._wait(lambda: self._visible_tiles("best") == ["A", "B", "C", "D"],
                   "the four-option item did not show four tiles")
        self.assertEqual(self.driver.find_elements(By.CSS_SELECTOR, ".bws-item-image"), [])

        self._click("#prev-btn")
        self._wait(lambda: self._instance_id() == "v1", "Prev did not move")
        self._wait(lambda: self._visible_tiles("best") == ["A", "B", "C"], "tile D came back on v1")
        selected = [t.get_attribute("data-value") for t in
                    self.driver.find_elements(By.CSS_SELECTOR, ".bws-tile.selected")]
        self.assertEqual(sorted(selected), ["B", "C"])


if __name__ == "__main__":
    unittest.main()
