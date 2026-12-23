"""
music_score in a real browser, on the music-score example, after a real
`potato vendor fetch verovio` into a vendor directory under tests/output:

* a click and a Shift-click select a run of notes, a digit labels it, the
  server stores the exact answer, and after navigating away and back the
  list, the coloured notes and the hidden value are all back;
* the keyboard alone moves, extends, selects a measure and labels, and the
  arrows do not change the item;
* a Shift-click from one staff to another selects that time span on both;
* a selection can be commented, relabelled and deleted, and ids are not
  reused;
* a score Verovio cannot read does not trap a required item, and a viewer
  that fails to load stores nothing;
* with audio, a double-click plays from the note and the sounding notes are
  marked;
* the page fits a phone.
"""

import io
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import wave

import pytest
import yaml

pytest.importorskip("playwright.sync_api")

from tests.helpers.flask_test_setup import FlaskTestServer  # noqa: E402
from tests.helpers.mobile import layout_problems, mobile_page  # noqa: E402
from tests.helpers.test_utils import create_test_directory  # noqa: E402

pytestmark = pytest.mark.playwright

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLE = os.path.join(REPO, "examples", "advanced", "music-score")
IGNORE = shutil.ignore_patterns("annotation_output", "*.sqlite*", ".potato_cache", "layouts",
                                "__pycache__")
AUDIO_URL = "https://audio.example.test/scale.wav"
SCALE_ABC = "X:1\nT:Scale\nM:4/4\nL:1/4\nQ:1/4=120\nK:C\nC D E F | G A B c |]"


def _wav(seconds=5.0, rate=8000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(2000 * math.sin(2 * math.pi * 440 * i / rate)))
                               for i in range(int(seconds * rate))))
    return buf.getvalue()


WAV = _wav()


def _serve_audio(route):
    """The recording, with byte ranges as a file server sends them: a
    media element cannot seek in a response that ignores Range."""
    rng = route.request.headers.get("range", "")
    headers = {"Content-Type": "audio/wav", "Accept-Ranges": "bytes"}
    if rng.startswith("bytes="):
        start, _, end = rng[6:].partition("-")
        start = int(start or 0)
        end = int(end) if end else len(WAV) - 1
        headers["Content-Range"] = f"bytes {start}-{end}/{len(WAV)}"
        route.fulfill(status=206, body=WAV[start:end + 1], headers=headers)
    else:
        route.fulfill(status=200, body=WAV, headers=headers)


@pytest.fixture(scope="module")
def server():
    vendor = create_test_directory("verovio_vendor_ui")
    fetch = subprocess.run([sys.executable, "-m", "potato.vendoring.cli", "fetch", "verovio"],
                           capture_output=True, text=True, cwd=REPO, timeout=600,
                           env=dict(os.environ, POTATO_VENDOR_DIR=vendor))
    if fetch.returncode != 0:
        pytest.skip(f"could not fetch Verovio: {fetch.stderr[-300:]}")
    old = os.environ.get("POTATO_VENDOR_DIR")
    os.environ["POTATO_VENDOR_DIR"] = vendor
    work = os.path.join(create_test_directory("music_score_ui"), "project")
    if os.path.exists(work):
        shutil.rmtree(work)
    shutil.copytree(EXAMPLE, work, ignore=IGNORE)
    data_path = os.path.join(work, "data", "scores.json")
    with open(data_path) as f:
        items = json.load(f)
    items += [
        {"id": "broken", "title": "Not music", "score": "this is not a score"},
        {"id": "with-audio", "title": "A scale with a recording", "score": SCALE_ABC, "audio": AUDIO_URL},
    ]
    with open(data_path, "w") as f:
        json.dump(items, f)
    cfg_path = os.path.join(work, "config.yaml")
    with open(cfg_path) as f:
        cfg = yaml.safe_load(f)
    cfg["annotation_schemes"][0]["audio_field"] = "audio"
    with open(cfg_path, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)
    srv = FlaskTestServer(config_file=cfg_path)
    if not srv.start():
        pytest.fail("could not start the music-score project")
    yield srv
    srv.stop()
    if old is None:
        os.environ.pop("POTATO_VENDOR_DIR", None)
    else:
        os.environ["POTATO_VENDOR_DIR"] = old


READY = "() => { const r = document.querySelector('.music-score-container'); " \
        "return r && r._msScore && r._msScore.notes.length > 0; }"


