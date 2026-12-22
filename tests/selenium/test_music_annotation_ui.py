"""
tiered_annotation music tiers in the browser: tapping beats with a key, moving
a beat tier, refusing a chord that is not in Harte syntax, a model's answer
pre-filled for correction, and all of it coming back after navigation.
"""

import json
import os
import struct
import unittest
import wave

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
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


MODEL = {"annotations": {
    "beats": [{"id": f"m{i}", "tier": "beats", "start_time": t, "end_time": t,
               "label": "downbeat" if i == 0 else "beat", "value": ""}
              for i, t in enumerate((530, 1030, 1530))],
    "chords": [{"id": "c0", "tier": "chords", "start_time": 0, "end_time": 2000,
                "label": "chords", "value": "C:maj"},
               # Not Harte syntax: it used to make every save of the item fail.
               {"id": "c1", "tier": "chords", "start_time": 2000, "end_time": 4000,
                "label": "chords", "value": "Cmaj7"}],
}}


class TestMusicAnnotation(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("music_annotation_ui")
        os.makedirs(os.path.join(cls.test_dir, "media"), exist_ok=True)
        _wav(os.path.join(cls.test_dir, "media", "song.wav"))
        schemes = [{
            "annotation_type": "tiered_annotation", "name": "music",
            "description": "Beats and chords", "source_field": "audio", "media_type": "audio",
            "tiers": [{"name": "beats", "music_role": "beat"},
                      {"name": "chords", "music_role": "chord"}],
        }]
        port = find_free_port(preferred_port=9411)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "s1", "text": "Song 1", "audio": "/media/song.wav",
             "predictions": {"music": MODEL}},
            {"id": "s2", "text": "Song 2", "audio": "/media/song.wav"}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            annotation_task_name="test_music_annotation",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []},
            additional_config={"media_directory": "media",
                               "pre_annotation": {"enabled": True, "field": "predictions",
                                                  "allow_modification": True}})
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
        cls.driver.find_element(By.NAME, "email").send_keys("music_user")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.ID, "shift-music")))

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

    def _manager(self, script):
        return self.driver.execute_script(
            "const m = (document.getElementById('music') || {})._tieredManager;" + script)

    def _stored(self, instance="s1"):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": instance})
        value = ((r.json().get("label_values") or {}).get("music") or {}).get("_data")
        return json.loads(value) if value else None

    def _stored_beats(self):
        return sorted(a["start_time"] for a in ((self._stored() or {}).get("annotations") or {})
                      .get("beats", []))

    def _press(self, element):
        if isinstance(element, str):
            element = self.driver.find_element(By.ID, element)
        self.driver.execute_script(
            "arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", element)
        element.click()

    def test_tap_shift_chord_and_restore(self):
        self._wait(lambda: self._instance() == "s1", "not on s1")
        self._wait(lambda: self._manager("return !!(m && m.mediaElement && m.mediaElement.duration > 0);"),
                   "the tiered manager or its audio did not load")
        # The model's answer is on the page to correct.
        self.assertEqual(self._manager("return m.annotations.beats.map(a => a.start_time).sort((a,b)=>a-b);"),
                         [530, 1030, 1530])

        # A key press places a beat at the playhead.
        self._manager("m.mediaElement.currentTime = 2.03;")
        timeline = self.driver.find_element(By.ID, "music")
        self.driver.execute_script("arguments[0].focus({preventScroll: true})", timeline)
        timeline.send_keys("b")
        self._wait(lambda: self._stored_beats() == [530, 1030, 1530, 2030],
                   "the tapped beat was not saved")

        # The tapped beats are 30 ms late: three presses of -10 ms line them up.
        shift = self.driver.find_element(By.CSS_SELECTOR, "#shift-music [data-shift-ms='-10']")
        self.assertTrue(shift.is_displayed(), "the shift buttons are hidden on a beat tier")
        for _ in range(3):
            self._press(shift)
        self._wait(lambda: self._stored_beats() == [500, 1000, 1500, 2000],
                   "the shifted beats were not saved")

        # A chord that is not in Harte syntax is refused; a valid one is kept.
        select = self.driver.find_element(By.ID, "tier-select-music")
        self._press(select)
        select.find_element(By.CSS_SELECTOR, "option[value='chords']").click()
        self.assertFalse(self.driver.find_element(By.ID, "shift-music").is_displayed(),
                         "the shift buttons show on an interval tier")
        self._manager("m.selectAnnotation(m.annotations.chords.find(a => a.start_time === 0).id);")
        box = self.driver.find_element(By.ID, "value-input-music")
        self._press(box)
        box.send_keys(Keys.END, Keys.BACKSPACE * 10, "H7", Keys.ENTER)
        self.assertIn("Harte syntax", self.driver.find_element(
            By.CSS_SELECTOR, "#value-music .tier-value-message").text)
        self._press(box)
        box.send_keys(Keys.END, Keys.BACKSPACE * 10, "A:min7", Keys.ENTER)
        self._wait(lambda: sorted(a["value"] for a in (self._stored() or {}).get("annotations", {})
                                  .get("chords", [])) == ["", "A:min7"],
                   "the corrected chord was not saved (the bad predicted one emptied)")

        # Away and back: the corrections are what comes back, not the model's.
        self._press("next-btn")
        self._wait(lambda: self._instance() == "s2", "Next did not move")
        self._press("prev-btn")
        self._wait(lambda: self._instance() == "s1", "Prev did not move")
        self._wait(lambda: self._manager(
            "return m && m.annotations.beats.map(a => a.start_time).sort((a,b)=>a-b).join(',');")
            == "500,1000,1500,2000", "the shifted beats did not come back")
        self.assertIn("A:min7", self.driver.find_element(
            By.ID, "annotation-list-music").get_attribute("textContent"))

    def test_the_server_refuses_a_bad_chord(self):
        """A chord the page would refuse is refused by the server too, so a
        script or an old page cannot store one."""
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        bad = {"annotations": {"chords": [{"tier": "chords", "start_time": 0, "end_time": 1000,
                                           "label": "chords", "value": "H7"}]}}
        r = session.post(f"{self.server.base_url}/updateinstance", json={
            "instance_id": "s2", "annotations": {"music:::_data": json.dumps(bad)}})
        self.assertGreaterEqual(r.status_code, 400, r.text)
        self.assertIsNone(self._stored("s2"))


if __name__ == "__main__":
    unittest.main()
