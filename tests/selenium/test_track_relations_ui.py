"""
video_annotation relations: a predicate between two tracks over a frame range.

Surgical scene graphs (CAT-SG) record which tool acts on which tissue, and
when. Two tracks are drawn with real drags, a relation is added between
them in the panel, it is saved with the answer, and it is listed again after
navigating away and back.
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
from selenium.webdriver.support.ui import Select, WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory, create_test_config, create_test_data_file,
    create_test_directory,
)

VIDEO = os.path.join(os.path.dirname(__file__), "..", "data", "test_video_6s.webm")


class TestTrackRelationsUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("track_relations_ui")
        os.makedirs(os.path.join(cls.test_dir, "media"), exist_ok=True)
        shutil.copy(VIDEO, os.path.join(cls.test_dir, "media", "clip.webm"))
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "v1", "text": "/media/clip.webm"}, {"id": "v2", "text": "/media/clip.webm"}])
        port = find_free_port(preferred_port=9413)
        cls.config_file = create_test_config(
            cls.test_dir,
            [{"annotation_type": "video_annotation", "name": "scene",
              "description": "Track the tools and tissue", "mode": "tracking",
              "labels": [{"name": "object", "color": "#2563eb"}],
              "relations": [{"name": "retracts"}, {"name": "cuts"}]}],
            data_files=[data_file], port=port, annotation_task_name="test_track_relations_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)

        options = ChromeOptions()
        for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", "--window-size=1400,1400",
                     "--autoplay-policy=no-user-gesture-required"):
            options.add_argument(flag)
        cls.driver = webdriver.Chrome(options=options)
        cls.driver.get(f"{cls.server.base_url}/")
        WebDriverWait(cls.driver, 30).until(EC.presence_of_element_located((By.NAME, "email")))
        cls.driver.find_element(By.NAME, "email").send_keys("scene_user")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".track-relations")))

    @classmethod
    def _cleanup(cls):
        if getattr(cls, "driver", None) is not None:
            cls.driver.quit()
        if getattr(cls, "server", None) is not None:
            cls.server.stop_server()
        if getattr(cls, "test_dir", None):
            cleanup_test_directory(cls.test_dir)

    def _wait(self, condition, message, timeout=20):
        WebDriverWait(self.driver, timeout).until(lambda d: condition(), message=message)

    def _instance(self):
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id'); return e ? e.value : null;")

    def _center(self, element):
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})", element)
        return element

    def _stored(self):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        r = session.get(f"{self.server.base_url}/get_annotations", params={"instance_id": "v1"})
        blob = ((r.json().get("label_values") or {}).get("scene") or {}).get("_data")
        return json.loads(blob) if blob else {}

    def _draw_track(self, dx):
        self._center(self.driver.find_element(By.CSS_SELECTOR, '[data-action="create-track"]')).click()
        canvas = self._center(self.driver.find_element(By.CSS_SELECTOR, ".tracking-overlay"))
        ActionChains(self.driver).move_to_element_with_offset(canvas, dx, -30).click_and_hold() \
            .move_by_offset(50, 40).release().perform()
        time.sleep(0.3)

    def test_a_relation_between_two_tracks(self):
        self._wait(lambda: self._instance() == "v1", "not on v1")
        self._wait(lambda: self.driver.execute_script(
            "var v = document.querySelector('.video-annotation-container video');"
            "return v && v.videoWidth > 0;"), "the video did not load")
        self._draw_track(-150)
        self._draw_track(60)
        self._wait(lambda: len(self._stored().get("tracks") or {}) == 2, "the two tracks were not saved")

        panel = self._center(self.driver.find_element(By.CSS_SELECTOR, ".track-relations"))
        ActionChains(self.driver).move_to_element(panel).perform()     # refreshes the track lists
        subject = Select(self.driver.find_element(By.CSS_SELECTOR, ".track-relations select[aria-label='Subject track']"))
        obj = Select(self.driver.find_element(By.CSS_SELECTOR, ".track-relations select[aria-label='Object track']"))
        self.assertEqual([o.text for o in subject.options], ["—", "object 1", "object 2"])

        add = self.driver.find_element(By.CSS_SELECTOR, ".track-relations-add")
        subject.select_by_visible_text("object 1")
        obj.select_by_visible_text("object 1")
        add.click()
        self.assertIn("two different tracks", self.driver.find_element(
            By.CSS_SELECTOR, ".track-relations-message").text)

        obj.select_by_visible_text("object 2")
        Select(self.driver.find_element(By.CSS_SELECTOR, ".track-relations select[aria-label='Relation']")) \
            .select_by_visible_text("retracts")
        end = self.driver.find_element(By.CSS_SELECTOR, ".track-relations input[aria-label='To frame']")
        end.clear()
        end.send_keys("12")
        add.click()
        self._wait(lambda: self._stored().get("relations"), "the relation was not saved")
        [relation] = self._stored()["relations"]
        tracks = self._stored()["tracks"]
        self.assertEqual(relation["predicate"], "retracts")
        self.assertEqual({relation["subject"], relation["object"]}, set(tracks))
        self.assertEqual((relation["start_frame"], relation["end_frame"]), (0, 12))
        self.assertIn("object 1 retracts object 2, frames 0–12",
                      self.driver.find_element(By.CSS_SELECTOR, ".track-relations-list").text)

        self._center(self.driver.find_element(By.ID, "next-btn")).click()
        self._wait(lambda: self._instance() == "v2", "Next did not move")
        self.assertEqual(self.driver.find_element(By.CSS_SELECTOR, ".track-relations-list").text, "")
        self._center(self.driver.find_element(By.ID, "prev-btn")).click()
        self._wait(lambda: self._instance() == "v1", "Prev did not move")
        self._wait(lambda: "retracts" in self.driver.find_element(
            By.CSS_SELECTOR, ".track-relations-list").text, "the relation did not come back")

        # Deleting a track drops its relations, and the save goes through.
        delete = self._center(self.driver.find_elements(By.CSS_SELECTOR, ".tracking-track-delete")[1])
        delete.click()
        self._wait(lambda: len(self._stored().get("tracks") or {}) == 1,
                   "deleting the track was not saved (a relation naming it blocked the save?)")
        self.assertEqual(self._stored().get("relations"), [])
        self.assertEqual(self.driver.find_element(By.CSS_SELECTOR, ".track-relations-list").text, "")


if __name__ == "__main__":
    unittest.main()
