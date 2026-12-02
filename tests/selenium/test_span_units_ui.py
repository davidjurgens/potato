"""
span_units in a browser: selections snap to pre-defined units.

Salient Proposition alignment clicks whole clauses rather than dragging
character ranges. A span scheme with ``span_units`` grows a drag to cover the
units it touches, and a plain click inside a unit marks that unit.
"""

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

TEXT = "The committee approved the budget after a long debate, but the mayor vetoed it."
CLAUSES = ["The committee approved the budget", "after a long debate,",
           "but the mayor vetoed it."]


class TestSpanUnitsUI(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(cls._cleanup)
        cls.test_dir = create_test_directory("span_units_ui")
        schemes = [{"annotation_type": "span", "name": "props", "description": "Salient propositions",
                    "labels": ["salient"], "span_units": {"field": "clauses"}}]
        port = find_free_port(preferred_port=9388)
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "u1", "text": TEXT, "clauses": CLAUSES}])
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file], port=port,
            # A name of its own: the generated page template is a file named
            # after the task, and parallel workers with the default name
            # overwrote each other's.
            annotation_task_name="test_span_units_ui",
            item_properties={"id_key": "id", "text_key": "text"},
            user_config={"allow_all_users": True, "users": []})
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)

        options = ChromeOptions()
        for flag in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                     "--disable-gpu", "--window-size=1400,1200"):
            options.add_argument(flag)
        cls.driver = webdriver.Chrome(options=options)
        cls.driver.get(f"{cls.server.base_url}/")
        WebDriverWait(cls.driver, 30).until(EC.presence_of_element_located((By.NAME, "email")))
        cls.driver.find_element(By.NAME, "email").send_keys("units_user")
        for field in cls.driver.find_elements(By.NAME, "pass"):
            field.send_keys("pw")
        cls.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(cls.driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "form[data-span-units]")))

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

    def _spans(self):
        session = requests.Session()
        for cookie in self.driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"])
        spans = session.get(f"{self.server.base_url}/api/spans/u1").json().get("spans", [])
        return sorted((s["start"], s["end"]) for s in spans)

    def _container(self):
        return self.driver.find_element(By.ID, "text-content")

    def _offset_of(self, phrase, at=0.5):
        """(dx, dy) from the text container's centre to a point inside *phrase*."""
        return self.driver.execute_script("""
            const box = arguments[0], phrase = arguments[1], at = arguments[2];
            const walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
            let n;
            while ((n = walker.nextNode())) {
                const i = n.textContent.indexOf(phrase);
                if (i < 0) continue;
                const r = document.createRange();
                const k = i + Math.max(0, Math.min(phrase.length - 1, Math.floor(phrase.length * at)));
                r.setStart(n, k); r.setEnd(n, k + 1);
                const rect = r.getBoundingClientRect(), outer = box.getBoundingClientRect();
                return [Math.round(rect.left + rect.width / 2 - (outer.left + outer.width / 2)),
                        Math.round(rect.top + rect.height / 2 - (outer.top + outer.height / 2))];
            }
            return null;""", self._container(), phrase, at)

    def _choose_label(self):
        box = self.driver.find_element(By.ID, "props_salient")
        if not box.is_selected():
            box.click()

    def test_1_a_drag_inside_a_clause_marks_the_whole_clause(self):
        self._choose_label()
        start = self._offset_of("committee", 0.3)
        end = self._offset_of("budget", 0.3)
        container = self._container()
        ActionChains(self.driver).move_to_element_with_offset(container, *start).click_and_hold() \
            .move_to_element_with_offset(container, *end).release().perform()
        self._wait(lambda: len(self._spans()) == 1, "the drag made no span")
        self.assertEqual(self._spans(), [(0, len(CLAUSES[0]))])

    def test_2_a_click_marks_the_clause_under_it(self):
        self._choose_label()
        ActionChains(self.driver).move_to_element_with_offset(
            self._container(), *self._offset_of("mayor")).click().perform()
        self._wait(lambda: len(self._spans()) == 2, "the click made no span")
        start = TEXT.index(CLAUSES[2])
        self.assertIn((start, start + len(CLAUSES[2])), self._spans())

    def test_3_a_drag_across_two_clauses_covers_both(self):
        self._choose_label()
        container = self._container()
        ActionChains(self.driver).move_to_element_with_offset(container, *self._offset_of("long", 0.5)) \
            .click_and_hold() \
            .move_to_element_with_offset(container, *self._offset_of("mayor", 0.5)).release().perform()
        self._wait(lambda: len(self._spans()) == 3, "the drag made no span")
        start = TEXT.index(CLAUSES[1])
        self.assertIn((start, len(TEXT)), self._spans())


if __name__ == "__main__":
    unittest.main()