class Browser:
    def __init__(self, base_url, user, viewport=None):
        from playwright.sync_api import sync_playwright
        self.p = sync_playwright().start()
        self.browser = self.p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        self.page = self.browser.new_page(base_url=base_url,
                                          viewport=viewport or {"width": 1280, "height": 1100})
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.route(AUDIO_URL, _serve_audio)
        try:
            req = self.page.context.request
            req.post(f"{base_url}/register", form={"action": "signup", "email": user, "pass": "pass"})
            req.post(f"{base_url}/auth", form={"action": "login", "email": user, "pass": "pass"})
            self.page.goto("/annotate")
            self.wait_ready()
        except Exception:
            self.close()
            raise

    def wait_ready(self):
        self.page.wait_for_function(READY, timeout=30000)
        self.page.locator(".ms-stage").scroll_into_view_if_needed()

    def notes(self):
        return self.page.evaluate("document.querySelector('.music-score-container')._msScore.notes")

    def at(self, note_id):
        """Viewport pixel of the middle of a note's head."""
        return self.page.evaluate("""(id) => {
            const g = document.querySelector('.ms-stage g.note[id="' + id + '"]');
            const h = g.querySelector('.notehead') || g; const r = h.getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2]; }""", note_id)

    def staff_of(self, note_id):
        return self.page.evaluate("(id) => document.querySelector('.music-score-container')._msScore.info[id].staff",
                                  note_id)

    def hidden(self):
        raw = self.page.input_value(".music-score-container .annotation-data-input")
        return json.loads(raw) if raw else None

    def stored(self, instance_id):
        body = self.page.context.request.get(f"/get_annotations?instance_id={instance_id}").json()
        raw = (body.get("label_values") or {}).get("analysis", {}).get("_data")
        return json.loads(raw) if raw else None

    def instance(self):
        return self.page.input_value("#instance_id")

    def go(self, button, ready=True):
        before = self.instance()
        self.page.click(button)
        self.page.wait_for_function(
            "(old) => { const i = document.getElementById('instance_id'); return i && i.value && i.value !== old; }",
            arg=before)
        self.page.wait_for_load_state("networkidle")
        if ready:
            self.wait_ready()

    def to_item(self, instance_id):
        """Answer each required item on the way (an unreadable score answers
        itself) and go on to ``instance_id``."""
        while self.instance() != instance_id:
            self.page.wait_for_function(
                "() => { const r = document.querySelector('.music-score-container'); "
                "return r && r._msScore && (r._msScore.notes.length > 0 || "
                "r.querySelector('.ms-stage .ms-loading:not([role=status])')); }", timeout=30000)
            if self.page.evaluate("document.querySelector('.music-score-container')._msScore.notes.length"):
                self.page.mouse.click(*self.at(self.notes()[0]))
                self.page.keyboard.press("1")
            self.page.wait_for_timeout(1500)
            self.go("#next-btn", ready=False)
        self.page.wait_for_load_state("networkidle")

    def close(self):
        self.browser.close()
        self.p.stop()


def test_click_and_shift_click_label_a_run_that_survives_navigating_away_and_back(server):
    b = Browser(server.base_url, "ms_click")
    try:
        assert b.instance() == "phrase-g"
        notes = b.notes()
        assert len(notes) == 22
        b.page.mouse.click(*b.at(notes[0]))
        b.page.keyboard.down("Shift")
        b.page.mouse.click(*b.at(notes[11]))
        b.page.keyboard.up("Shift")
        assert b.page.text_content(".ms-selection") == "Selected: m. 1–5, 12 notes"
        b.page.keyboard.press("1")          # the stage has focus after a click
        want = {"id": "mus-1", "label": "phrase", "comment": "", "elements": notes[:12],
                "measures": ["1", "2", "3", "4", "5"], "start_ms": 0, "end_ms": 6000}
        assert b.hidden() == {"annotations": [want], "next_id": 2}
        b.page.wait_for_timeout(1500)
        assert b.stored("phrase-g") == {"annotations": [want], "next_id": 2}
        b.go("#next-btn")
        b.go("#prev-btn")
        assert b.instance() == "phrase-g"
        assert b.page.text_content(".ms-table th") == "m. 1–5, 12 notes"
        assert b.page.input_value(".ms-table .ms-select") == "phrase"
        coloured = b.page.evaluate("[...document.querySelectorAll('.ms-stage g.note.ms-labelled')].map(g => g.id)")
        assert sorted(coloured) == sorted(notes[:12])
        # Generated ids are the same on every load of the same text.
        assert b.notes() == notes
        assert b.hidden() == {"annotations": [want], "next_id": 2}
        assert not b.errors, b.errors
    finally:
        b.close()


