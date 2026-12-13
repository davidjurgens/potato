"""
`pre_annotation` display and lock keys in the browser.

`show_confidence`, `highlight_low_confidence` and `allow_modification: false`
were accepted by the config and did nothing on the page. Here: the confidence
badge is visible, the low-confidence question is outlined and says so in words,
a locked pre-filled answer does not change under a real click or a keyboard
shortcut, and after Next and Previous the page comes back with the same
answers, the same lock and the same marks (navigate-away-and-back, per
CLAUDE.md, not a refresh).
"""

import time

import requests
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
from tests.selenium.test_base import BaseSeleniumTest

SCHEMES = [
    {"annotation_type": "radio", "name": "sentiment", "description": "Sentiment?",
     "labels": ["positive", "negative", "neutral"], "sequential_key_binding": True},
    {"annotation_type": "text", "name": "note", "description": "Note"},
    {"annotation_type": "radio", "name": "useful", "description": "Useful?",
     "labels": ["yes", "no"]},
]

ITEMS = [
    {"id": "p1", "text": "Great value and fast shipping.",
     "predictions": {"sentiment": {"label": "positive", "confidence": 0.42},
                     "note": "mentions shipping", "confidence": 0.95}},
    {"id": "p2", "text": "The second review.",
     "predictions": {"sentiment": {"label": "negative", "confidence": 0.91}}},
    {"id": "p3", "text": "A third review."},
]


class TestPreAnnotationDisplayAndLock(BaseSeleniumTest):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()          # browser options; its span server is replaced
        cls.server.stop_server()
        cls.pre_dir = create_test_directory("pre_annotation_display_lock_ui")
        data_file = create_test_data_file(cls.pre_dir, ITEMS)
        port = find_free_port(preferred_port=9874)
        config_file = create_test_config(
            cls.pre_dir, SCHEMES, data_files=[data_file], port=port,
            item_properties={"id_key": "id", "text_key": "text"},
            additional_config={"pre_annotation": {
                "enabled": True, "field": "predictions",
                "allow_modification": False, "show_confidence": True,
                "highlight_low_confidence": 0.7}})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=10)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cleanup_test_directory(cls.pre_dir)

    # ------------------------------------------------------------------ helpers

    def _load(self):
        self.driver.get(f"{self.server.base_url}/annotate")
        WebDriverWait(self.driver, 15).until(
            EC.presence_of_element_located((By.ID, "sentiment_positive_radio")))
        time.sleep(1)  # annotation.js restores state after load

    def _instance(self):
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id'); return e && e.value;")

    def _wait_for_instance(self, instance_id):
        WebDriverWait(self.driver, 15).until(lambda d: self._instance() == instance_id)
        WebDriverWait(self.driver, 15).until(
            EC.presence_of_element_located((By.ID, "sentiment_positive_radio")))
        time.sleep(1)

    def _checked(self, element_id):
        return self.driver.execute_script(
            "return document.getElementById(arguments[0]).checked;", element_id)

    def _saved(self, instance_id):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        response = session.get(f"{self.server.base_url}/get_annotations",
                               params={"instance_id": instance_id})
        self.assertTrue(response.ok, response.text)
        return response.json().get("label_values") or {}

    def _assert_marks_and_lock(self):
        badge = self.driver.find_element(
            By.CSS_SELECTOR, "label[for='sentiment_positive_radio'] .pre-annotation-badge")
        self.assertTrue(badge.is_displayed())
        self.assertEqual(badge.text, "Model 42%, low")
        form = self.driver.find_element(By.CSS_SELECTOR, "form[data-schema-name='sentiment']")
        self.assertIn("pre-annotation-low-confidence", form.get_attribute("class"))
        self.assertEqual(form.value_of_css_property("outline-style"), "dashed")
        note = form.find_element(By.CSS_SELECTOR, ".pre-annotation-note")
        self.assertTrue(note.is_displayed())
        self.assertIn("Low model confidence (below 70%)", note.text)
        self.assertIn("does not allow changes", note.text)
        for element_id in ("sentiment_positive_radio", "sentiment_negative_radio",
                           "note_text_box_text"):
            self.assertFalse(self.driver.find_element(By.ID, element_id).is_enabled(),
                             element_id)
        self.assertTrue(self._checked("sentiment_positive_radio"))
        self.assertEqual(self.driver.find_element(By.ID, "note_text_box_text")
                         .get_attribute("value"), "mentions shipping")

    # -------------------------------------------------------------------- tests

    def test_confidence_badge_and_low_confidence_mark_are_visible(self):
        self._load()
        self._assert_marks_and_lock()
        note = self.driver.find_element(
            By.CSS_SELECTOR, "form[data-schema-name='note'] .pre-annotation-note")
        self.assertIn("Model confidence: 95%.", note.text)
        # A question with no prediction is untouched.
        useful = self.driver.find_element(By.CSS_SELECTOR, "form[data-schema-name='useful']")
        self.assertEqual(useful.find_elements(By.CSS_SELECTOR, ".pre-annotation-note"), [])
        self.assertTrue(self.driver.find_element(By.ID, "useful_yes_radio").is_enabled())

    def test_a_locked_answer_does_not_change_on_click_or_key(self):
        self._load()
        # A real click on the other option's label.
        label = self.driver.find_element(By.CSS_SELECTOR, "label[for='sentiment_negative_radio']")
        ActionChains(self.driver).move_to_element(label).click().perform()
        # The keyboard shortcut for the second label ("2", sequential binding).
        self.driver.find_element(By.TAG_NAME, "body").click()
        ActionChains(self.driver).send_keys("2").perform()
        # Typing into the locked text box.
        box = self.driver.find_element(By.ID, "note_text_box_text")
        ActionChains(self.driver).move_to_element(box).click().send_keys("xyz").perform()
        time.sleep(1.5)  # past the autosave debounce
        self.assertTrue(self._checked("sentiment_positive_radio"))
        self.assertFalse(self._checked("sentiment_negative_radio"))
        self.assertEqual(box.get_attribute("value"), "mentions shipping")
        self.assertNotIn("negative", self._saved("p1").get("sentiment", {}))

    def test_navigate_away_and_back_keeps_answers_lock_and_marks(self):
        self._load()
        self.assertEqual(self._instance(), "p1")
        # A real click on the question that is not locked.
        label = self.driver.find_element(By.CSS_SELECTOR, "label[for='useful_yes_radio']")
        ActionChains(self.driver).move_to_element(label).click().perform()
        time.sleep(1.5)
        self.assertTrue(self._checked("useful_yes_radio"))

        self.driver.find_element(By.ID, "next-btn").click()
        self._wait_for_instance("p2")
        # The second item has its own prediction and its own lock.
        self.assertTrue(self._checked("sentiment_negative_radio"))
        self.assertFalse(self.driver.find_element(By.ID, "sentiment_negative_radio").is_enabled())

        # The pre-filled answers were saved as the annotator's on Next.
        saved = self._saved("p1")
        self.assertEqual(saved.get("sentiment"), {"positive": "positive"})
        self.assertEqual(saved.get("note"), {"text_box": "mentions shipping"})
        self.assertEqual(saved.get("useful"), {"yes": "yes"})

        self.driver.find_element(By.ID, "prev-btn").click()
        self._wait_for_instance("p1")
        self._assert_marks_and_lock()
        self.assertTrue(self._checked("useful_yes_radio"))
        tile = self.driver.find_element(By.ID, "useful_yes_radio")
        self.assertTrue(tile.is_enabled())
