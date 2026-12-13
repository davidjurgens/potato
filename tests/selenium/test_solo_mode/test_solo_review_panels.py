#!/usr/bin/env python3
"""
Selenium: the two review panels added in the December 2026 solo audit.

- Status page, "Prompt changes awaiting review": a legacy refinement cycle's
  suggestions are listed and Approve writes them into a new prompt version.
- Prompt editor, "Your edge cases": the saved prompt's labels sit beside the
  human's, and "Revise prompt with these cases" saves a revised prompt that
  the editor then shows.

No LLM runs: the labeler and revision model are stubbed on the in-process
manager (FlaskTestServer shares the singleton).

    pytest tests/selenium/test_solo_mode/test_solo_review_panels.py -v
"""

import json
import os
import shutil
import time
import unittest
from datetime import datetime
from unittest.mock import MagicMock

import pytest
import yaml
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port


def _manager():
    from potato.solo_mode.manager import get_solo_mode_manager
    return get_solo_mode_manager()


@pytest.mark.selenium
class TestSoloReviewPanels(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        tests_dir = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
        cls.test_dir = os.path.join(tests_dir, "output", "selenium_solo_review_panels")
        os.makedirs(os.path.join(cls.test_dir, "data"), exist_ok=True)
        with open(os.path.join(cls.test_dir, "data", "items.json"), "w") as f:
            json.dump([{"id": f"t_{i}", "text": f"Item {i}."} for i in range(5)], f)
        config = {
            'task_dir': '.',
            'annotation_task_name': 'solo_review_panels',
            'output_annotation_dir': 'annotations',
            'solo_mode': {
                'enabled': True,
                'labeling_models': [{'endpoint_type': 'ollama', 'model': 'stub',
                                     'endpoint_url': 'http://127.0.0.1:1'}],
                'revision_models': [{'endpoint_type': 'ollama', 'model': 'stub',
                                     'endpoint_url': 'http://127.0.0.1:1'}],
                'state_dir': 'solo_state',
                'refinement_loop': {'enabled': True, 'trigger_interval': 1000,
                                    'refinement_strategy': 'focused_edit',
                                    'auto_apply_suggestions': False},
            },
            'data_files': ['data/items.json'],
            'item_properties': {'id_key': 'id', 'text_key': 'text'},
            'annotation_schemes': [{'name': 'sentiment', 'annotation_type': 'radio',
                                    'description': 'Sentiment',
                                    'labels': [{'name': 'positive'}, {'name': 'negative'},
                                               {'name': 'neutral'}]}],
            'user_config': {'allow_no_password': True},
        }
        path = os.path.join(cls.test_dir, "config.yaml")
        with open(path, "w") as f:
            yaml.dump(config, f)
        cls.server = FlaskTestServer(port=find_free_port(preferred_port=9384),
                                     debug=False, config_file=path)
        assert cls.server.start_server(), "Flask server did not start"
        cls.server._wait_for_server_ready(timeout=15)
        opts = ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                    "--disable-gpu", "--window-size=1280,1000"):
            opts.add_argument(arg)
        cls.chrome_options = opts

    @classmethod
    def tearDownClass(cls):
        cls.server.stop_server()
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        self.driver.get(f"{self.server.base_url}/")
        WebDriverWait(self.driver, 10).until(
            EC.presence_of_element_located((By.ID, "login-email")))
        self.driver.find_element(By.ID, "login-email").send_keys(f"owner_{time.time()}")
        self.driver.find_element(By.CSS_SELECTOR, "#login-content form").submit()
        time.sleep(0.5)
        mgr = _manager()
        if mgr.current_prompt_version == 0:
            mgr.create_prompt_version('Classify sentiment.', 'user')
        # Stubs installed by a test are taken back out so the next test's
        # pages (the status API serializes labeler stats) see the real ones.
        self._saved = (mgr._llm_labeling_thread, mgr.prompt_manager.__dict__.get(
            '_get_revision_endpoint'), mgr.phase_controller.state.current_phase)

    def tearDown(self):
        self.driver.quit()
        mgr = _manager()
        thread, reviser, phase = self._saved
        mgr._llm_labeling_thread = thread
        if reviser is None:
            mgr.prompt_manager.__dict__.pop('_get_revision_endpoint', None)
        mgr.phase_controller.state.current_phase = phase

    def _wait(self, cond, timeout=15):
        from selenium.common.exceptions import StaleElementReferenceException
        return WebDriverWait(self.driver, timeout,
                             ignored_exceptions=(StaleElementReferenceException,)).until(cond)

    def test_status_page_lists_and_approves_a_pending_cycle(self):
        mgr = _manager()
        mgr._pending_refinements.clear()
        mgr._pending_refinements.append({
            'kind': 'legacy_guidelines', 'cycle_number': 1, 'strategy': 'focused_edit',
            'suggestions': ['Hedged praise is neutral.', '<b>not markup</b>'],
            'prompt_version_before': mgr.current_prompt_version,
            'created_at': datetime.now().isoformat()})
        before = mgr.current_prompt_version

        self.driver.get(f"{self.server.base_url}/solo/status")
        section = self._wait(EC.visibility_of_element_located((By.ID, "pending-refinements")))
        items = [li.text for li in section.find_elements(By.CSS_SELECTOR, "li")]
        self.assertEqual(items, ['Hedged praise is neutral.', '<b>not markup</b>'])
        self.assertEqual(section.find_elements(By.CSS_SELECTOR, "li b"), [])

        section.find_element(By.CSS_SELECTOR, ".btn-approve").click()
        self._wait(EC.text_to_be_present_in_element(
            (By.ID, "pending-refinements-status"), f"Applied as prompt v{before + 1}"))
        self._wait(EC.invisibility_of_element_located((By.ID, "pending-refinements")))
        self.assertIn('Hedged praise is neutral.', mgr.get_current_prompt_text())
        # JavaScript errors only: the page shell's favicon 404 and codebook
        # 403 are network entries unrelated to this panel.
        logs = [e for e in self.driver.get_log('browser')
                if e['level'] == 'SEVERE' and e.get('source') != 'network']
        self.assertEqual(logs, [])

    def test_prompt_editor_shows_edge_cases_and_revises(self):
        from potato.solo_mode.edge_case_synthesizer import EdgeCase
        from potato.solo_mode.llm_labeler import LabelingResult
        from potato.solo_mode.phase_controller import SoloPhase

        mgr = _manager()
        synth = mgr.edge_case_synthesizer
        synth.edge_cases.clear()
        for cid, text, human in (('edge_0001', 'great, I guess', 'neutral'),
                                 ('edge_0002', 'I loved it', 'positive')):
            synth.edge_cases[cid] = EdgeCase(id=cid, text=text, boundary_labels=[],
                                             difficulty_reason='', which_aspect='')
            synth.record_label(cid, human)
        thread = MagicMock()
        thread._label_instance.side_effect = lambda iid, text, schema, prompt_override=None: \
            LabelingResult(instance_id=iid, schema_name='sentiment', label='positive',
                           confidence=0.9, uncertainty=0.1, reasoning='', prompt_version=0,
                           model_name='stub')
        mgr._llm_labeling_thread = thread
        reviser = MagicMock()
        reviser.query.return_value = {'prompt': 'Classify sentiment. Hedged praise is neutral.',
                                      'changes_made': ['hedging'], 'explanation': ''}
        mgr.prompt_manager._get_revision_endpoint = lambda: reviser
        mgr.phase_controller.state.current_phase = SoloPhase.PROMPT_VALIDATION
        mgr.start_edge_case_check()

        self.driver.get(f"{self.server.base_url}/solo/prompt")
        self._wait(EC.text_to_be_present_in_element(
            (By.ID, "ec-status"), "matched your label on 1 of 2"))
        rows = self.driver.find_elements(By.CSS_SELECTOR, "#ec-rows tr")
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(self.driver.find_elements(By.CSS_SELECTOR, "#ec-rows tr.ec-disagree")), 1)

        revise = self._wait(EC.element_to_be_clickable((By.ID, "ec-revise-btn")))
        revise.click()
        # The page reloads with the revised prompt in the editor.
        self._wait(lambda d: 'Hedged praise is neutral.' in
                   d.find_element(By.ID, "prompt").get_attribute("value"))
        sent = reviser.query.call_args[0][0]
        self.assertIn('great, I guess', sent)
        self.assertNotIn('I loved it', sent)
        self.assertEqual(mgr.get_current_prompt().created_by, 'llm_revision')
