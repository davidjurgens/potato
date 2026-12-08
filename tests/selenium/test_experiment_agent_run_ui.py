"""Selenium: run a dataset against a configured agent from /datasets/admin.

The Run experiment form offers the agents in datasets.agents (by name, type
and version; never their URLs); choosing one enables "Runs per example",
starts a background run, and shows its progress until it finishes. The new
experiment's row names the agent.
"""

import time
import unittest

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

API_KEY = "test-agent-run-ui-key"


class TestExperimentAgentRunUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.helpers.flask_test_setup import FlaskTestServer
        from tests.helpers.port_manager import find_free_port
        from tests.helpers.test_utils import TestConfigManager

        schemes = [{"annotation_type": "radio", "name": "ok", "description": "ok?",
                    "labels": ["yes", "no"]}]
        extra = {
            "annotation_task_name": "experiment_agent_run_ui",
            "datasets": {"enabled": True, "agents": {
                "squarer": {"type": "python", "version": "v3",
                            "function": "tests.unit.test_experiment_agents:slow_square",
                            "concurrency": 1},
                "secret-http": {"type": "http", "url": "http://10.9.8.7:9/never-shown"}}},
        }
        cls._cfg = TestConfigManager("experiment_agent_run_ui", schemes,
                                     additional_config=extra, admin_api_key=API_KEY)
        cfg = cls._cfg.__enter__()
        cls.server = FlaskTestServer(port=find_free_port(preferred_port=9471),
                                     config_file=cfg.config_path)
        assert cls.server.start(), "server failed to start"
        api = requests.Session()
        api.headers.update({"X-API-Key": API_KEY})
        base = cls.server.base_url
        assert api.post(f"{base}/datasets/api/datasets", json={"name": "sq"}).status_code == 201
        api.post(f"{base}/datasets/api/datasets/sq/examples", json={"examples": [
            {"id": str(n), "inputs": {"n": n}, "reference_outputs": {"output": str(n * n)}}
            for n in (1, 2, 3)]})
        opts = ChromeOptions()
        for a in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                  "--disable-gpu", "--window-size=1400,1000"):
            opts.add_argument(a)
        opts.set_capability("goog:loggingPrefs", {"browser": "ALL"})
        cls.driver = webdriver.Chrome(options=opts)
        cls.addClassCleanup(cls.driver.quit)
        cls._login()

    @classmethod
    def _login(cls):
        d = cls.driver
        d.get(f"{cls.server.base_url}/admin")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.ID, "apiKey")))
        d.find_element(By.ID, "apiKey").send_keys(API_KEY)
        d.find_element(By.CSS_SELECTOR, 'button[type="submit"]').click()
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.CLASS_NAME, "admin-tabs")))

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()
        cls._cfg.__exit__(None, None, None)

    def test_run_an_agent_and_watch_it_finish(self):
        d = self.driver
        d.get(f"{self.server.base_url}/datasets/admin")
        agent = Select(WebDriverWait(d, 10).until(
            EC.presence_of_element_located((By.ID, "run-agent"))))
        labels = [o.text for o in agent.options]
        assert "squarer (v3) · python" in labels
        assert "10.9.8.7" not in d.page_source, "an agent's URL reached the page"

        repeat = d.find_element(By.ID, "run-repeat")
        assert not repeat.is_enabled()
        agent.select_by_value("squarer")
        assert repeat.is_enabled()
        repeat.clear()
        repeat.send_keys("2")
        Select(d.find_element(By.ID, "run-dataset")).select_by_value("sq")
        d.find_element(By.CSS_SELECTOR, 'input[name=evaluator][value="exact_match"]').click()
        d.find_element(By.ID, "run-btn").click()

        status = d.find_element(By.ID, "run-status")
        WebDriverWait(d, 10).until(lambda drv: "Calling the agent" in status.text)
        assert "of 6" in status.text  # 3 examples x 2 runs
        assert d.find_element(By.ID, "run-progress").is_displayed()
        WebDriverWait(d, 30).until(lambda drv: status.text == "Done.")

        WebDriverWait(d, 10).until(
            lambda drv: "squarer" in drv.find_element(By.CSS_SELECTOR, ".de-table tbody").text)
        row = d.find_element(By.CSS_SELECTOR, ".de-table tbody tr").text
        assert "squarer" in row and "v3" in row and "exact_match: 1.00" in row
        errors = [e for e in d.get_log("browser")
                  if e["level"] == "SEVERE" and "favicon" not in e["message"]]
        assert not errors, errors

    # ----- following a run --------------------------------------------------

    def _start_run_in_form(self, fetch_patch=""):
        d = self.driver
        d.get(f"{self.server.base_url}/datasets/admin")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.ID, "run-agent")))
        if fetch_patch:
            d.execute_script(fetch_patch)
        Select(d.find_element(By.ID, "run-agent")).select_by_value("squarer")
        Select(d.find_element(By.ID, "run-dataset")).select_by_value("sq")
        d.find_element(By.CSS_SELECTOR, 'input[name=evaluator][value="exact_match"]').click()
        d.find_element(By.ID, "run-btn").click()
        return d.find_element(By.ID, "run-status")

    # Wrap fetch so polls of the jobs endpoint misbehave as scripted.
    FAIL_JOB_POLLS = """
        const real = window.fetch; let n = 0;
        window.fetch = function (url, opts) {
          if (String(url).includes('/experiments/jobs/') && n++ < %d) {
            return %s;
          }
          return real.apply(this, arguments);
        };"""

    def test_a_couple_of_failed_polls_do_not_end_the_watch(self):
        patch = self.FAIL_JOB_POLLS % (2, "Promise.reject(new TypeError('network'))")
        status = self._start_run_in_form(patch)
        WebDriverWait(self.driver, 40).until(lambda drv: status.text == "Done.")

    def test_polls_that_keep_failing_lose_track_rather_than_say_stopped(self):
        html = "Promise.resolve(new Response('<html>login</html>', {status: 200}))"
        status = self._start_run_in_form(self.FAIL_JOB_POLLS % (99, html))
        WebDriverWait(self.driver, 40).until(lambda drv: "Lost track" in status.text)
        assert "stopped" not in status.text

    def test_a_run_the_server_no_longer_has_says_so(self):
        gone = "Promise.resolve(new Response('{}', {status: 404}))"
        status = self._start_run_in_form(self.FAIL_JOB_POLLS % (99, gone))
        WebDriverWait(self.driver, 20).until(lambda drv: "no longer has it" in status.text)

    def test_a_page_loaded_during_a_run_lists_and_follows_it(self):
        d = self.driver
        api = requests.Session()
        api.headers.update({"X-API-Key": API_KEY})
        r = api.post(f"{self.server.base_url}/datasets/api/experiments/run", json={
            "dataset": "sq", "evaluators": [{"name": "exact_match"}],
            "run_agent": "squarer", "repeat": 4})
        assert r.status_code == 202, r.text
        d.get(f"{self.server.base_url}/datasets/admin")
        item = WebDriverWait(d, 10).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, f'.de-running-job[data-job-id="{r.json()["id"]}"]')))
        assert "squarer on sq" in item.text
        WebDriverWait(d, 40).until(lambda drv: "Done." in drv.execute_script(
            "var e = document.querySelector('.de-running-job .de-status');"
            "return e ? e.textContent : 'Done.';"))


    def test_a_listed_run_does_not_reload_over_a_form_being_filled_in(self):
        d = self.driver
        api = requests.Session()
        api.headers.update({"X-API-Key": API_KEY})
        r = api.post(f"{self.server.base_url}/datasets/api/experiments/run", json={
            "dataset": "sq", "evaluators": [{"name": "exact_match"}],
            "run_agent": "squarer", "repeat": 4})
        d.get(f"{self.server.base_url}/datasets/admin")
        WebDriverWait(d, 10).until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, f'.de-running-job[data-job-id="{r.json()["id"]}"]')))
        d.find_element(By.ID, "ds-name").send_keys("half-typed")
        WebDriverWait(d, 40).until(lambda drv: "Reload the page" in drv.execute_script(
            "return document.querySelector('.de-running-job .de-status').textContent;"))
        time.sleep(2)  # past the 1.5 s a reload would have waited
        assert d.find_element(By.ID, "ds-name").get_attribute("value") == "half-typed"


if __name__ == "__main__":
    unittest.main()
