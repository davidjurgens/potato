"""
event_annotation: a role with `multiple: true` takes several spans.

An obligation's actor can be written in two separate places (OblEx26). A role
held one span, and a second click replaced the first. With `multiple`, each
span clicked while the role is selected joins it, and the event stores one
argument per span.
"""

import json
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

TEXT = "The operator and the importer shall keep records for five years."


class TestEventMultipleRoleSpans(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("event_multiple_role_spans")
        schemes = [
            {"annotation_type": "span", "name": "entities", "description": "Entities",
             "labels": [{"name": "PARTY"}, {"name": "DUTY"}]},
            {"annotation_type": "event_annotation", "name": "obligations",
             "description": "Obligations", "span_schema": "entities",
             "event_types": [{"type": "OBLIGATION", "trigger_labels": ["DUTY"],
                              "arguments": [{"role": "actor", "entity_types": ["PARTY"],
                                             "required": True, "multiple": True}]}]},
        ]
        port = find_free_port(preferred_port=9405)
        data_file = create_test_data_file(cls.test_dir, [{"id": "o1", "text": TEXT},
                                                         {"id": "o2", "text": "Second."}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            annotation_task_name="test_event_multiple_role_spans",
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
        cls.driver.find_element(By.NAME, "email").send_keys("obligation_user")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".event-type-radio")))

    @classmethod
    def _cleanup(cls):
        if getattr(cls, "driver", None) is not None:
            cls.driver.quit()
        if getattr(cls, "server", None) is not None:
            cls.server.stop_server()
        if getattr(cls, "test_dir", None):
            cleanup_test_directory(cls.test_dir)

    def _session(self):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        return session

    def _span(self, phrase, label):
        start = TEXT.index(phrase)
        return {"schema": "entities", "name": label, "title": label, "start": start,
                "end": start + len(phrase), "value": label,
                "id": f"entities_{label}_{start}_{start + len(phrase)}"}

    def _overlay(self, span_id):
        """The visible part of a span's overlay: its first highlight segment
        (the overlay element itself has no size)."""
        overlay = WebDriverWait(self.driver, 15).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, f".span-overlay-pure[data-annotation-id='{span_id}'], "
                              f".span-overlay[data-annotation-id='{span_id}']")))
        segments = overlay.find_elements(By.CSS_SELECTOR, ".span-highlight-segment")
        return segments[0] if segments else overlay

    def _click(self, element):
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center', behavior: 'instant'})",
                                   element)
        ActionChains(self.driver).move_to_element(element).click().perform()
        time.sleep(0.2)

    def test_two_spans_fill_one_role(self):
        spans = [self._span("keep records", "DUTY"), self._span("The operator", "PARTY"),
                 self._span("the importer", "PARTY")]
        r = self._session().post(f"{self.server.base_url}/updateinstance",
                                 json={"instance_id": "o1", "annotations": {},
                                       "span_annotations": spans})
        assert r.status_code == 200, r.text
        self.driver.refresh()
        WebDriverWait(self.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, ".event-type-radio")))
        trigger, first, second = (self._overlay(s["id"]) for s in spans)

        self._click(self.driver.find_element(By.CSS_SELECTOR, "label[for='obligations_event_OBLIGATION']"))
        self._click(self._overlay(spans[0]["id"]))
        role = WebDriverWait(self.driver, 10).until(EC.element_to_be_clickable(
            (By.CSS_SELECTOR, ".event-argument-row[data-role='actor'] .event-role-button")))
        self._click(role)
        self._click(self._overlay(spans[1]["id"]))
        self._click(self._overlay(spans[2]["id"]))
        chips = self.driver.find_elements(By.CSS_SELECTOR, ".event-argument-row[data-role='actor'] .argument-text")
        self.assertEqual([c.text for c in chips], ["The operator", "the importer"],
                         "the second span replaced the first")

        # One chip can be removed on its own.
        self._click(self.driver.find_elements(
            By.CSS_SELECTOR, ".event-argument-row[data-role='actor'] .argument-remove-btn")[1])
        chips = self.driver.find_elements(By.CSS_SELECTOR, ".event-argument-row[data-role='actor'] .argument-text")
        self.assertEqual([c.text for c in chips], ["The operator"])
        # The role is still selected, so the span joins it again.
        self._click(self._overlay(spans[2]["id"]))
        self._click(self.driver.find_element(By.ID, "obligations_create_event"))

        def stored():
            r = self._session().get(f"{self.server.base_url}/api/events/o1")
            return r.json().get("events") or []
        WebDriverWait(self.driver, 15).until(lambda d: stored(), message="the event was not saved")
        [event] = stored()
        self.assertEqual(sorted((a["role"], a["text"]) for a in event["arguments"]),
                         [("actor", "The operator"), ("actor", "the importer")])


if __name__ == "__main__":
    unittest.main()
