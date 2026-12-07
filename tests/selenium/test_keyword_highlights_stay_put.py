"""Admin keyword highlights stay on the page, and stay out of links.

Keyword highlights are drawn with the AI-suggestion overlay class for their
bordered look. Two things treated them as AI suggestions:

- The AI assistant clears its suggestions on every click outside the text, and
  took the keywords with it. Choosing an answer removed every keyword from the
  page until the next save or item, while the behavioural record still listed
  them as shown.
- span_link, event annotation and coreference each accepted any overlay with
  that class, so clicking a keyword-only word filled a link slot, an event
  trigger or a coreference selection with ``keyword_<start>_<end>_<time>``, an
  id that names no stored span. They now share one selector for overlays that
  stand for a stored span (static/span-selectors.js).
"""

import json
import os
import time

import pytest
import yaml
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port

pytestmark = pytest.mark.core

TEXT = "I love the food but the service was slow."


def _write_config(test_dir, schemes, keyword_schema):
    test_dir = os.path.abspath(test_dir)
    os.makedirs(os.path.join(test_dir, "data"), exist_ok=True)
    with open(os.path.join(test_dir, "data", "items.json"), "w") as f:
        json.dump([{"id": "item_0", "text": TEXT},
                   {"id": "item_1", "text": "The room was fine."}], f)
    with open(os.path.join(test_dir, "data", "keywords.tsv"), "w") as f:
        f.write(f"Word\tLabel\tSchema\nlove\tpositive\t{keyword_schema}\n")
    config = {
        "annotation_task_name": f"Keyword highlights stay put {os.path.basename(test_dir)}",
        "task_dir": test_dir,
        "output_annotation_dir": os.path.join(test_dir, "annotation_output"),
        "data_files": [os.path.join(test_dir, "data", "items.json")],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True, "users": []},
        "require_password": False,
        "secret_key": "test-secret-key",
        "alert_time_each_instance": 10000000,
        "keyword_highlights_file": os.path.join(test_dir, "data", "keywords.tsv"),
        "annotation_schemes": schemes,
    }
    path = os.path.join(test_dir, "config.yaml")
    with open(path, "w") as f:
        yaml.safe_dump(config, f)
    return path


SPANS = {"annotation_type": "span", "name": "sentiment",
         "description": "Mark sentiment phrases",
         "labels": [{"name": "positive"}, {"name": "negative"}]}


class _KeywordPage:
    """A page with one keyword highlight on 'love' and room for a span on 'food'."""

    NAME = None
    SCHEMES = None

    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        cls = request.cls
        test_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                                "output", f"keyword_highlights_{cls.NAME}")
        server = FlaskTestServer(port=find_free_port(preferred_port=9067),
                                 config_file=_write_config(test_dir, cls.SCHEMES, "sentiment"))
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
            f"keywords_{time.time_ns()}")
        driver.find_element(By.CSS_SELECTOR, "#login-content form").submit()
        WebDriverWait(driver, 15).until(
            EC.visibility_of_element_located((By.ID, "main-content")))
        request.cls.driver = driver
        self._wait(lambda: self._keyword_count() == 1,
                   "the keyword highlight for 'love' was never drawn")
        yield driver
        driver.quit()

    # -- helpers ----------------------------------------------------------

    def _wait(self, condition, message, timeout=10):
        return WebDriverWait(self.driver, timeout).until(
            lambda d: condition(), message)

    def _keyword_count(self):
        return self.driver.execute_script(
            "return document.querySelectorAll('.keyword-highlight-overlay').length")

    def _word_offset(self, word):
        """Offset of ``word``'s centre from the centre of #text-content."""
        return self.driver.execute_script("""
            const el = document.getElementById('text-content');
            const i = el.textContent.indexOf(arguments[0]);
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let node, seen = 0;
            while ((node = walker.nextNode()) && seen + node.length <= i) seen += node.length;
            const r = document.createRange();
            r.setStart(node, i - seen); r.setEnd(node, i - seen + arguments[0].length);
            const w = r.getBoundingClientRect(), b = el.getBoundingClientRect();
            return [Math.round(w.left + w.width / 2 - (b.left + b.width / 2)),
                    Math.round(w.top + w.height / 2 - (b.top + b.height / 2))];
        """, word)

    def _at_word(self, word):
        el = self.driver.find_element(By.ID, "text-content")
        dx, dy = self._word_offset(word)
        return ActionChains(self.driver).move_to_element_with_offset(el, dx, dy)

    def _keyword_covers(self, word):
        """Whether a keyword highlight segment is drawn over ``word``'s centre."""
        dx, dy = self._word_offset(word)
        return self.driver.execute_script("""
            const b = document.getElementById('text-content').getBoundingClientRect();
            const x = b.left + b.width / 2 + arguments[0], y = b.top + b.height / 2 + arguments[1];
            return [...document.querySelectorAll('.keyword-highlight-overlay .span-highlight-segment')]
                .some(s => { const r = s.getBoundingClientRect();
                             return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom; });
        """, dx, dy)

    def _highlight_food(self):
        box = self.driver.find_element(
            By.CSS_SELECTOR, 'input[type="checkbox"][name*="sentiment"]')
        box.click()
        self._at_word("food").double_click().perform()
        self._wait(lambda: self.driver.execute_script(
            "return document.querySelectorAll('.span-overlay-pure').length") == 1,
            "double-clicking 'food' made no span")

    def _click_keyword_love(self):
        # The click has to be on a drawn keyword, or what follows says nothing.
        self._wait(lambda: self._keyword_covers("love"),
                   "no keyword highlight drawn over 'love'")
        self._at_word("love").click().perform()
        time.sleep(0.5)


