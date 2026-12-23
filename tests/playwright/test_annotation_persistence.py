"""
Navigate-away-and-back persistence for the core form schemas and the image canvas.

Each test makes one answer with a real gesture (a click on the visible control,
typing, choosing from a dropdown, a drag on the canvas), waits for the save,
checks that the server stored exactly that value, goes Next and then Previous,
and checks what the page SHOWS afterwards: the checked control, the typed text,
the slider thumb's position and readout, the shape on the canvas.

Never ``page.reload()``: browsers restore form state across a refresh, so a
refresh-based test passes even when the server stored nothing.

The form schemes share one page but each test answers only its own scheme, as
a fresh user, so a failure names the one type that broke.
"""

import pytest

from tests.playwright.test_base import BasePlaywrightTest


FORM_SCHEMES = [
    {"annotation_type": "radio", "name": "p_radio", "description": "Pick one",
     "labels": ["alpha", "beta", "gamma"]},
    {"annotation_type": "likert", "name": "p_likert", "description": "Agree?",
     "size": 5, "min_label": "Disagree", "max_label": "Agree"},
    {"annotation_type": "text", "name": "p_text", "description": "Comment"},
    {"annotation_type": "number", "name": "p_number", "description": "Count",
     "min": 0, "max": 100},
    {"annotation_type": "slider", "name": "p_slider", "description": "Intensity",
     "min_value": 0, "max_value": 100, "starting_value": 50},
    {"annotation_type": "select", "name": "p_select", "description": "Colour",
     "labels": ["red", "green", "blue"]},
    {"annotation_type": "multirate", "name": "p_multirate", "description": "Rate each",
     "options": ["clarity", "accuracy"], "labels": ["1", "2", "3"]},
]

IMAGE_SCHEMA = "p_image"
#: 400x300 PNG in tests/data, served by FlaskTestServer at /test-image/.
TEST_IMAGE = "test_image_400x300.png"
IMAGE_SCHEME = {
    "annotation_type": "image_annotation",
    "name": IMAGE_SCHEMA,
    "description": "Box the objects",
    "source_field": "image_url",
    "tools": ["bbox"],
    "labels": [{"name": "car", "color": "#FF0000"},
               {"name": "road", "color": "#00FF00"}],
}


@pytest.fixture(scope="module")
def form_server():
    from tests.playwright.conftest import _make_server
    srv = _make_server(FORM_SCHEMES, num_items=4)
    yield srv
    srv.stop()


@pytest.fixture(scope="module")
def image_server():
    from tests.playwright.conftest import _make_server
    srv = _make_server(
        [IMAGE_SCHEME],
        items=[{"id": f"img_{i}", "image_url": f"/test-image/{TEST_IMAGE}"}
               for i in range(3)],
        # The manager finds its image from the rendered instance text.
        extra_config={"item_properties": {"id_key": "id", "text_key": "image_url"}},
    )
    yield srv
    srv.stop()


@pytest.mark.playwright
class _RoundTrip(BasePlaywrightTest):

    def _open(self, page, server, ready_selector):
        self.register_and_login(page, server)
        page.goto(f"{server.base_url}/annotate")
        page.wait_for_selector(ready_selector)
        return self._instance_id(page)

    def _instance_id(self, page):
        instance_id = page.evaluate(
            "() => (window.currentInstance && window.currentInstance.id) || null")
        assert instance_id, "could not determine the current instance id"
        return instance_id

    def _stored(self, page, server, instance_id, schema):
        """The server's stored {label_name: value} for one scheme."""
        data = self.verify_server_annotations(page, server, instance_id)
        return (data.get("label_values") or {}).get(schema)

    def _saved(self, page, server, instance_id, schema, timeout_s=8.0):
        """Wait for the save to land, then return what the server stored.

        Text and number inputs save 1 s after the last keystroke and then
        through a 0.5 s save timer, so a fixed debounce wait is a race.
        """
        import time
        deadline = time.monotonic() + timeout_s
        stored = None
        while time.monotonic() < deadline:
            stored = self._stored(page, server, instance_id, schema)
            if stored:
                # One more beat so a still-pending later keystroke lands too.
                page.wait_for_timeout(700)
                return self._stored(page, server, instance_id, schema)
            page.wait_for_timeout(250)
        return stored

    def _away_and_back(self, page, instance_id, ready_selector):
        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=instance_id)
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=instance_id)
        page.wait_for_selector(ready_selector)
        # Let every post-load step (clearAllFormInputs, populateInputValues,
        # the schema's own redraw) run before reading the page.
        page.wait_for_timeout(500)