def test_the_keyboard_alone_moves_extends_and_labels(server):
    b = Browser(server.base_url, "ms_keys")
    try:
        notes = b.notes()
        b.page.focus(".ms-stage")
        start = b.instance()
        for _ in range(20):
            b.page.keyboard.press("ArrowRight")
        assert b.instance() == start          # the arrows did not change the item
        assert b.page.text_content(".ms-status") == "C5, m. 8"
        b.page.keyboard.press("Shift+ArrowRight")
        b.page.keyboard.press("Shift+ArrowRight")
        assert b.page.text_content(".ms-selection") == "Selected: m. 8–9, 3 notes"
        b.page.keyboard.press("2")
        assert b.hidden()["annotations"][0]["elements"] == notes[19:22]
        assert b.hidden()["annotations"][0]["label"] == "PAC"
        # Escape clears, M takes the cursor's measure, Space adds one note.
        b.page.keyboard.press("ArrowLeft")
        b.page.keyboard.press("m")
        assert b.page.text_content(".ms-selection") == "Selected: m. 8, 3 notes"
        b.page.keyboard.press("Escape")
        assert b.page.text_content(".ms-selection") == "No notes selected."
        b.page.keyboard.press("Space")
        b.page.keyboard.press("ArrowLeft")
        b.page.keyboard.press("Space")
        assert b.page.evaluate("document.querySelector('.music-score-container')._msScore.selected") == notes[19:21]
        b.page.keyboard.press("4")
        assert [a["label"] for a in b.hidden()["annotations"]] == ["PAC", "HC"]
        # The digit labelled the notes; no other scheme or label took it.
        assert b.instance() == start
        assert not b.errors, b.errors
    finally:
        b.close()


def test_a_shift_click_across_staves_takes_that_span_on_both(server):
    b = Browser(server.base_url, "ms_staves")
    try:
        b.page.mouse.click(*b.at(b.notes()[0]))     # the first item is required
        b.page.keyboard.press("1")
        b.page.wait_for_timeout(1500)
        b.go("#next-btn")
        assert b.instance() == "two-staves-f"
        b.page.mouse.click(*b.at("m3s1n1"))
        b.page.keyboard.down("Shift")
        b.page.mouse.click(*b.at("m4s2n1"))     # the hollow whole note in the bass
        b.page.keyboard.up("Shift")
        assert b.page.evaluate("String(getSelection())") == ""
        # Only the selection and the cursor are boxed: Verovio's own stylesheet
        # strokes every rect by id, so an unstyled hit box would be outlined.
        boxes = b.page.evaluate("""() => [...document.querySelectorAll('.ms-stage g.note > rect.ms-hit')].map(r => {
            const c = getComputedStyle(r), g = r.parentNode;
            return [g.classList.contains('ms-sel'), g.classList.contains('ms-cursor'), c.stroke, c.fill]; })""")
        assert all(st == "none" and fill == "rgba(0, 0, 0, 0)" for sel, cur, st, fill in boxes if not sel and not cur)
        assert [st for sel, cur, st, fill in boxes if cur] == ["rgb(219, 39, 119)"]
        assert sum(1 for sel, cur, st, fill in boxes if sel and fill == "rgba(29, 78, 216, 0.16)") == 10
        b.page.keyboard.press("2")
        a = b.hidden()["annotations"][0]
        assert sorted(a["elements"]) == sorted(
            [f"m3s{s}n{k}" for s in (1, 2) for k in (1, 2, 3, 4)] + ["m4s1n1", "m4s2n1"])
        assert a["measures"] == ["3", "4"] and a["start_ms"] == 4000 and a["end_ms"] == 6000
        # Up and down cross the staves.
        b.page.keyboard.press("Escape")
        b.page.keyboard.press("ArrowDown")
        assert b.staff_of(b.page.evaluate("document.querySelector('.music-score-container')._msScore.cursor")) == 2
    finally:
        b.close()


