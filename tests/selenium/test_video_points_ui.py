"""
Points on video frames, and the audio-description fit check, in a real browser.

Each class starts its own server and Chrome:

* ``TestFramePoints``: ``point_marks: true`` in frame mode. Real clicks on the
  video place two points on one frame; Next then Previous brings them back,
  drawn in the label's colour; stepping past ``point_fade_frames`` hides them;
  clicking one and pressing Delete removes it on the server.
* ``TestTrackPoints``: a point track (``tracking_options.tools: [bbox, point]``).
  Two clicked keyframes, the interpolated point drawn between them after a
  frame step, and the track back after Next/Previous.
* ``TestDescriptionFit``: the speech lane and ``description_fit`` with
  ``block_on_overflow``. A double-click in a gap between speech makes a
  segment over it; a description too long for it is flagged and blocks the
  item, and a short one clears the flag.

Run one class at a time: FlaskTestServer is in-process.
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
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory,
)

VIDEO = os.path.join(os.path.dirname(__file__), "..", "data", "test_video_6s.webm")

MANAGER = "document.querySelector('.video-annotation-container').videoAnnotationManager"


class _VideoPage(unittest.TestCase):
    SCHEME = None
    ITEMS = None
    NAME = "video_points"
    PORT = 9871

    @classmethod
    def setUpClass(cls):
        cls.test_dir = create_test_directory(cls.NAME)
        os.makedirs(os.path.join(cls.test_dir, "media"), exist_ok=True)
        shutil.copy(VIDEO, os.path.join(cls.test_dir, "media", "clip.webm"))
        data_file = create_test_data_file(cls.test_dir, cls.ITEMS)
        port = find_free_port(preferred_port=cls.PORT)
        config_file = create_test_config(
            cls.test_dir, [cls.SCHEME], data_files=[data_file], port=port,
            require_password=False, item_properties={"id_key": "id", "text_key": "text"})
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

    # -- helpers ------------------------------------------------------------

    def js(self, script, *args):
        return self.driver.execute_script(script, *args)

    def stored(self, instance_id):
        cookies = {c["name"]: c["value"] for c in self.driver.get_cookies()}
        data = requests.get(f"{self.server.base_url}/get_annotations",
                            params={"instance_id": instance_id}, cookies=cookies).json()
        blob = (data.get("label_values", {}).get(self.SCHEME["name"]) or {}).get("_data")
        return json.loads(blob) if blob else {}

    def center(self, element):
        self.js("arguments[0].scrollIntoView({block: 'center'});", element)
        time.sleep(0.3)
        return element

    def instance(self):
        return self.driver.find_element(By.ID, "instance_id").get_attribute("value")

    def nav(self, button_id):
        old = self.driver.find_element(By.ID, "instance_id")
        self.center(self.driver.find_element(By.ID, button_id)).click()
        self.wait.until(EC.staleness_of(old))
        self.wait.until(EC.presence_of_element_located((By.ID, "instance_id")))

    def ready(self):
        self.wait.until(lambda d: d.execute_script(
            f"var m = {MANAGER}; var v = document.querySelector('.video-annotation-container video');"
            "var c = document.querySelector('.tracking-overlay');"
            "return !!(m && v && v.videoWidth > 0 && c && c.width > 0 && m._annotationsLoaded);"))

    def frame(self):
        return self.js(f"return {MANAGER}.getCurrentFrame();")

    def step(self, n):
        action = "frame-forward" if n > 0 else "frame-back"
        button = self.center(self.driver.find_element(
            By.CSS_SELECTOR, f'[data-action="{action}"]'))
        target = self.frame() + n
        for _ in range(abs(n)):
            button.click()
            time.sleep(0.1)
        self.wait.until(lambda d: self.frame() == target)
        time.sleep(0.4)   # timeupdate and seeked have redrawn the overlay

    def canvas(self):
        return self.center(self.driver.find_element(By.CSS_SELECTOR, ".tracking-overlay"))

    def click_canvas(self, dx, dy):
        ActionChains(self.driver).move_to_element_with_offset(
            self.canvas(), dx, dy).click().perform()

    def expected_norm(self, dx, dy):
        """Where a click (dx, dy) from the canvas centre lands, as fractions of the picture."""
        return self.js("""
            var c = document.querySelector('.tracking-overlay');
            var v = document.querySelector('.video-annotation-container video');
            var r = c.getBoundingClientRect();
            var x = (r.width / 2 + arguments[0]) * c.width / r.width;
            var y = (r.height / 2 + arguments[1]) * c.height / r.height;
            var k = TrackingUIManager.prototype.videoContentRect.call({canvas: c, video: v});
            return [(x - k.left) / k.width, (y - k.top) / k.height];
        """, dx, dy)

    def pixels(self, x_norm, y_norm, half=0):
        """RGBA of the overlay at a picture position: one pixel, or a square."""
        return self.js("""
            var c = document.querySelector('.tracking-overlay');
            var v = document.querySelector('.video-annotation-container video');
            var k = TrackingUIManager.prototype.videoContentRect.call({canvas: c, video: v});
            var x = Math.round(k.left + arguments[0] * k.width);
            var y = Math.round(k.top + arguments[1] * k.height);
            var h = arguments[2], size = 2 * h + 1;
            return Array.from(c.getContext('2d').getImageData(x - h, y - h, size, size).data);
        """, x_norm, y_norm, half)


class TestFramePoints(_VideoPage):
    NAME = "video_frame_points"
    PORT = 9871
    SCHEME = {"annotation_type": "video_annotation", "name": "artifacts",
              "description": "Click the artifacts", "mode": "frame", "point_marks": True,
              "point_fade_frames": 2,
              "labels": [{"name": "artifact", "color": "#FF0000"}]}
    ITEMS = [{"id": "v1", "text": "/media/clip.webm"}, {"id": "v2", "text": "/media/clip.webm"}]

    def test_points_survive_navigation_and_can_be_deleted(self):
        start = self.instance()
        self.ready()
        self.step(6)
        first, second = (-80, -40), (60, 30)
        self.click_canvas(*first)
        self.click_canvas(*second)
        expected = [self.expected_norm(*first), self.expected_norm(*second)]

        self.wait.until(lambda d: len(self.stored(start).get("frame_annotations", {})) == 2)
        entries = sorted(self.stored(start)["frame_annotations"].values(), key=lambda e: e["x"])
        for entry, (x, y) in zip(entries, expected):
            self.assertEqual(entry["frame"], 6)
            self.assertEqual(entry["label"], "artifact")
            self.assertAlmostEqual(entry["x"], x, delta=0.01)
            self.assertAlmostEqual(entry["y"], y, delta=0.01)
            self.assertEqual(self.stored(start)["frame_annotations"][entry["id"]], entry)

        self.nav("next-btn")
        self.assertNotEqual(self.instance(), start)
        self.nav("prev-btn")
        self.assertEqual(self.instance(), start)
        self.ready()

        # Back on the item, at frame 0 the points (frame 6, fade 2) are not drawn.
        self.assertEqual(self.pixels(*expected[0])[3], 0)
        self.step(6)
        restored = self.js(f"return Object.values({MANAGER}.frameAnnotations)"
                           ".map(function(e) {{ return [e.frame, e.x, e.y]; }});")
        self.assertEqual(len(restored), 2)
        r, g, b, a = self.pixels(*expected[0])
        self.assertTrue(r > 200 and g < 80 and b < 80 and a == 255, (r, g, b, a))
        items = self.driver.find_elements(By.CSS_SELECTOR, ".annotation-list .annotation-item")
        self.assertEqual(len(items), 2)
        self.assertIn("point", items[0].text)

        # Past the fade window the point is gone from the picture.
        self.step(3)
        self.assertEqual(self.pixels(*expected[0])[3], 0)
        self.step(-3)

        # Click the first point, then Delete.
        self.click_canvas(*first)
        self.wait.until(lambda d: d.find_elements(
            By.CSS_SELECTOR, ".annotation-list .annotation-item.active"))
        ActionChains(self.driver).send_keys(Keys.DELETE).perform()
        self.wait.until(lambda d: len(self.stored(start).get("frame_annotations", {})) == 1)
        [left] = self.stored(start)["frame_annotations"].values()
        self.assertAlmostEqual(left["x"], expected[1][0], delta=0.01)
        self.assertEqual(self.pixels(*expected[0])[3], 0)


class TestTrackPoints(_VideoPage):
    NAME = "video_track_points"
    PORT = 9873
    SCHEME = {"annotation_type": "video_annotation", "name": "eyes",
              "description": "Follow the eye", "mode": "tracking",
              "tracking_options": {"tools": ["bbox", "point"]},
              "labels": [{"name": "eye", "color": "#00C000"}]}
    ITEMS = [{"id": "t1", "text": "/media/clip.webm"}, {"id": "t2", "text": "/media/clip.webm"}]

    def test_a_point_track_is_drawn_between_keyframes_and_survives_navigation(self):
        start = self.instance()
        self.ready()
        point_tool = self.center(self.driver.find_element(
            By.CSS_SELECTOR, '.tracking-tool-btn[data-tool="point"]'))
        point_tool.click()
        self.assertEqual(point_tool.get_attribute("aria-pressed"), "true")
        self.center(self.driver.find_element(By.CSS_SELECTOR, '[data-action="create-track"]')).click()

        a, b = (-80, -40), (80, 40)
        self.click_canvas(*a)
        self.step(10)
        self.click_canvas(*b)
        na, nb = self.expected_norm(*a), self.expected_norm(*b)

        def keyframes():
            tracks = list(self.stored(start).get("tracks", {}).values())
            return tracks[0]["keyframes"] if len(tracks) == 1 else {}
        self.wait.until(lambda d: len(keyframes()) == 2)
        kfs = keyframes()
        self.assertEqual(sorted(kfs), ["0", "10"])
        self.assertTrue(all(kf["type"] == "point" and "bbox" not in kf for kf in kfs.values()))
        self.assertAlmostEqual(kfs["0"]["xNorm"], na[0], delta=0.01)
        self.assertAlmostEqual(kfs["10"]["yNorm"], nb[1], delta=0.01)

        # Halfway: a hollow point drawn between the two, and still there after
        # the frame step's timeupdate (which used to clear the tracker's canvas).
        self.step(-5)
        mid = ((na[0] + nb[0]) / 2, (na[1] + nb[1]) / 2)
        ring = self.pixels(*mid, half=10)
        self.assertTrue(any(ring[i + 3] > 0 for i in range(0, len(ring), 4)),
                        "no interpolated point drawn at frame 5")
        self.assertEqual(self.pixels(*mid)[3], 0, "an interpolated point is drawn hollow")

        self.nav("next-btn")
        self.nav("prev-btn")
        self.assertEqual(self.instance(), start)
        self.ready()
        self.wait.until(lambda d: d.execute_script(
            f"var t = {MANAGER}.trackingManager; return t && Object.keys(t.tracks).length === 1;"))
        info = self.driver.find_element(By.CSS_SELECTOR, ".tracking-track-info").text
        self.assertIn("2 kf, point", info)
        self.step(10)
        r, g, b, alpha = self.pixels(*nb)
        self.assertTrue(g > 150 and r < 80 and alpha > 0, (r, g, b, alpha))

    def test_the_track_is_still_drawn_after_playback_pauses(self):
        """The manager's old overlay cleared the canvas on every timeupdate,
        after the tracker had drawn on it. A seek hid that (canplay redraws);
        playing and pausing left an empty overlay."""
        if self.instance() == self.ITEMS[0]["id"]:
            self.nav("next-btn")
        self.ready()
        self.center(self.driver.find_element(
            By.CSS_SELECTOR, '.tracking-tool-btn[data-tool="point"]')).click()
        self.center(self.driver.find_element(By.CSS_SELECTOR, '[data-action="create-track"]')).click()
        self.click_canvas(-80, -40)
        # Setup only: 150 frame-step clicks would test nothing more.
        self.js(f"{MANAGER}.seekToFrame(150);")
        self.wait.until(lambda d: self.frame() == 150)
        time.sleep(0.5)
        self.click_canvas(80, 40)
        self.center(self.driver.find_element(By.CSS_SELECTOR, '[data-action="stop"]')).click()
        self.wait.until(lambda d: self.frame() == 0)
        time.sleep(0.5)
        play = self.center(self.driver.find_element(By.CSS_SELECTOR, '[data-action="play"]'))
        play.click()
        time.sleep(1.5)
        play.click()
        time.sleep(0.8)
        frame = self.frame()
        self.assertTrue(0 < frame < 150, frame)
        position = self.js(f"""
            var t = {MANAGER}.trackingManager, track = Object.values(t.tracks)[0];
            var s = TrackingInterpolationEngine.interpolateShape(track, arguments[0]);
            return [s.xNorm, s.yNorm];""", frame)
        ring = self.pixels(*position, half=10)
        self.assertTrue(any(ring[i + 3] > 0 for i in range(0, len(ring), 4)),
                        f"nothing drawn at frame {frame} after pausing")


class TestDescriptionFit(_VideoPage):
    NAME = "video_description_fit"
    PORT = 9875
    SCHEME = {"annotation_type": "video_annotation", "name": "ad",
              "description": "Describe the gaps", "mode": "segment",
              "labels": [{"name": "AD", "color": "#4ECDC4"}],
              "label_requirement": {"required": True},
              "speech_activity_key": "speech",
              "segment_schemes": [{"annotation_type": "text", "name": "desc",
                                   "description": "Description"}],
              "description_fit": {"scheme": "desc", "words_per_second": 2.5,
                                  "block_on_overflow": True}}
    ITEMS = [{"id": "d1", "text": "/media/clip.webm", "speech": [[0, 2], [4.5, 6]]},
             {"id": "d2", "text": "/media/clip.webm", "speech": [[1, 3]]}]

    def test_a_gap_becomes_a_segment_and_a_long_description_is_flagged(self):
        start = self.instance()
        self.ready()
        if not self.js(f"return !!{MANAGER}.peaks;"):
            self.skipTest("Peaks did not start on this clip's audio in this browser")
        lane = self.js(f"var s = {MANAGER}.peaks.segments.getSegment('speech_0');"
                       "return s && [s.startTime, s.endTime, s.editable];")
        self.assertEqual(lane, [0, 2, False])

        self.center(self.driver.find_element(By.CSS_SELECTOR, '[data-action="zoom-fit"]')).click()
        time.sleep(0.5)
        zoom = self.center(self.driver.find_element(By.CSS_SELECTOR, ".timeline-container"))
        offset = self.js(f"return {MANAGER}.peaks.views.getView('zoomview').timeToPixelOffset(3.2);")
        width = zoom.size["width"]
        ActionChains(self.driver).move_to_element_with_offset(
            zoom, offset - width / 2, 0).double_click().perform()

        self.wait.until(lambda d: len(self.stored(start).get("segments", [])) == 1)
        [segment] = self.stored(start)["segments"]
        self.assertAlmostEqual(segment["start_time"], 2, delta=0.01)
        self.assertAlmostEqual(segment["end_time"], 4.5, delta=0.01)

        field = self.center(self.wait.until(EC.visibility_of_element_located(
            (By.CSS_SELECTOR, "#segment-questions-ad textarea, #segment-questions-ad input[type=text]"))))
        field.send_keys("A woman in a long grey coat crosses the empty station hall "
                        "and stops beside the ticket machine to read")
        line = self.driver.find_element(By.CSS_SELECTOR, ".segment-fit-line")
        self.wait.until(lambda d: "overflow" in line.get_attribute("class"))
        self.assertIn("too long", line.text)
        form = self.driver.find_element(By.ID, "ad")
        self.assertIn("too long", form.get_attribute("data-incomplete-reason") or "")
        self.assertTrue(self.driver.find_elements(By.CSS_SELECTOR, ".segment-fit.overflow"))
        # Next is held back while the description does not fit.
        self.center(self.driver.find_element(By.ID, "next-btn")).click()
        time.sleep(1.0)
        self.assertEqual(self.instance(), start)

        field.send_keys(Keys.CONTROL, "a")
        field.send_keys(Keys.COMMAND, "a")
        field.send_keys(Keys.BACKSPACE)
        field.send_keys("A door opens.")
        self.wait.until(lambda d: "overflow" not in line.get_attribute("class"))
        self.assertFalse(form.get_attribute("data-incomplete-reason"))
        self.wait.until(lambda d: (self.stored(start)["segments"][0].get("annotations") or {})
                        .get("desc") == "A door opens.")


if __name__ == "__main__":
    unittest.main()