class TestSpanLinkPage(_KeywordPage):
    NAME = "span_link"
    SCHEMES = [
        SPANS,
        {"annotation_type": "radio", "name": "overall",
         "description": "Overall sentiment",
         "labels": ["positive", "negative", "mixed"]},
        {"annotation_type": "span_link", "name": "relation",
         "description": "Link related phrases", "span_schema": "sentiment",
         "link_types": [{"name": "RELATED", "directed": False}]},
    ]

    def _slots_text(self):
        return self.driver.execute_script(
            "const e = document.getElementById('relation_selected_spans');"
            "return e ? e.innerText : '';") or ""

    def test_choosing_an_answer_keeps_the_keyword_highlights(self):
        radio = self.driver.find_element(
            By.CSS_SELECTOR, 'input[type="radio"][name*="overall"]')
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", radio)
        radio.click()
        time.sleep(1)
        assert self._keyword_count() == 1, "choosing an answer removed the keyword"

        ActionChains(self.driver).move_to_element_with_offset(
            self.driver.find_element(By.ID, "main-content"), 0, -5).click().perform()
        time.sleep(1)
        assert self._keyword_count() == 1, "a click on the page removed the keyword"

    def test_a_keyword_cannot_fill_a_link_slot(self):
        self._highlight_food()
        label = self.driver.find_element(By.CSS_SELECTOR, "label.span-link-type-label")
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", label)
        label.click()
        self._wait(lambda: "SPAN 1" in self._slots_text(),
                   "choosing the link type did not open the link picker")

        self._click_keyword_love()
        assert "love" not in self._slots_text(), self._slots_text()
        assert self.driver.execute_script(
            "return Object.values(window.spanLinkManagers)"
            ".flatMap(m => m.selectedSpans.map(s => s.id))") == []

        # A stored span still drops into a slot.
        self._at_word("food").click().perform()
        self._wait(lambda: "food" in self._slots_text(),
                   "clicking the 'food' span filled no slot")


class TestEventPage(_KeywordPage):
    NAME = "event"
    SCHEMES = [
        SPANS,
        {"annotation_type": "event_annotation", "name": "events",
         "description": "Events", "span_schema": "sentiment",
         "event_types": [{"type": "REVIEW",
                          "arguments": [{"role": "aspect", "required": False}]}]},
    ]

    def _trigger_id(self):
        return self.driver.execute_script(
            "const m = window.eventAnnotationManagers.events;"
            "return m.triggerSpan ? m.triggerSpan.id : null;")

    def test_a_keyword_cannot_be_an_event_trigger(self):
        self._highlight_food()
        label = self.driver.find_element(By.CSS_SELECTOR, "label.event-type-label")
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'})", label)
        label.click()
        self._wait(lambda: self.driver.execute_script(
            "return window.eventAnnotationManagers.events.state") == "select_trigger",
            "choosing the event type did not start trigger selection")

        self._click_keyword_love()
        assert self._trigger_id() is None, self._trigger_id()

        self._at_word("food").click().perform()
        self._wait(lambda: self._trigger_id() == "sentiment_positive_11_15",
                   "clicking the 'food' span did not make it the trigger")


class TestCoreferencePage(_KeywordPage):
    NAME = "coreference"
    SCHEMES = [
        SPANS,
        {"annotation_type": "coreference", "name": "coref",
         "description": "Group mentions into chains", "span_schema": "sentiment",
         "allow_singletons": True},
    ]

    def _selected(self):
        return self.driver.execute_script(
            "return document.querySelector('.coref-container')"
            "._coreferenceManager.selectedSpanIds.slice();")

    def test_a_keyword_cannot_be_a_mention(self):
        self._highlight_food()

        self._click_keyword_love()
        assert self._selected() == [], self._selected()

        self._at_word("food").click().perform()
        self._wait(lambda: self._selected() == ["sentiment_positive_11_15"],
                   "clicking the 'food' span did not select it")