class TestFormSchemaPersistence(_RoundTrip):

    def _checked(self, page, schema):
        """Every checked radio of a scheme, as {label_name: value}, plus
        whether the browser actually paints it checked (:checked matches)."""
        return page.evaluate(
            """(schema) => {
                const out = {};
                document.querySelectorAll(
                    `input[type=radio][schema="${schema}"]`).forEach(r => {
                    if (r.checked && r.matches(':checked'))
                        out[r.getAttribute('label_name')] = r.value;
                });
                return out;
            }""", schema)

    def test_radio(self, page, form_server):
        ready = "#p_radio_beta_radio"
        iid = self._open(page, form_server, ready)
        page.click("label[for='p_radio_beta_radio']")
        assert self._saved(page, form_server, iid, "p_radio") == {"beta": "beta"}

        self._away_and_back(page, iid, ready)
        assert self._checked(page, "p_radio") == {"beta": "beta"}

    def test_likert(self, page, form_server):
        ready = "#p_likert_4_radio"
        iid = self._open(page, form_server, ready)
        # The transparent input sits on top of the round button, so it is
        # what a click on the 4th point lands on.
        page.click("#p_likert_4_radio")
        assert self._saved(page, form_server, iid, "p_likert") == {"4": "4"}

        self._away_and_back(page, iid, ready)
        assert self._checked(page, "p_likert") == {"4": "4"}

    def test_text(self, page, form_server):
        box = "#p_text_text_box_text"
        iid = self._open(page, form_server, box)
        page.click(box)
        page.keyboard.type("the hinge squeaks")
        assert self._saved(page, form_server, iid, "p_text") == {
            "text_box": "the hinge squeaks"}

        self._away_and_back(page, iid, box)
        assert page.input_value(box) == "the hinge squeaks"

    def test_number(self, page, form_server):
        box = "#p_number_number_number"
        iid = self._open(page, form_server, box)
        page.click(box)
        page.keyboard.type("42")
        assert self._saved(page, form_server, iid, "p_number") == {"number": "42"}

        self._away_and_back(page, iid, box)
        assert page.input_value(box) == "42"

    def test_slider(self, page, form_server):
        container = "#customSlider_p_slider_slider_range"
        iid = self._open(page, form_server, container)
        page.locator(container).scroll_into_view_if_needed()
        box = page.locator(container).bounding_box()
        # A click a quarter of the way along the track; the widget maps the
        # click's x onto min..max.
        page.mouse.click(box["x"] + box["width"] * 0.25, box["y"] + box["height"] / 2)
        shown_before = self._slider_shown(page)
        assert shown_before["value"] == "25", shown_before
        assert self._saved(page, form_server, iid, "p_slider") == {"slider": "25"}

        self._away_and_back(page, iid, container)
        # The thumb is drawn from the hidden range input: both the input and
        # what the annotator sees (thumb position, readout) must say 25, not
        # the starting value of 50.
        assert self._slider_shown(page) == {
            "value": "25", "thumb_left": "25%", "track_width": "25%", "readout": "25",
        }

    def _slider_shown(self, page):
        return page.evaluate("""() => ({
            value: document.getElementById('p_slider_slider_range').value,
            thumb_left: document.getElementById(
                'sliderThumb_p_slider_slider_range').style.left,
            track_width: document.getElementById(
                'sliderTrackActive_p_slider_slider_range').style.width,
            readout: document.getElementById(
                'sliderTooltip_p_slider_slider_range').textContent.trim(),
        })""")

    def test_select(self, page, form_server):
        sel = "#p_select_select-one_select"
        iid = self._open(page, form_server, sel)
        page.select_option(sel, "green")
        assert self._saved(page, form_server, iid, "p_select") == {"select-one": "green"}

        self._away_and_back(page, iid, sel)
        shown = page.evaluate(
            """(sel) => {
                const s = document.querySelector(sel);
                return {value: s.value, text: s.options[s.selectedIndex].text};
            }""", sel)
        assert shown == {"value": "green", "text": "green"}

    def test_multirate(self, page, form_server):
        ready = "input[schema='p_multirate']"
        iid = self._open(page, form_server, ready)
        # The visible choice is the label wrapping each radio.
        page.click("label.shadcn-multirate-choice:has([id='p_multirate_clarity_multirate.2'])")
        page.click("label.shadcn-multirate-choice:has([id='p_multirate_accuracy_multirate.3'])")
        assert self._saved(page, form_server, iid, "p_multirate") == {
            "clarity": "2", "accuracy": "3"}

        self._away_and_back(page, iid, ready)
        assert self._checked(page, "p_multirate") == {"clarity": "2", "accuracy": "3"}


