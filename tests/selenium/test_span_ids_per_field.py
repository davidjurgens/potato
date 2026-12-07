"""Spans in two instance_display fields with the same label and offsets.

Span ids were {schema}_{label}_{start}_{end} with no field, so "Budget" at
0-6 in both a source and a target document got one id. span_link's picker
then treated the second click as the first span again and deselected it, so
the two could not be linked, and deleting either removed both from the page.
These tests drive the real gestures (double-click to highlight, click to
pick, click Create Link) and check what the server stored.
"""

import json
import os
import time

import pytest
import requests
import yaml
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port

pytestmark = pytest.mark.core

DATA = [
    {"id": "pair_0", "source_doc": "Budget approved by the council.",
     "target_doc": "Budget approuve par le conseil."},
    {"id": "pair_1", "source_doc": "Rail service resumes.",
     "target_doc": "Le service reprend."},
]


def _write_config(test_dir):
    os.makedirs(os.path.join(test_dir, "data"), exist_ok=True)
    with open(os.path.join(test_dir, "data", "pairs.json"), "w") as f:
        json.dump(DATA, f)
    config = {
        "annotation_task_name": "Span ids per field",
        "task_dir": os.path.abspath(test_dir),
        "output_annotation_dir": os.path.join(os.path.abspath(test_dir), "annotation_output"),
        "data_files": [os.path.join(os.path.abspath(test_dir), "data", "pairs.json")],
        "item_properties": {"id_key": "id", "text_key": "source_doc"},
        "user_config": {"allow_all_users": True, "users": []},
        "authentication": {"method": "in_memory"},
        "require_password": False,
        "secret_key": "test-secret-key",
        "alert_time_each_instance": 10000000,
        "instance_display": {
            "layout": {"direction": "horizontal"},
            "fields": [
                {"key": "source_doc", "type": "text", "label": "Source", "span_target": True},
                {"key": "target_doc", "type": "text", "label": "Target", "span_target": True},
            ],
        },
        "annotation_schemes": [
            {"annotation_type": "span", "name": "segments",
             "description": "Mark aligned segments",
             "labels": [{"name": "SEGMENT", "color": "#3b82f6"}]},
            {"annotation_type": "span_link", "name": "alignment",
             "description": "Link aligned segments", "span_schema": "segments",
             "link_types": [{"name": "ALIGNED", "directed": True,
                             "allowed_source_labels": ["SEGMENT"],
                             "allowed_target_labels": ["SEGMENT"]}]},
        ],
    }
    path = os.path.join(test_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.safe_dump(config, f)
    return path


class TestSpanIdsPerField:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        test_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                                "output", "span_ids_per_field")
        server = FlaskTestServer(port=find_free_port(preferred_port=9061),
                                 config_file=_write_config(test_dir))
        assert server.start_server(), "server did not start"
        request.cls.server = server
        yield server
        server.stop_server()

    @pytest.fixture(autouse=True)
    def driver(self, request):
        opts = Options()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                    "--window-size=1400,1000"):
            opts.add_argument(arg)
        driver = webdriver.Chrome(options=opts)
        driver.get(f"{self.server.base_url}/")
        WebDriverWait(driver, 10).until(
            EC.visibility_of_element_located((By.ID, "login-email")))
        driver.find_element(By.ID, "login-email").send_keys(
            f"aligner_{time.time_ns()}")
        driver.find_element(By.CSS_SELECTOR, "#login-content form").submit()
        WebDriverWait(driver, 15).until(
            EC.visibility_of_element_located((By.ID, "main-content")))
        time.sleep(1.5)
        request.cls.driver = driver
        yield driver
        driver.quit()

    # -- gestures ---------------------------------------------------------

    def _first_word_offset(self, field):
        """Offset of the first word's centre from the field element's centre."""
        return self.driver.execute_script("""
            const el = document.getElementById('text-content-' + arguments[0]);
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let node = walker.nextNode();
            while (node && !node.textContent.trim()) node = walker.nextNode();
            const lead = node.textContent.length - node.textContent.trimStart().length;
            const r = document.createRange();
            r.setStart(node, lead); r.setEnd(node, lead + 3);
            const w = r.getBoundingClientRect(), b = el.getBoundingClientRect();
            return [Math.round(w.left + w.width / 2 - (b.left + b.width / 2)),
                    Math.round(w.top + w.height / 2 - (b.top + b.height / 2))];
        """, field)

    def _wait(self, condition, message, timeout=10):
        return WebDriverWait(self.driver, timeout).until(
            lambda d: condition(), message)

    def _settled(self, el):
        """Wait until ``el`` stops moving: a slot filling above it shifts the
        text, and a click aimed before the shift lands on the wrong word."""
        last = [None]

        def still():
            rect = self.driver.execute_script(
                "const r = arguments[0].getBoundingClientRect();"
                "return [r.left, r.top, r.width, r.height];", el)
            same = rect == last[0]
            last[0] = rect
            return same
        self._wait(still, "the field kept moving")

    def _at_first_word(self, field):
        el = self.driver.find_element(By.ID, f"text-content-{field}")
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", el)
        self._settled(el)
        dx, dy = self._first_word_offset(field)
        return ActionChains(self.driver).move_to_element_with_offset(el, dx, dy)

    def _highlight_first_word(self, field):
        before = len(self._overlay_ids())
        self._at_first_word(field).double_click().perform()
        self._wait(lambda: len(self._overlay_ids()) > before,
                   f"double-clicking the first word of {field} made no span")

    def _picked_count(self):
        return (self.driver.execute_script(
            "const e = document.getElementById('alignment_selected_spans');"
            "return e ? e.textContent : '';") or "").count("Budget")

    def _pick_first_word(self, field):
        before = self._picked_count()
        self._at_first_word(field).click().perform()
        self._wait(lambda: self._picked_count() > before,
                   f"clicking the first word of {field} filled no link slot")

    def _choose_label(self):
        box = self.driver.find_element(
            By.CSS_SELECTOR, 'input[type="checkbox"][name*="span_label"]')
        if not box.is_selected():
            self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", box)
            box.click()
            time.sleep(0.3)

    def _spans_on_server(self):
        session = requests.Session()
        for c in self.driver.get_cookies():
            session.cookies.set(c["name"], c["value"])
        spans = session.get(
            f"{self.server.base_url}/api/spans/pair_0").json().get("spans", [])
        return {s.get("target_field"): s.get("id") for s in spans}

    def _links_on_server(self):
        session = requests.Session()
        for c in self.driver.get_cookies():
            session.cookies.set(c["name"], c["value"])
        return session.get(
            f"{self.server.base_url}/api/links/pair_0").json().get("links", [])

    def _instance_id(self):
        # One script call: an element handle races the page swap.
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id');"
            "return e ? e.value : null;")

    def _overlay_ids(self):
        return self.driver.execute_script(
            "return [...document.querySelectorAll('.span-overlay-pure')]"
            ".map(e => e.dataset.annotationId)")

    # -- tests ------------------------------------------------------------

    def test_same_word_in_both_fields_gets_two_ids(self):
        self._choose_label()
        self._highlight_first_word("source_doc")
        self._highlight_first_word("target_doc")

        overlay_ids = self._overlay_ids()
        assert len(overlay_ids) == 2 and len(set(overlay_ids)) == 2, overlay_ids
        both = {
            "source_doc": "segments_SEGMENT_source_doc_0_6",
            "target_doc": "segments_SEGMENT_target_doc_0_6",
        }
        try:
            self._wait(lambda: self._spans_on_server() == both,
                       "the two spans did not reach the server")
        except Exception:
            raise AssertionError(self._spans_on_server())

    def test_the_two_spans_can_be_linked_and_the_link_survives_navigation(self):
        self._choose_label()
        self._highlight_first_word("source_doc")
        self._highlight_first_word("target_doc")

        radio_label = self.driver.find_element(
            By.CSS_SELECTOR, "label.span-link-type-label")
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", radio_label)
        radio_label.click()
        self._wait(lambda: self.driver.find_element(
            By.ID, "alignment_selected_spans").is_displayed(),
            "choosing the link type did not open the link picker")
        self._pick_first_word("source_doc")
        self._pick_first_word("target_doc")

        picked = self.driver.find_element(By.ID, "alignment_selected_spans").text
        assert picked.count("Budget") == 2, picked

        create = self.driver.find_element(
            By.XPATH, "//div[contains(@class,'span-link-container')]"
                      "//button[contains(normalize-space(.),'Create Link')]")
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", create)
        create.click()
        self._wait(lambda: self._links_on_server(),
                   "Create Link stored no link on the server")

        # Leave link mode the way an annotator does, then Next and Previous.
        ActionChains(self.driver).send_keys(Keys.ESCAPE).perform()
        # Navigation is not under test here; click it the way the other
        # persistence tests do.
        for button_id in ("next-btn", "prev-btn"):
            shown = self._instance_id()
            self.driver.execute_script(
                "document.getElementById(arguments[0]).click()", button_id)
            self._wait(lambda: self._instance_id() not in (None, shown),
                       f"{button_id} did not change the instance")

        def listed():
            return self.driver.execute_script(
                "const e = document.querySelector('.span-link-container');"
                "return e ? e.innerText : '';") or ""
        try:
            self._wait(lambda: "ALIGNED" in listed()
                       and listed().count("Budget") >= 2,
                       "the link was not listed after Next and Previous")
        except Exception:
            raise AssertionError(listed())

    def test_deleting_one_leaves_the_other(self):
        self._choose_label()
        self._highlight_first_word("source_doc")
        self._highlight_first_word("target_doc")

        self._wait(lambda: len(self._spans_on_server()) == 2,
                   "the two spans did not reach the server")
        # Find and click in one script call: the overlays are redrawn when a
        # save returns, and a handle found before the redraw goes stale.
        self._wait(lambda: self.driver.execute_script(
            "const b = document.querySelector('.span-overlay-pure"
            "[data-annotation-id=\"segments_SEGMENT_source_doc_0_6\"] "
            ".span-delete-btn'); if (!b) return false; b.click(); return true;"),
            "the source span has no delete button")
        target_only = {"target_doc": "segments_SEGMENT_target_doc_0_6"}
        try:
            self._wait(lambda: self._spans_on_server() == target_only,
                       "the delete did not reach the server")
        except Exception:
            raise AssertionError(self._spans_on_server())

        assert self._overlay_ids() == ["segments_SEGMENT_target_doc_0_6"]

    def test_spans_redrawn_in_link_mode_can_still_be_picked(self):
        """A save that returns after the annotator chose a link type redraws
        every overlay in the field containers. The redrawn overlays must be
        clickable too, or the pick lands on the text beneath and fills no slot.

        The scheduled run of 2026-12-07 failed here: the second highlight's
        save came back after the link type was chosen. Redrawing on purpose
        makes that ordering certain instead of a matter of timing."""
        self._choose_label()
        self._highlight_first_word("source_doc")
        self._highlight_first_word("target_doc")
        self._wait(lambda: len(self._spans_on_server()) == 2,
                   "the two spans did not reach the server")

        radio_label = self.driver.find_element(
            By.CSS_SELECTOR, "label.span-link-type-label")
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", radio_label)
        radio_label.click()
        self._wait(lambda: self.driver.find_element(
            By.ID, "alignment_selected_spans").is_displayed(),
            "choosing the link type did not open the link picker")

        # What span-core does when /api/spans answers.
        self.driver.execute_script("window.spanManager.renderSpans()")

        self._pick_first_word("source_doc")
        # A second save between the two picks: the first pick stays marked.
        self.driver.execute_script("window.spanManager.renderSpans()")
        assert self.driver.execute_script(
            "const o = document.querySelector('.span-overlay-pure"
            "[data-annotation-id=\"segments_SEGMENT_source_doc_0_6\"]');"
            "return !!o && o.classList.contains('link-selected');"), \
            "the redraw dropped the mark on the span already picked"
        self._pick_first_word("target_doc")
        picked = self.driver.find_element(By.ID, "alignment_selected_spans").text
        assert picked.count("Budget") == 2, picked
