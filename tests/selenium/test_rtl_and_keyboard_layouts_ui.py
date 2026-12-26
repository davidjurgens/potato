"""Right-to-left item text and shortcuts on non-Latin keyboard layouts.

An Arabic or Hebrew item in an English interface was laid out left to right:
the paragraph hugged the left edge and its closing punctuation sat on the
wrong side. Each paragraph now takes its direction from its own first letter.

Label shortcuts compare the key with a Latin letter, so on a Russian, Hebrew
or Arabic layout (where that key types "ф", "ש" or "ش") none fired.
keyboard-layout.js maps the key back from its physical position. The key is
sent through the DevTools protocol, which delivers a trusted event with the
key and code a Russian layout produces; send_keys cannot choose a layout.
"""

import io
import time
import unittest

import requests
from PIL import Image
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (
    cleanup_test_directory,
    create_test_config,
    create_test_data_file,
    create_test_directory,
)

ARABIC = "هذا نص عربي للتجربة!"
ENGLISH = "This line is English."
ITEMS = [
    {"id": "mixed", "text": f"{ARABIC}\n{ENGLISH}"},
    {"id": "second", "text": "Second item."},
]
SCHEMES = [
    {"annotation_type": "radio", "name": "sentiment", "description": "Sentiment",
     "labels": [{"name": "positive", "key_value": "a"},
                {"name": "negative", "key_value": "s"}]},
    {"annotation_type": "text", "name": "note", "description": "Note"},
]


class TestRtlAndKeyboardLayoutsUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.test_dir = create_test_directory("rtl_keyboard_layouts_ui")
        data_file = create_test_data_file(cls.test_dir, ITEMS)
        config_file = create_test_config(cls.test_dir, SCHEMES, data_files=[data_file])
        cls.port = find_free_port()
        cls.server = FlaskTestServer(port=cls.port, debug=False, config_file=config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)
        cls.chrome_options = ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                    "--disable-gpu", "--window-size=1100,900"):
            cls.chrome_options.add_argument(arg)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.stop_server()
        cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        self.user = f"rtl_{int(time.time() * 1000)}"
        d = self.driver
        d.get(f"{self.server.base_url}/")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.ID, "login-email")))
        d.find_element(By.ID, "login-email").send_keys(self.user)
        pw = d.find_elements(By.ID, "login-pass")
        if pw:
            pw[0].send_keys("pw")
        d.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(d, 15).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "#text-content")))

    def tearDown(self):
        self.driver.quit()

    def _line_box(self, needle):
        """Left and right of the rendered line holding `needle`, against the
        text box's own content edges."""
        return self.driver.execute_script("""
            var box = document.getElementById('text-content');
            var walker = document.createTreeWalker(box, NodeFilter.SHOW_TEXT);
            var node, at = -1;
            while ((node = walker.nextNode())) {
                at = node.data.indexOf(arguments[0]);
                if (at >= 0) break;
            }
            var r = document.createRange();
            r.setStart(node, at);
            r.setEnd(node, at + arguments[0].length);
            var line = r.getBoundingClientRect();
            var outer = box.getBoundingClientRect();
            var cs = getComputedStyle(box);
            return {
                fromLeft: line.left - outer.left - parseFloat(cs.paddingLeft),
                fromRight: outer.right - parseFloat(cs.paddingRight) - line.right,
            };""", needle)

    def test_each_paragraph_takes_its_own_direction(self):
        arabic = self._line_box(ARABIC)
        english = self._line_box(ENGLISH)
        # The Arabic paragraph starts at the right edge, the English one at the
        # left, in the same item.
        self.assertLess(arabic["fromRight"], 2, arabic)
        self.assertGreater(arabic["fromLeft"], 100, arabic)
        self.assertLess(english["fromLeft"], 2, english)
        self.assertGreater(english["fromRight"], 100, english)

    def test_arabic_typed_into_a_text_answer_starts_at_the_right(self):
        d = self.driver
        field = d.find_element(By.CSS_SELECTOR, "form#note textarea, form#note input[type='text']")
        field.click()
        field.send_keys("مرحبا")
        # Where the typed text is drawn, read from the field's own pixels:
        # the columns with ink, against the field's width.
        d.execute_script("arguments[0].style.caretColor = 'transparent';", field)
        image = Image.open(io.BytesIO(field.screenshot_as_png)).convert("L")
        width, height = image.size
        pixels = image.load()
        background = pixels[width // 2, 2]
        inked = [x for x in range(3, width - 3)
                 if any(abs(pixels[x, y] - background) > 60 for y in range(3, height - 3))]
        self.assertTrue(inked, "no text drawn in the field")
        gap_left, gap_right = inked[0], width - inked[-1]
        direction = "rtl" if gap_right < gap_left else "ltr"
        self.assertEqual(direction, "rtl")

    def test_page_lists_the_keys_its_schemes_configure(self):
        keys = self.driver.execute_script("return window.potatoBoundKeys;")
        self.assertIn("a", keys)
        self.assertIn("s", keys)

    def _press_russian(self, key, code, vk):
        for kind in ("rawKeyDown", "keyUp"):
            self.driver.execute_cdp_cmd("Input.dispatchKeyEvent", {
                "type": kind, "key": key, "code": code,
                "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk,
            })

    def test_label_shortcut_fires_on_a_russian_layout(self):
        d = self.driver
        d.execute_script("document.activeElement && document.activeElement.blur();")
        self._press_russian("ф", "KeyA", 65)   # the A key on a Russian layout
        WebDriverWait(d, 5).until(lambda drv: drv.execute_script(
            "var r = document.querySelector('input[type=radio][data-key=\"a\"]');"
            "return r && r.checked;"))
        time.sleep(1.5)   # save debounce
        cookies = {c["name"]: c["value"] for c in d.get_cookies()}
        stored = requests.get(f"{self.server.base_url}/get_annotations",
                              params={"instance_id": "mixed"}, cookies=cookies, timeout=10)
        self.assertEqual(stored.status_code, 200)
        self.assertIn("positive", stored.text)

        # Next and back: the choice is drawn from what the server stored.
        d.find_element(By.ID, "next-btn").click()
        WebDriverWait(d, 10).until(lambda drv: drv.execute_script(
            "return document.getElementById('instance_id').value") == "second")
        d.find_element(By.ID, "prev-btn").click()
        WebDriverWait(d, 10).until(lambda drv: drv.execute_script(
            "return document.getElementById('instance_id').value") == "mixed")
        self.assertTrue(d.execute_script(
            "return document.querySelector('input[type=radio][data-key=\"a\"]').checked;"))


class TestRtlInterfaceUI(unittest.TestCase):
    """With html_dir: rtl every paragraph keeps the interface's direction:
    an Arabic item that opens with a Latin brand name stays right to left."""

    ITEM = "iPhone الجديد وصل اليوم إلى المتاجر."

    @classmethod
    def setUpClass(cls):
        cls.test_dir = create_test_directory("rtl_interface_ui")
        data_file = create_test_data_file(cls.test_dir, [{"id": "brand", "text": cls.ITEM}])
        config_file = create_test_config(
            cls.test_dir, SCHEMES[:1], data_files=[data_file],
            additional_config={"ui_language": {"html_lang": "ar", "html_dir": "rtl"}})
        cls.port = find_free_port()
        cls.server = FlaskTestServer(port=cls.port, debug=False, config_file=config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)
        cls.chrome_options = ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                    "--disable-gpu", "--window-size=1100,900"):
            cls.chrome_options.add_argument(arg)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.stop_server()
        cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        d = self.driver
        d.get(f"{self.server.base_url}/")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.ID, "login-email")))
        d.find_element(By.ID, "login-email").send_keys(f"rtlui_{int(time.time() * 1000)}")
        pw = d.find_elements(By.ID, "login-pass")
        if pw:
            pw[0].send_keys("pw")
        d.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(d, 15).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "#text-content")))

    def tearDown(self):
        self.driver.quit()

    def test_arabic_item_opening_with_a_latin_word_stays_right_to_left(self):
        self.assertEqual(self.driver.execute_script(
            "return document.documentElement.dir;"), "rtl")
        box = TestRtlAndKeyboardLayoutsUI._line_box(self, self.ITEM)
        self.assertLess(box["fromRight"], 2, box)
        self.assertGreater(box["fromLeft"], 100, box)

    def test_headings_and_arrows_follow_the_page(self):
        """Scheme titles were pinned left and Next's arrow pointed right in
        a right-to-left interface."""
        d = self.driver
        gap = d.execute_script("""
            var t = document.querySelector('.shadcn-radio-title');
            var r = document.createRange(); r.selectNodeContents(t);
            var text = r.getBoundingClientRect();
            var box = t.closest('form, fieldset').getBoundingClientRect();
            return {right: box.right - text.right, left: text.left - box.left};""")
        self.assertLess(gap["right"], gap["left"], gap)
        flipped = d.execute_script(
            "return getComputedStyle(document.querySelector('#next-btn .fa-arrow-right')).transform;")
        self.assertTrue(flipped.startswith("matrix(-1"), flipped)


