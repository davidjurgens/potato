"""
record_audio in a browser, with Chrome's fake microphone.

The annotator records a clip, it is uploaded and saved as the answer, it
plays back, it comes back after navigating away and back, and recording
again replaces it. Another annotator cannot fetch the file.
"""

import json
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


class TestRecordAudioUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("record_audio_ui")
        schemes = [{"annotation_type": "record_audio", "name": "take",
                    "description": "Say the phrase as if you were surprised",
                    "max_seconds": 10, "min_seconds": 0.5}]
        port = find_free_port(preferred_port=9397)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "phr_1", "text": "Oh, it's you."}, {"id": "phr_2", "text": "Really?"}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            # A name of its own: the generated page template is a file named
            # after the task, and parallel workers with the default name
            # overwrote each other's.
            annotation_task_name="test_record_audio_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)

        options = ChromeOptions()
        for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", "--window-size=1400,1200",
                     "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                     "--autoplay-policy=no-user-gesture-required"):
            options.add_argument(flag)
        cls.driver = webdriver.Chrome(options=options)
        cls.driver.get(f"{cls.server.base_url}/")
        WebDriverWait(cls.driver, 30).until(EC.presence_of_element_located((By.NAME, "email")))
        cls.driver.find_element(By.NAME, "email").send_keys("speaker_one")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".record-audio-start")))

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

    def _wait(self, condition, message, timeout=15):
        WebDriverWait(self.driver, timeout).until(lambda d: condition(), message=message)

    def _instance(self):
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id'); return e ? e.value : null;")

    def _session(self):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        return session

    def _stored(self, instance_id):
        r = self._session().get(f"{self.server.base_url}/get_annotations",
                                params={"instance_id": instance_id})
        value = ((r.json().get("label_values") or {}).get("take") or {}).get("recording")
        return json.loads(value) if value else None

    def _record(self, seconds=1.5):
        self.driver.find_element(By.CSS_SELECTOR, ".record-audio-start").click()
        self._wait(lambda: self.driver.find_element(By.CSS_SELECTOR, ".record-audio-stop").is_displayed(),
                   "recording did not start")
        time.sleep(seconds)
        self.driver.find_element(By.CSS_SELECTOR, ".record-audio-stop").click()

    def test_record_listen_return_and_record_again(self):
        self._wait(lambda: self._instance() == "phr_1", "not on phr_1")
        self._record()
        self._wait(lambda: self._stored("phr_1") is not None, "the recording was not saved")
        first = self._stored("phr_1")
        self.assertEqual(first["takes"], 1)
        self.assertGreater(first["duration"], 1.0)
        self.assertTrue(first["mime"].startswith("audio/"))

        audio = self.driver.find_element(By.CSS_SELECTOR, ".record-audio-playback")
        self.assertTrue(audio.is_displayed())
        self._wait(lambda: self.driver.execute_script("return arguments[0].readyState >= 1", audio),
                   "the recording did not load for playback")

        # The file is the owner's: another annotator gets 403.
        url = f"{self.server.base_url}/recordings/file/{first['file']}"
        self.assertEqual(self._session().get(url).status_code, 200)
        other = requests.Session()
        other.post(f"{self.server.base_url}/register", data={"email": "speaker_two", "pass": "pw"})
        other.post(f"{self.server.base_url}/auth", data={"email": "speaker_two", "pass": "pw"})
        self.assertEqual(other.get(url).status_code, 403)

        # Away and back: the clip is still there to play.
        self.driver.find_element(By.ID, "next-btn").click()
        self._wait(lambda: self._instance() == "phr_2", "Next did not move")
        self.assertFalse(self.driver.find_element(By.CSS_SELECTOR, ".record-audio-playback").is_displayed())
        self.driver.find_element(By.ID, "prev-btn").click()
        self._wait(lambda: self._instance() == "phr_1", "Prev did not move")
        self._wait(lambda: self.driver.find_element(By.CSS_SELECTOR, ".record-audio-playback").is_displayed(),
                   "the saved recording did not come back")
        self.assertEqual(self.driver.find_element(By.CSS_SELECTOR, ".record-audio-start").text, "Record again")

        # Record again: the answer names the new take.
        self._record()
        self._wait(lambda: (self._stored("phr_1") or {}).get("takes") == 2, "the second take was not saved")
        self.assertNotEqual(self._stored("phr_1")["file"], first["file"])


if __name__ == "__main__":
    unittest.main()
