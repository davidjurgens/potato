"""
Selenium: ranking with `top_k` and `allow_ties`, and a multiselect with
`max_selections`, in a real browser.

Persistence is checked by navigating away and back (Next, then Previous),
never by a refresh, which keeps form state and passes without a save. After
returning, the test reads the visual state (which rows are in the top zone,
their numbers, the tie toggle) and the server's copy via /get_annotations.
"""

import json
import time
import unittest

import pytest
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

pytestmark = pytest.mark.core

LABELS = ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]


class TestRankingTopKUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.helpers.flask_test_setup import FlaskTestServer
        from tests.helpers.port_manager import find_free_port
        from tests.helpers.test_utils import create_test_config, create_test_data_file, create_test_directory

        cls.test_dir = create_test_directory("ranking_top_k_ui")
        data = [{"id": f"r{i}", "text": f"Item {i}: rank the options."} for i in range(1, 4)]
        data_file = create_test_data_file(cls.test_dir, data)
        schemes = [
            {"annotation_type": "ranking", "name": "pick", "description": "Your top two",
             "labels": LABELS, "top_k": 2, "allow_ties": True},
            {"annotation_type": "multiselect", "name": "topics", "description": "Topics",
             "labels": ["sports", "politics", "science"], "max_selections": 2},
        ]
        cls.config_file = create_test_config(
            cls.test_dir, schemes, data_files=[data_file],
            item_properties={"id_key": "id", "text_key": "text"})
        port = find_free_port(preferred_port=9363)
        cls.server = FlaskTestServer(port=port, debug=False, config_file=cls.config_file)
        assert cls.server.start_server(), "server failed to start"
        cls.server._wait_for_server_ready(timeout=10)
        cls.chrome_options = ChromeOptions()
        for a in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                  "--disable-gpu", "--window-size=1400,1800"):
            cls.chrome_options.add_argument(a)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.stop_server()
        if hasattr(cls, "test_dir"):
            from tests.helpers.test_utils import cleanup_test_directory
            cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        d = self.driver
        d.get(f"{self.server.base_url}/")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.ID, "login-email")))
        d.find_element(By.ID, "login-email").send_keys(f"rank_{int(time.time() * 1000)}")
        submit = d.find_element(By.CSS_SELECTOR, "button[type='submit']")
        submit.click()
        WebDriverWait(d, 10).until(EC.staleness_of(submit))
        d.get(f"{self.server.base_url}/annotate")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.CSS_SELECTOR, ".ranking-pool .ranking-item")))

    def tearDown(self):
        if hasattr(self, "driver"):
            self.driver.quit()

    # ------------------------------------------------------------ helpers --

    def _instance(self):
        return self.driver.execute_script("return document.getElementById('instance_id').value")

    def _row(self, value):
        return self.driver.find_element(By.CSS_SELECTOR, f'#pick .ranking-item[data-value="{value}"]')

    def _click(self, el):
        self.driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", el)
        try:
            el.click()
        except Exception:
            info = self.driver.execute_script(
                "const r = arguments[0].getBoundingClientRect();"
                "const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);"
                "return [JSON.stringify(r), top && top.outerHTML.slice(0, 300), window.innerHeight];", el)
            raise AssertionError(f"click intercepted: {info}")

    def _zone(self, selector):
        return [r.get_attribute("data-value")
                for r in self.driver.find_elements(By.CSS_SELECTOR, f"#pick {selector} .ranking-item")]

    def _ranks(self):
        return [r.text for r in self.driver.find_elements(By.CSS_SELECTOR, "#pick .ranking-list .ranking-rank")]

    def _go(self, button_id):
        before = self._instance()
        self.driver.execute_script(f"document.getElementById('{button_id}').click()")
        WebDriverWait(self.driver, 10).until(lambda d: self._instance() != before)
        WebDriverWait(self.driver, 10).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "#pick .ranking-item")))
        time.sleep(0.8)

    def _server_values(self, instance_id):
        body = self.driver.execute_async_script(
            "const done = arguments[arguments.length - 1];"
            "fetch('/get_annotations?instance_id=' + encodeURIComponent(arguments[0]),"
            "      {credentials: 'same-origin'}).then(r => r.text()).then(done);", instance_id)
        return json.loads(body).get("label_values") or {}

    # -------------------------------------------------------------- tests --

    def test_top_k_and_a_tie_survive_navigating_away_and_back(self):
        first = self._instance()
        self.assertEqual(self._zone(".ranking-list"), [])
        self.assertEqual(self._zone(".ranking-pool"), LABELS)

        self._click(self._row("Charlie").find_element(By.CSS_SELECTOR, ".ranking-add"))
        self.assertEqual(self._zone(".ranking-list"), ["Charlie"])
        form = self.driver.find_element(By.ID, "pick")
        self.assertIn("rank 1 more", form.get_attribute("data-incomplete-reason") or "")

        self._click(self._row("Alpha").find_element(By.CSS_SELECTOR, ".ranking-add"))
        self._click(self._row("Alpha").find_element(By.CSS_SELECTOR, ".ranking-tie"))
        self.assertEqual(self._zone(".ranking-list"), ["Charlie", "Alpha"])
        self.assertEqual(self._ranks(), ["1", "1"])
        self.assertIsNone(form.get_attribute("data-incomplete-reason"))

        # A third is refused, visibly.
        self._click(self._row("Echo").find_element(By.CSS_SELECTOR, ".ranking-add"))
        self.assertIn("full", self.driver.find_element(By.CSS_SELECTOR, "#pick .ranking-message").text)
        self.assertEqual(self._zone(".ranking-list"), ["Charlie", "Alpha"])

        time.sleep(1.5)
        self.assertEqual(self._server_values(first).get("pick"), {"rank_order": "Charlie=Alpha"})

        self._go("next-btn")
        # The next item opens with nothing ranked, not with the last item's answer.
        self.assertEqual(self._zone(".ranking-list"), [])
        self.assertEqual(self._zone(".ranking-pool"), LABELS)

        self._go("prev-btn")
        self.assertEqual(self._instance(), first)
        self.assertEqual(self._zone(".ranking-list"), ["Charlie", "Alpha"])
        self.assertEqual(self._zone(".ranking-pool"), ["Bravo", "Delta", "Echo"])
        self.assertEqual(self._ranks(), ["1", "1"])
        tie = self._row("Alpha").find_element(By.CSS_SELECTOR, ".ranking-tie")
        self.assertEqual(tie.get_attribute("aria-pressed"), "true")
        self.assertTrue(self._row("Bravo").find_element(By.CSS_SELECTOR, ".ranking-add").is_displayed())
        self.assertFalse(self._row("Bravo").find_element(By.CSS_SELECTOR, ".ranking-up").is_displayed())

    def test_the_keyboard_ranks_reorders_and_takes_out(self):
        first = self._instance()
        delta = self._row("Delta")
        delta.send_keys(Keys.ARROW_UP)                 # from the pool into the top zone
        self._row("Bravo").send_keys(Keys.ENTER)        # Enter adds too
        self.assertEqual(self._zone(".ranking-list"), ["Delta", "Bravo"])
        self._row("Bravo").send_keys(Keys.ARROW_UP)     # reorder within the zone
        self.assertEqual(self._zone(".ranking-list"), ["Bravo", "Delta"])
        # Focus stays on the moved row, so the next key moves it again.
        active = self.driver.execute_script("return document.activeElement.getAttribute('data-value')")
        self.assertEqual(active, "Bravo")
        time.sleep(1.5)
        self.assertEqual(self._server_values(first).get("pick"), {"rank_order": "Bravo,Delta"})

        self._go("next-btn")
        self._go("prev-btn")
        self.assertEqual(self._zone(".ranking-list"), ["Bravo", "Delta"])
        self.assertEqual(self._ranks(), ["1", "2"])

        self._row("Delta").send_keys(Keys.ARROW_DOWN)   # the last ranked row: out
        self.assertEqual(self._zone(".ranking-list"), ["Bravo"])
        time.sleep(1.5)
        self.assertEqual(self._server_values(first).get("pick"), {"rank_order": "Bravo"})

    def test_a_multiselect_tick_past_the_cap_is_refused_with_a_message(self):
        first = self._instance()
        boxes = {b.get_attribute("value"): b for b in
                 self.driver.find_elements(By.CSS_SELECTOR, "#topics input[type=checkbox]")}
        labels = {v: self.driver.find_element(By.CSS_SELECTOR, f'label[for="{b.get_attribute("id")}"]')
                  for v, b in boxes.items()}
        for v in ("sports", "politics", "science"):
            self._click(labels[v])
        self.assertEqual([v for v, b in boxes.items() if b.is_selected()], ["sports", "politics"])
        hint = self.driver.find_element(By.CSS_SELECTOR, "#topics .shadcn-multiselect-cap")
        self.assertIn("at most 2", hint.text)
        time.sleep(1.5)
        self.assertEqual(set(self._server_values(first).get("topics", {})), {"sports", "politics"})

        self._go("next-btn")
        self._go("prev-btn")
        boxes = {b.get_attribute("value"): b for b in
                 self.driver.find_elements(By.CSS_SELECTOR, "#topics input[type=checkbox]")}
        self.assertEqual([v for v, b in boxes.items() if b.is_selected()], ["sports", "politics"])
        self.assertEqual(self.driver.find_element(By.CSS_SELECTOR, "#topics .shadcn-multiselect-cap").text,
                         "Choose up to 2.")


if __name__ == "__main__":
    unittest.main()