class TestRtlSpansUI(unittest.TestCase):
    """Span annotation on right-to-left text: a double-clicked Arabic word,
    and a number inside a Hebrew sentence, are stored as exactly that text,
    drawn over that word, and drawn there again after Next and Previous."""

    ARABIC = "قال وزير الاقتصاد في مؤتمر صحفي عقد في القاهرة صباح اليوم."
    HEBREW = "המחיר של Apple עלה ב-15% בשנת 2026, אמר המנכ״ל."

    @classmethod
    def setUpClass(cls):
        cls.test_dir = create_test_directory("rtl_spans_ui")
        data_file = create_test_data_file(cls.test_dir, [
            {"id": "ar", "text": cls.ARABIC}, {"id": "he", "text": cls.HEBREW}])
        config_file = create_test_config(cls.test_dir, [
            {"annotation_type": "span", "name": "ner", "description": "Entities",
             "labels": ["place", "number"]}], data_files=[data_file])
        cls.port = find_free_port()
        cls.server = FlaskTestServer(port=cls.port, debug=False, config_file=config_file)
        assert cls.server.start_server(), "Failed to start Flask server"
        cls.server._wait_for_server_ready(timeout=15)
        cls.chrome_options = ChromeOptions()
        for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage",
                    "--disable-gpu", "--window-size=1100,900"):
            cls.chrome_options.add_argument(arg)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "server"):
            cls.server.stop_server()
        cleanup_test_directory(cls.test_dir)

    def setUp(self):
        self.driver = webdriver.Chrome(options=self.chrome_options)
        d = self.driver
        d.get(f"{self.server.base_url}/")
        WebDriverWait(d, 10).until(EC.presence_of_element_located((By.ID, "login-email")))
        d.find_element(By.ID, "login-email").send_keys(f"rtlspan_{int(time.time() * 1000)}")
        pw = d.find_elements(By.ID, "login-pass")
        if pw:
            pw[0].send_keys("pw")
        d.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
        WebDriverWait(d, 15).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "#text-content")))

    def tearDown(self):
        self.driver.quit()

    def _word_box(self, word):
        return self.driver.execute_script("""
            var node = [].find.call(document.getElementById('text-content').childNodes,
                                    function (n) { return n.nodeType === 3; });
            var at = node.data.indexOf(arguments[0]);
            var r = document.createRange();
            r.setStart(node, at); r.setEnd(node, at + arguments[0].length);
            var b = r.getBoundingClientRect();
            return {x: b.left + b.width / 2, y: b.top + b.height / 2,
                    left: b.left, right: b.right};""", word)

    def _mark(self, label, word):
        from selenium.webdriver.common.action_chains import ActionChains
        d = self.driver
        d.find_element(By.CSS_SELECTOR, f'input[type="checkbox"][value="{label}"], '
                                        f'input[type="checkbox"][name*="{label}"]').click()
        box = self._word_box(word)
        body = d.find_element(By.TAG_NAME, "body")
        size = body.rect
        ActionChains(d).move_to_element_with_offset(
            body, int(box["x"] - size["width"] / 2), int(box["y"] - size["height"] / 2)
        ).double_click().perform()
        time.sleep(1.5)

    def _stored(self, instance_id):
        cookies = {c["name"]: c["value"] for c in self.driver.get_cookies()}
        data = requests.get(f"{self.server.base_url}/get_annotations",
                            params={"instance_id": instance_id}, cookies=cookies, timeout=10).json()
        text = self.ARABIC if instance_id == "ar" else self.HEBREW
        import re
        out = []
        for key in data.get("span_annotations", {}):
            m = re.search(r"start:(\d+), end:(\d+)", key)
            out.append(text[int(m.group(1)):int(m.group(2))])
        return out

    def _drawn_over(self, word):
        """True when a span box covers the middle of ``word`` on screen."""
        box = self._word_box(word)
        return self.driver.execute_script("""
            var x = arguments[0], y = arguments[1];
            return [].some.call(document.querySelectorAll('#span-overlays .span-highlight-segment'),
                function (s) { var b = s.getBoundingClientRect();
                               return b.left <= x && x <= b.right && b.top <= y && y <= b.bottom; });
            """, box["x"], box["y"])

    def test_spans_on_right_to_left_text(self):
        d = self.driver
        self._mark("place", "القاهرة")
        self.assertEqual(self._stored("ar"), ["القاهرة"])
        self.assertTrue(self._drawn_over("القاهرة"))

        d.find_element(By.ID, "next-btn").click()
        WebDriverWait(d, 10).until(lambda drv: drv.execute_script(
            "return document.getElementById('instance_id').value") == "he")
        self._mark("number", "2026")
        self.assertEqual(self._stored("he"), ["2026"])
        self.assertTrue(self._drawn_over("2026"))
        self.assertFalse(self._drawn_over("Apple"))

        d.find_element(By.ID, "prev-btn").click()
        WebDriverWait(d, 10).until(lambda drv: drv.execute_script(
            "return document.getElementById('instance_id').value") == "ar")
        WebDriverWait(d, 10).until(lambda drv: self._drawn_over("القاهرة"))
        self.assertFalse(self._drawn_over("وزير"))


if __name__ == "__main__":
    unittest.main()
