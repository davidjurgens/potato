"""
Media annotation widgets load a bare file name from ``media_directory``.

An item whose text (or ``source_field`` value) was ``clip.webm`` made the
browser request ``/clip.webm`` -- the name resolved against the page -- and the
player stayed empty, while the same name in an ``instance_display`` video
field played. Each class starts a server whose items name their media with a
bare file name, opens the page in Chrome, and checks the browser fetched
``/media/<name>`` and never ``/<name>``, and that the media element loaded.

Run one class at a time: FlaskTestServer is in-process.
"""

import os
import shutil
import time
import unittest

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

DATA = os.path.join(os.path.dirname(__file__), "..", "data")

FETCHED = """
return performance.getEntriesByType('resource').map(function (e) {
    return new URL(e.name).pathname;
});
"""


class _BareMediaPage(unittest.TestCase):
    NAME = None
    PORT = None
    SCHEME = None
    ITEMS = None
    #: media/<name> -> file under tests/data
    MEDIA = {}
    TEXT_KEY = "text"

    @classmethod
    def setUpClass(cls):
        cls.test_dir = create_test_directory(cls.NAME)
        os.makedirs(os.path.join(cls.test_dir, "media"), exist_ok=True)
        for name, source in cls.MEDIA.items():
            shutil.copy(os.path.join(DATA, source),
                        os.path.join(cls.test_dir, "media", name))
        data_file = create_test_data_file(cls.test_dir, cls.ITEMS)
        port = find_free_port(preferred_port=cls.PORT)
        config_file = create_test_config(
            cls.test_dir, [cls.SCHEME], data_files=[data_file], port=port,
            require_password=False,
            item_properties={"id_key": "id", "text_key": cls.TEXT_KEY})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)

        options = ChromeOptions()
        for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", "--window-size=1400,1200",
                     "--autoplay-policy=no-user-gesture-required"):
            options.add_argument(flag)
        cls.driver = webdriver.Chrome(options=options)
        cls.wait = WebDriverWait(cls.driver, 20)
        cls.driver.get(f"{cls.server.base_url}/")
        cls.wait.until(EC.presence_of_element_located((By.ID, "login-email")))
        cls.driver.find_element(By.ID, "login-email").send_keys(cls.NAME + "_user")
        cls.driver.find_element(By.CSS_SELECTOR, "#login-content form").submit()
        cls.wait.until(EC.presence_of_element_located((By.ID, "instance_id")))

    @classmethod
    def tearDownClass(cls):
        cls.driver.quit()
        cls.server.stop_server()
        os.chdir(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
        cleanup_test_directory(cls.test_dir)

    def js(self, script, *args):
        return self.driver.execute_script(script, *args)

    def wait_for_fetch(self, name, timeout=15):
        """Paths the page fetched once /media/<name> shows up among them."""
        deadline = time.time() + timeout
        fetched = []
        while time.time() < deadline:
            fetched = self.js(FETCHED)
            if "/media/" + name in fetched:
                return fetched
            time.sleep(0.25)
        self.fail(f"/media/{name} was never requested; fetched: {fetched}")

    def assert_loaded_from_media(self, name):
        fetched = self.wait_for_fetch(name)
        self.assertNotIn("/" + name, fetched,
                         "the bare name was also requested against the page")

    def wait_ready(self, selector):
        self.wait.until(lambda d: d.execute_script(
            "var el = document.querySelector(arguments[0]);"
            "return el && el.readyState >= 1;", selector))
        return self.js("return new URL(document.querySelector(arguments[0])"
                       ".currentSrc).pathname;", selector)

    def go_next(self):
        old = self.js("return document.getElementById('instance_id').value;")
        self.js("document.getElementById('next-btn').click();")
        self.wait.until(lambda d: d.execute_script(
            "var el = document.getElementById('instance_id');"
            "return el && el.value !== arguments[0];", old))


class TestVideoItemText(_BareMediaPage):
    """`text_key` holds the bare name; Next loads the next item's file."""
    NAME = "bare_media_video_text"
    PORT = 9881
    SCHEME = {"annotation_type": "video_annotation", "name": "segments",
              "description": "Mark segments", "mode": "segment",
              "labels": [{"name": "Action"}]}
    ITEMS = [{"id": "v1", "text": "clip.webm"}, {"id": "v2", "text": "second.webm"}]
    MEDIA = {"clip.webm": "test_video_6s.webm", "second.webm": "test_video_6s.webm"}

    def test_bare_name_plays_from_media_and_next_item_follows(self):
        self.assert_loaded_from_media("clip.webm")
        self.assertEqual(self.wait_ready("#video-segments"), "/media/clip.webm")
        self.go_next()
        self.assert_loaded_from_media("second.webm")
        self.assertEqual(self.wait_ready("#video-segments"), "/media/second.webm")


class TestVideoSourceField(_BareMediaPage):
    """`source_field` holds the bare name and the item text is a prompt."""
    NAME = "bare_media_video_field"
    PORT = 9882
    SCHEME = {"annotation_type": "video_annotation", "name": "segments",
              "description": "Mark segments", "mode": "segment",
              "source_field": "video", "labels": [{"name": "Action"}]}
    ITEMS = [{"id": "v1", "text": "Mark every time the ball is thrown.",
              "video": "clip.webm"}]
    MEDIA = {"clip.webm": "test_video_6s.webm"}

    def test_source_field_name_plays_from_media(self):
        self.assert_loaded_from_media("clip.webm")
        self.assertEqual(self.wait_ready("#video-segments"), "/media/clip.webm")
        # The prompt is still shown above the player.
        self.assertIn("ball is thrown",
                      self.driver.find_element(By.ID, "instance-text").text)


class TestAudioItemText(_BareMediaPage):
    NAME = "bare_media_audio_text"
    PORT = 9883
    SCHEME = {"annotation_type": "audio_annotation", "name": "segments",
              "description": "Mark segments", "mode": "label",
              "labels": [{"name": "Speech"}]}
    ITEMS = [{"id": "a1", "text": "call.wav"}]
    MEDIA = {"call.wav": "test_audio_short.wav"}

    def test_bare_name_plays_from_media(self):
        self.assert_loaded_from_media("call.wav")
        self.assertEqual(self.wait_ready("#audio-segments"), "/media/call.wav")


class TestImageItemText(_BareMediaPage):
    NAME = "bare_media_image_text"
    PORT = 9884
    SCHEME = {"annotation_type": "image_annotation", "name": "boxes",
              "description": "Box the objects", "tools": ["bbox"],
              "labels": [{"name": "Object"}]}
    ITEMS = [{"id": "i1", "text": "shelf.png"}]
    MEDIA = {"shelf.png": "test_image_400x300.png"}

    def test_bare_name_draws_from_media(self):
        self.assert_loaded_from_media("shelf.png")


class TestTieredSourceField(_BareMediaPage):
    """Tiered annotation rejected a bare name outright as a bad URL scheme."""
    NAME = "bare_media_tiered"
    PORT = 9885
    SCHEME = {"annotation_type": "tiered_annotation", "name": "tiers",
              "description": "Tiers", "source_field": "audio_url",
              "media_type": "audio",
              "tiers": [{"name": "utterance", "tier_type": "independent",
                         "labels": [{"name": "Speaker_A", "color": "#4ECDC4"}]}]}
    ITEMS = [{"id": "t1", "text": "Session one", "audio_url": "session.wav"}]
    MEDIA = {"session.wav": "test_audio_short.wav"}

    def test_bare_name_plays_from_media(self):
        self.assert_loaded_from_media("session.wav")
        self.assertEqual(self.wait_ready("#media-tiers"), "/media/session.wav")


class TestSpectrogramSourceField(_BareMediaPage):
    """The spectrogram fetches the file itself to decode it."""
    NAME = "bare_media_spectrogram"
    PORT = 9886
    SCHEME = {"annotation_type": "spectrogram_annotation", "name": "calls",
              "description": "Box the calls", "source_field": "audio",
              "labels": [{"name": "Call"}]}
    ITEMS = [{"id": "s1", "text": "Recording one", "audio": "call.wav"}]
    MEDIA = {"call.wav": "test_audio_short.wav"}

    def test_bare_name_is_fetched_from_media(self):
        self.assert_loaded_from_media("call.wav")


if __name__ == "__main__":
    unittest.main()