class TestImageAnnotationPersistence(_RoundTrip):

    def _shapes_on_canvas(self, page):
        """The fabric objects actually drawn on the canvas, in image fractions.

        Read from the canvas, not the hidden input: the input can hold the
        stored JSON while nothing was redrawn from it.
        """
        return page.evaluate(
            """(schema) => {
                const c = document.querySelector(
                    `.image-annotation-container[data-schema="${schema}"]`);
                const m = c.annotationManager, img = m.image;
                const w = img.width * img.scaleX, h = img.height * img.scaleY;
                return m.canvas.getObjects()
                    .filter(o => o !== img && o.annotationData)
                    .map(o => ({
                        type: o.annotationData.type,
                        label: o.annotationData.label,
                        x: (o.left - img.left) / w,
                        y: (o.top - img.top) / h,
                        w: o.width * o.scaleX / w,
                        h: o.height * o.scaleY / h,
                        visible: o.visible !== false,
                    }));
            }""", IMAGE_SCHEMA)

    def test_image_annotation_bbox(self, page, image_server):
        self.register_and_login(page, image_server)
        page.goto(f"{image_server.base_url}/annotate")
        self.image_manager_ready(page, IMAGE_SCHEMA)
        iid = self._instance_id(page)

        self.draw_bbox_on_image(page, IMAGE_SCHEMA, 0.2, 0.3, 0.6, 0.7, label="car")
        drawn = self._shapes_on_canvas(page)
        assert len(drawn) == 1 and drawn[0]["label"] == "car", drawn
        d = drawn[0]
        # The drag landed where it was aimed (to within a couple of pixels).
        for got, want in ((d["x"], 0.2), (d["y"], 0.3), (d["w"], 0.4), (d["h"], 0.4)):
            assert abs(got - want) < 0.02, drawn

        import json
        stored = self._saved(page, image_server, iid, IMAGE_SCHEMA)
        assert stored and "_data" in stored, stored
        [ann] = json.loads(stored["_data"])
        assert (ann["type"], ann["label"]) == ("bbox", "car"), ann
        for k, want in (("x", d["x"]), ("y", d["y"]),
                        ("width", d["w"]), ("height", d["h"])):
            assert abs(ann["coordinates"][k] - want) < 1e-3, (k, ann, d)

        self.click_next(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id !== id",
            arg=iid)
        self.image_manager_ready(page, IMAGE_SCHEMA)
        assert self._shapes_on_canvas(page) == [], "the box followed us to the next image"
        self.click_prev(page)
        page.wait_for_function(
            "id => window.currentInstance && window.currentInstance.id === id",
            arg=iid)
        self.image_manager_ready(page, IMAGE_SCHEMA)
        page.wait_for_timeout(500)

        restored = self._shapes_on_canvas(page)
        assert len(restored) == 1, restored
        r = restored[0]
        assert (r["type"], r["label"], r["visible"]) == ("bbox", "car", True), r
        for k in ("x", "y", "w", "h"):
            assert abs(r[k] - d[k]) < 1e-3, (k, r, d)