def test_a_selection_is_commented_relabelled_and_deleted(server):
    b = Browser(server.base_url, "ms_edit")
    try:
        notes = b.notes()
        b.page.mouse.click(*b.at(notes[3]))
        b.page.click(".ms-palette [data-ms-label='HC']")
        b.page.fill(".ms-table .ms-comment", "I–V")
        b.page.select_option(".ms-table .ms-select", "IAC")
        assert b.hidden()["annotations"] == [{"id": "mus-1", "label": "IAC", "comment": "I–V",
                                              "elements": [notes[3]], "measures": ["2"],
                                              "start_ms": 1500, "end_ms": 1500}]
        b.page.click(".ms-table button:has-text('Delete')")
        assert b.hidden()["annotations"] == []
        b.page.mouse.click(*b.at(notes[4]))
        b.page.click(".ms-palette [data-ms-label='phrase']")
        assert b.hidden()["annotations"][0]["id"] == "mus-2"
        # Show selects the labelled notes again.
        b.page.click("[data-ms-action='clear']")
        b.page.click(".ms-table button:has-text('Show')")
        assert b.page.evaluate("document.querySelector('.music-score-container')._msScore.selected") == [notes[4]]
    finally:
        b.close()


def test_a_score_that_cannot_be_read_does_not_trap_a_required_item(server):
    b = Browser(server.base_url, "ms_trap")
    try:
        for _ in range(3):
            b.page.mouse.click(*b.at(b.notes()[0]))
            b.page.keyboard.press("1")
            b.page.wait_for_timeout(1500)
            b.go("#next-btn", ready=(_ < 2))
        assert b.instance() == "broken"
        b.page.wait_for_selector(".ms-stage .ms-loading:has-text('no score that can be read')")
        assert b.hidden()["unreadable"] == "verovio_could_not_read"
        b.page.wait_for_timeout(1500)
        assert b.stored("broken")["unreadable"] == "verovio_could_not_read"
    finally:
        b.close()


def test_a_viewer_that_fails_to_load_stores_nothing(server):
    """A network error or a deploy mid-session is not an unreadable score:
    the item must still need an answer."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(base_url=server.base_url)
        page.route("**/vendor-fetched/verovio-*/**", lambda route: route.abort())
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "ms_fail", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "ms_fail", "pass": "pass"})
        page.goto("/annotate")
        page.wait_for_selector(".ms-stage [role='alert']")
        assert "could not load" in page.text_content(".ms-status")
        page.wait_for_timeout(1500)
        assert page.input_value(".music-score-container .annotation-data-input") == ""
        body = req.get("/get_annotations?instance_id=phrase-g").json()
        assert not (body.get("label_values") or {}).get("analysis")
        browser.close()


def test_with_audio_a_double_click_plays_from_the_note_and_marks_what_sounds(server):
    b = Browser(server.base_url, "ms_audio")
    try:
        b.to_item("with-audio")
        b.wait_ready()
        b.page.wait_for_function("() => { const a = document.querySelector('.ms-audio audio'); "
                                 "return a && a.readyState >= 1; }")
        notes = b.notes()
        assert len(notes) == 8
        b.page.mouse.dblclick(*b.at(notes[4]))          # G, the first beat of bar 2, at 2.0 s
        b.page.wait_for_function("() => !document.querySelector('.ms-audio audio').paused")
        b.page.evaluate("document.querySelector('.ms-audio audio').pause()")
        t = b.page.evaluate("document.querySelector('.ms-audio audio').currentTime")
        assert 2.0 <= t < 2.5
        # The pause event that redraws the marks is handled after pause() returns.
        b.page.wait_for_function("() => document.querySelector('.ms-stage g.note.ms-playing')", timeout=3000)
        playing = b.page.evaluate("[...document.querySelectorAll('.ms-stage g.note.ms-playing')].map(g => g.id)")
        assert playing == [notes[4]]
        # A double-click is not a text selection, and it selected the note.
        assert b.page.evaluate("String(getSelection())") == ""
        # A recording from somewhere a page cannot play from is not loaded.
        assert b.page.evaluate("""() => { const s = document.querySelector('.music-score-container');
            return s._msScore.cfg.audioField; }""") == "audio"
        assert not b.errors, b.errors
    finally:
        b.close()


def test_fits_a_phone(server):
    with mobile_page("iPhone 13", server.base_url) as page:
        req = page.context.request
        req.post(f"{server.base_url}/register", form={"action": "signup", "email": "ms_phone", "pass": "pass"})
        req.post(f"{server.base_url}/auth", form={"action": "login", "email": "ms_phone", "pass": "pass"})
        page.goto(server.base_url + "/annotate")
        page.wait_for_function(READY, timeout=30000)
        assert not layout_problems(page, reachable=[".music-score-container [data-ms-action='clear']"])
        # The engraving reflows to the phone's width rather than running off it.
        widths = page.evaluate("""() => { const s = document.querySelector('.ms-stage');
            return [s.clientWidth, s.scrollWidth]; }""")
        assert widths[1] <= widths[0] + 1
