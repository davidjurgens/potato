"""
tiered_annotation: tiers whose annotations are typed text (value_type: text).

Sign-language corpora gloss each sign and write it in HamNoSys: free text, or
a value from a large lexicon. A tier took labels only. With value_type: text,
a selected annotation gets a value box with the tier's suggestions, the
timeline and list show the value, and it comes back after navigation.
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


def _wav(path, seconds=3):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", (i % 40) * 200) for i in range(8000 * seconds)))


class TestTierTextValues(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("tier_text_values")
        os.makedirs(os.path.join(cls.test_dir, "media"), exist_ok=True)
        _wav(os.path.join(cls.test_dir, "media", "clip.wav"))
        schemes = [{
            "annotation_type": "tiered_annotation", "name": "signs",
            "description": "Gloss each sign", "source_field": "audio", "media_type": "audio",
            "tiers": [
                {"name": "gloss", "value_type": "text",
                 "suggestions": ["HOUSE", "GO", "WHERE"], "suggestions_only": True},
                {"name": "hamnosys", "value_type": "text", "tier_type": "dependent",
                 "parent_tier": "gloss", "constraint_type": "symbolic_association"},
            ],
        }]
        port = find_free_port(preferred_port=9407)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "s1", "text": "Clip 1", "audio": "/media/clip.wav"},
            {"id": "s2", "text": "Clip 2", "audio": "/media/clip.wav"}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            annotation_task_name="test_tier_text_values",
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
        cls.driver.find_element(By.NAME, "email").send_keys("gloss_user")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.ID, "value-input-signs")))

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
            "const m = (document.getElementById('signs') || {})._tieredManager;"
            + script)

    def _stored(self):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": "s1"})
        value = ((r.json().get("label_values") or {}).get("signs") or {}).get("_data")
        return json.loads(value) if value else None

    def _press(self, element_id):
        button = self.driver.find_element(By.ID, element_id)
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", button)
        button.click()

    def _type(self, text):
        box = self.driver.find_element(By.ID, "value-input-signs")
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", box)
        box.click()
        box.send_keys(Keys.END, Keys.BACKSPACE * 20, text, Keys.ENTER)

    def test_a_typed_gloss_is_stored_shown_and_restored(self):
        self._wait(lambda: self._instance() == "s1", "not on s1")
        self._wait(lambda: self._manager("return !!(m && m.mediaElement && m.mediaElement.duration > 0);"),
                   "the tiered manager or its audio did not load")
        box = self.driver.find_element(By.ID, "value-input-signs")
        self.assertFalse(box.get_attribute("disabled") is None, "the box is enabled with nothing selected")
        self.assertEqual([o.get_attribute("value") for o in
                          self.driver.find_elements(By.CSS_SELECTOR, "#value-options-signs option")],
                         ["HOUSE", "GO", "WHERE"])

        self._manager("m.createAnnotation('gloss', 0.5, 1.2, 'gloss');")
        self._wait(lambda: box.get_attribute("disabled") is None, "the new annotation was not selected")

        self._type("TREE")       # not in the lexicon, suggestions_only
        self.assertIn("not in the gloss list", self.driver.find_element(
            By.CSS_SELECTOR, "#value-signs .tier-value-message").text)
        self._type("HOUSE")
        self._wait(lambda: ((self._stored() or {}).get("annotations", {}).get("gloss") or [{}])[0].get("value")
                   == "HOUSE", "the gloss was not saved")
        self.assertIn("HOUSE", self.driver.find_element(By.ID, "annotation-list-signs").get_attribute("textContent"))

        self._press("next-btn")
        self._wait(lambda: self._instance() == "s2", "Next did not move")
        self._press("prev-btn")
        self._wait(lambda: self._instance() == "s1", "Prev did not move")
        self._wait(lambda: "HOUSE" in (self.driver.find_element(By.ID, "annotation-list-signs").get_attribute("textContent") or ""),
                   "the gloss did not come back in the list")

    def test_a_symbolic_association_child_shares_its_parents_span(self):
        """ELAN's Symbolic_Association: one child per parent, on the parent's
        time span, which it keeps when the parent moves."""
        self._wait(lambda: self._manager("return !!(m && m.mediaElement && m.mediaElement.duration > 0);"),
                   "the tiered manager or its audio did not load")
        self._manager("m.createAnnotation('gloss', 1.5, 2.5, 'gloss');")
        child = self._manager("const c = m.createAnnotation('hamnosys', 1.8, 2.0, 'hamnosys');"
                              "return c && [c.start_time, c.end_time];")
        self.assertEqual(child, [1500, 2500])
        # _showError alerts; keep the message instead of blocking the driver.
        refused = self._manager("let said = null; const show = m._showError;"
                                "m._showError = (e) => { said = e; };"
                                "const second = m.createAnnotation('hamnosys', 1.6, 1.7, 'hamnosys');"
                                "m._showError = show; return [second, said];")
        self.assertIsNone(refused[0], "a second child on one parent was allowed")
        self.assertIn("already has a 'hamnosys' annotation", refused[1])
        self._manager("const p = m.annotations.gloss.find(a => a.start_time === 1500);"
                      "p.start_time = 1400; p.end_time = 2600; m._saveData();")
        self._wait(lambda: any(
            a.get("start_time") == 1400 and a.get("end_time") == 2600
            for a in ((self._stored() or {}).get("annotations") or {}).get("hamnosys", [])),
            "the child did not follow its parent")
        # Leave the item as it was for the other test: deleting the parent
        # deletes its child.
        self._manager("const p = m.annotations.gloss.find(a => a.start_time === 1400);"
                      "m.deleteAnnotation(p.id); m._saveData();")
        self._wait(lambda: not any(((self._stored() or {}).get("annotations") or {}).values()),
                   "the annotations were not removed")


if __name__ == "__main__":
    unittest.main()
