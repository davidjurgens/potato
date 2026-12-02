"""
tap_along in a browser: key presses during playback are stored with audio time.

Beat and downbeat tapping (GlobalTap) needs a stream of timed key presses
while the clip plays. Space taps a beat and d a downbeat here; a key pressed
while nothing plays is not a tap, and the taps come back after navigation.
"""

import json
import os
import struct
import time
import unittest
import wave

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory,
)


def _wav(path, seconds=4):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", (i % 40) * 200) for i in range(8000 * seconds)))


class TestTapAlongUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("tap_along_ui")
        os.makedirs(os.path.join(cls.test_dir, "media"), exist_ok=True)
        _wav(os.path.join(cls.test_dir, "media", "song.wav"))
        schemes = [{"annotation_type": "tap_along", "name": "beats",
                    "description": "Tap the beat (space) and the downbeat (d)",
                    "source_field": "audio",
                    "tap_types": [{"name": "beat", "key": "space"}, {"name": "downbeat", "key": "d"}]}]
        port = find_free_port(preferred_port=9409)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "m1", "text": "Song 1", "audio": "/media/song.wav"},
            {"id": "m2", "text": "Song 2", "audio": "/media/song.wav"}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            annotation_task_name="test_tap_along_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []},
            additional_config={"media_directory": "media"})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)

        options = ChromeOptions()
        for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", "--window-size=1400,1200",
                     "--autoplay-policy=no-user-gesture-required"):
            options.add_argument(flag)
        cls.driver = webdriver.Chrome(options=options)
        cls.driver.get(f"{cls.server.base_url}/")
        WebDriverWait(cls.driver, 30).until(EC.presence_of_element_located((By.NAME, "email")))
        cls.driver.find_element(By.NAME, "email").send_keys("tapper")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".tap-along-play")))

    @classmethod
    def _cleanup(cls):
        if getattr(cls, "driver", None) is not None:
            cls.driver.quit()
        if getattr(cls, "server", None) is not None:
            cls.server.stop_server()
        if getattr(cls, "test_dir", None):
            cleanup_test_directory(cls.test_dir)

    def _wait(self, condition, message, timeout=15):
        WebDriverWait(self.driver, timeout).until(lambda d: condition(), message=message)

    def _instance(self):
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id'); return e ? e.value : null;")

    def _stored(self):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": "m1"})
        value = ((r.json().get("label_values") or {}).get("beats") or {}).get("taps")
        return json.loads(value) if value else None

    def _press(self, element):
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", element)
        element.click()

    def test_taps_during_playback_are_stored_with_their_times(self):
        self._wait(lambda: self._instance() == "m1", "not on m1")
        ActionChains(self.driver).send_keys(Keys.SPACE).perform()     # nothing plays: not a tap
        self._press(self.driver.find_element(By.CSS_SELECTOR, ".tap-along-play"))
        self._wait(lambda: self.driver.execute_script(
            "const a = document.querySelector('.tap-along-audio'); return !a.paused && a.currentTime > 0.3;"),
            "the audio did not play")
        for key in (Keys.SPACE, "d", Keys.SPACE):
            ActionChains(self.driver).send_keys(key).perform()
            time.sleep(0.4)
        self._wait(lambda: self.driver.execute_script(
            "return document.querySelector('.tap-along-audio').ended;"), "the clip did not end", timeout=20)

        self._wait(lambda: self._stored() is not None, "the taps were not saved")
        stored = self._stored()
        self.assertEqual([t["type"] for t in stored["taps"]], ["beat", "downbeat", "beat"])
        times = [t["t"] for t in stored["taps"]]
        self.assertEqual(times, sorted(times))
        self.assertTrue(0.3 <= times[0] < times[-1] <= 4.0, times)
        self.assertEqual(stored["plays"], 1)
        self.assertAlmostEqual(stored["duration"], 4.0, delta=0.1)
        self.assertEqual(len(self.driver.find_elements(By.CSS_SELECTOR, ".tap-along-mark")), 3)

        self._press(self.driver.find_element(By.ID, "next-btn"))
        self._wait(lambda: self._instance() == "m2", "Next did not move")
        self.assertEqual(len(self.driver.find_elements(By.CSS_SELECTOR, ".tap-along-mark")), 0)
        self._press(self.driver.find_element(By.ID, "prev-btn"))
        self._wait(lambda: self._instance() == "m1", "Prev did not move")
        self._wait(lambda: len(self.driver.find_elements(By.CSS_SELECTOR, ".tap-along-mark")) == 3,
                   "the taps did not come back")

    def test_zz_play_again_keeps_the_taps_in_time_order(self):
        """A second hearing starts from 0, so its taps come before the first
        hearing's last ones. They were appended, the save was refused as out
        of time order, and the second hearing was lost. Runs after the test
        above, on the same item and its three stored taps."""
        self._wait(lambda: self._instance() == "m1", "not on m1")
        self._wait(lambda: (self._stored() or {}).get("plays") == 1,
                   "the first hearing is not stored")
        before = self._stored()["taps"]
        self._press(self.driver.find_element(By.CSS_SELECTOR, ".tap-along-play"))
        self._wait(lambda: self.driver.execute_script(
            "const a = document.querySelector('.tap-along-audio'); return !a.paused && a.currentTime > 0.1;"),
            "the audio did not play again")
        ActionChains(self.driver).send_keys(Keys.SPACE).perform()   # before the first hearing's last tap
        self._wait(lambda: self.driver.execute_script(
            "return document.querySelector('.tap-along-audio').ended;"), "the clip did not end", timeout=20)

        self._wait(lambda: (self._stored() or {}).get("plays") == 2,
                   "the second hearing was not saved")
        stored = self._stored()
        times = [t["t"] for t in stored["taps"]]
        self.assertEqual(len(times), len(before) + 1)
        self.assertEqual(times, sorted(times))
        self.assertLess(min(t for t in times if t not in [b["t"] for b in before]),
                        before[-1]["t"])


if __name__ == "__main__":
    unittest.main()
