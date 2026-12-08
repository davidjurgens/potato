"""
volume_annotation viewer tools in a real browser: zoom and pan, the voxel
readout, point and ruler, label visibility and outlines, the intensity-limited
brush, interpolation along the coronal axis, and sequences on one grid.

Values the page shows are checked against numpy on the same file, and saved
shapes against /get_annotations after navigating away and back.
"""

import importlib.util
import json
import shutil
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pydicom")
nib = pytest.importorskip("nibabel")

from tests.playwright.test_base import BasePlaywrightTest  # noqa: E402

GENERATOR = Path(__file__).resolve().parents[2] / "examples/image/ct-volume/generate_volume.py"
MANAGER = "document.querySelector('.volume-annotation-container').annotationManager"


@pytest.fixture(scope="class")
def tools_server():
    import yaml
    from tests.helpers.flask_test_setup import FlaskTestServer
    from tests.helpers.port_manager import find_free_port
    from tests.helpers.test_utils import create_test_directory

    test_dir = Path(create_test_directory("playwright_volume_tools"))
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = test_dir
    gen.main()
    media = test_dir / "media"
    shutil.copy(media / "phantom.nii.gz", media / "phantom_copy.nii.gz")
    nib.save(nib.Nifti1Image(np.zeros((8, 8, 8), np.int16), np.eye(4)), str(media / "tiny.nii.gz"))
    source = nib.load(str(media / "phantom.nii.gz"))
    moved = source.affine.copy()
    moved[0, 3] += 5.0                      # same shape, 5 mm to the side
    nib.save(nib.Nifti1Image(np.asanyarray(source.dataobj), moved), str(media / "shifted.nii.gz"))
    items = [{"id": "one", "volume": "phantom.nii.gz", "copy": "phantom_copy.nii.gz",
              "tiny": "tiny.nii.gz", "shifted": "shifted.nii.gz", "text": "NIfTI"},
             {"id": "two", "volume": "phantom.nii.gz", "text": "Second"}]
    (test_dir / "items.json").write_text(json.dumps(items))
    config = {
        "port": 0, "annotation_task_name": "Volume tools", "task_dir": str(test_dir),
        "media_directory": str(media), "output_annotation_dir": str(test_dir / "out"),
        "data_files": [str(test_dir / "items.json")],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True},
        "annotation_schemes": [{
            "annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
            "labels": ["Lesion", "Bone"], "source_field": "volume",
            "tools": ["navigate", "brush", "eraser", "point", "ruler"],
            "sequences": [{"name": "CT", "field": "volume"}, {"name": "Copy", "field": "copy"},
                          {"name": "Tiny", "field": "tiny"}, {"name": "Shifted", "field": "shifted"}],
        }],
    }
    path = test_dir / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = FlaskTestServer(port=find_free_port(), debug=False, config_file=str(path))
    if not srv.start():
        raise RuntimeError("volume server did not start")
    srv.phantom = np.asanyarray(nib.as_closest_canonical(nib.load(str(media / "phantom.nii.gz")))
                                .dataobj).astype(float)
    yield srv
    srv.stop()


def _ready(page):
    page.wait_for_function(f"(() => {{ const m = {MANAGER}; return m && m.info; }})()",
                           timeout=30_000)
    page.wait_for_timeout(500)


def _box(page, axis):
    return page.locator(f".vol-view[data-axis='{axis}'] .vol-overlay").bounding_box()


def _voxel_under(page, axis, x, y):
    """The voxel the page reports under (x, y), by hovering there."""
    page.mouse.move(x, y)
    text = page.locator(".vol-readout").inner_text()
    i, j, k = (int(v) for v in text.split("·")[0].replace("Voxel", "").split(","))
    return i, j, k


def _saved(page, item):
    stored = page.evaluate(f"fetch('/get_annotations?instance_id={item}').then(r => r.json())")
    return json.loads(stored["label_values"]["ct"]["_data"])


@pytest.mark.playwright
class TestVolumeViewerTools(BasePlaywrightTest):

    def test_zoom_then_paint_lands_on_the_voxel_under_the_pointer(self, page, tools_server):
        self.register_and_login(page, tools_server)
        _ready(page)
        box = _box(page, "axial")
        # Off cell boundaries (0.4 x 80 rows is exactly row 32), where float
        # rounding could pick either neighbour.
        x, y = box["x"] + box["width"] * 0.3037, box["y"] + box["height"] * 0.4063
        before = _voxel_under(page, "axial", x, y)
        page.keyboard.down("Control")
        for _ in range(4):
            page.mouse.wheel(0, -100)
        page.keyboard.up("Control")
        assert page.evaluate(f"{MANAGER}.views.axial.zoom") > 1.5
        assert _voxel_under(page, "axial", x, y) == before     # zoom kept the point
        page.locator("[data-tool='brush']").click()
        page.locator(".vol-brush-size").fill("1")
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.up()
        i, j, k = before
        painted = page.evaluate(
            f"(() => {{ const p = {MANAGER}.masks.Lesion.get({k}); return p[{j} * {MANAGER}.nI + {i}]; }})()")
        assert painted == 1
        # And it is drawn under the pointer: the overlay pixel there is painted.
        pixel = page.evaluate(f"""(() => {{
            const c = document.querySelector(".vol-view[data-axis='axial'] .vol-overlay");
            const r = c.getBoundingClientRect();
            const px = Math.floor(({x} - r.left) * c.width / r.width);
            const py = Math.floor(({y} - r.top) * c.height / r.height);
            return c.getContext('2d').getImageData(px, py, 1, 1).data[3]; }})()""")
        assert pixel > 0
        # A second point, away from the zoom's anchor (where any mapping that
        # ignores the zoom happens to agree): painted there and drawn there.
        x2, y2 = x + box["width"] * 0.0731, y + box["height"] * 0.0517
        page.mouse.click(x2, y2)
        pixel = page.evaluate(f"""(() => {{
            const c = document.querySelector(".vol-view[data-axis='axial'] .vol-overlay");
            const r = c.getBoundingClientRect();
            const px = Math.floor(({x2} - r.left) * c.width / r.width);
            const py = Math.floor(({y2} - r.top) * c.height / r.height);
            return c.getContext('2d').getImageData(px, py, 1, 1).data[3]; }})()""")
        assert pixel > 0
        page.locator("[data-action='fit']").click()
        assert page.evaluate(f"{MANAGER}.views.axial.zoom") == 1

    def test_the_readout_shows_the_files_value_and_millimetres(self, page, tools_server):
        self.register_and_login(page, tools_server)
        _ready(page)
        box = _box(page, "axial")
        x, y = box["x"] + box["width"] * 0.45, box["y"] + box["height"] * 0.5
        i, j, k = _voxel_under(page, "axial", x, y)
        page.wait_for_timeout(600)          # the slice's values arrive
        page.mouse.move(x + 0.1, y)
        text = page.locator(".vol-readout").inner_text()
        assert f"value {int(tools_server.phantom[i, j, k])}" in text
        affine = page.evaluate(f"{MANAGER}.affine")
        ras = np.array(affine) @ np.array([i, j, k, 1.0])
        assert f"{abs(ras[2]):.1f}" in text and "mm" in text

    def test_a_ruler_and_a_point_are_saved_and_survive_navigation(self, page, tools_server):
        self.register_and_login(page, tools_server)
        _ready(page)
        page.locator("[data-tool='ruler']").click()
        box = _box(page, "axial")
        y = box["y"] + box["height"] * 0.5
        a = _voxel_under(page, "axial", box["x"] + box["width"] * 0.2, y)
        page.mouse.down()
        b = _voxel_under(page, "axial", box["x"] + box["width"] * 0.6, y)
        page.mouse.up()
        page.locator("[data-tool='point']").click()
        page.mouse.click(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.3)
        self.wait_for_debounce(page)
        saved = _saved(page, "one")
        assert saved["spacing"] == pytest.approx([0.8, 0.8, 2.5])   # for agreement in mm
        shapes = saved["shapes"]
        ruler = next(s for s in shapes if s["type"] == "ruler")
        expected = abs(a[0] - b[0]) * 0.8          # i runs along x, 0.8 mm voxels
        assert ruler["length_mm"] == pytest.approx(expected, abs=0.8 * 1.01)
        assert any(s["type"] == "point" for s in shapes)
        assert "mm" in page.locator(".vol-shapes").inner_text()
        self.click_next(page)
        _ready(page)
        self.click_prev(page)
        _ready(page)
        restored = page.evaluate(f"{MANAGER}.shapes.map(s => s.type).sort()")
        assert restored == ["point", "ruler"]

    def test_hiding_a_label_and_outlines_change_what_is_drawn(self, page, tools_server):
        self.register_and_login(page, tools_server)
        _ready(page)
        page.locator("[data-tool='brush']").click()
        page.locator(".vol-brush-size").fill("6")
        box = _box(page, "axial")
        page.mouse.click(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        count = ("(() => { const c = document.querySelector(\".vol-view[data-axis='axial'] .vol-overlay\");"
                 " const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;"
                 " let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 150) n++; return n; })()")
        page.locator(".vol-opacity-input").fill("1")
        page.locator(".vol-opacity-input").dispatch_event("input")
        filled = page.evaluate(count)
        page.locator(".vol-outline-input").check()
        outlined = page.evaluate(count)
        assert 0 < outlined < filled
        page.locator(".vol-label-eye[data-label='Lesion']").click()
        assert page.evaluate(count) < outlined
        assert page.locator(".vol-label-eye[data-label='Lesion']").get_attribute("aria-pressed") == "false"

    def test_the_limited_brush_paints_only_inside_the_intensity_range(self, page, tools_server):
        self.register_and_login(page, tools_server)
        _ready(page)
        page.locator(".vol-label-btn[data-label='Bone']").click()
        page.locator("[data-tool='brush']").click()
        page.locator(".vol-brush-size").fill("15")
        page.locator(".vol-limit-low").fill("600")
        page.locator(".vol-limit-input").check()
        page.wait_for_function(f"{MANAGER}._rawFor({MANAGER}.views.axial) !== null", timeout=10_000)
        box = _box(page, "axial")
        y = box["y"] + box["height"] * 0.62
        page.mouse.move(box["x"] + box["width"] * 0.3, y)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] * 0.7, y, steps=20)
        page.mouse.up()
        k = page.evaluate(f"{MANAGER}.cursor.k")
        painted = page.evaluate(
            f"(() => {{ const p = {MANAGER}.masks.Bone.get({k}); const out = [];"
            f" for (let n = 0; n < p.length; n++) if (p[n]) out.push(n); return out; }})()")
        n_i = page.evaluate(f"{MANAGER}.nI")
        values = [tools_server.phantom[n % n_i, n // n_i, k] for n in painted]
        assert painted and min(values) >= 600      # the bone ring only, no soft tissue

    def test_coronal_slices_interpolate_between_painted_coronal_slices(self, page, tools_server):
        self.register_and_login(page, tools_server)
        _ready(page)
        page.locator("[data-tool='brush']").click()
        page.locator(".vol-brush-size").fill("4")
        stage = page.locator(".vol-view[data-axis='coronal'] .vol-stage")
        box = _box(page, "coronal")
        start = page.evaluate(f"{MANAGER}.cursor.j")
        for step in (0, 4):
            stage.focus()
            for _ in range(step):
                page.keyboard.press("ArrowUp")
            page.mouse.click(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        page.locator("[data-action='interpolate']").click()
        page.wait_for_function(f"/coronal slice/.test(document.querySelector('.vol-status').textContent)",
                               timeout=10_000)
        coronal = page.evaluate(
            f"(() => {{ const m = {MANAGER}; const js = new Set();"
            f" for (const [k, p] of m.masks.Lesion) for (let n = 0; n < p.length; n++)"
            f" if (p[n]) js.add(Math.floor(n / m.nI)); return [...js].sort((a, b) => a - b); }})()")
        assert coronal == list(range(start, start + 5))

    def test_a_sequence_on_the_grid_is_shown_and_one_off_it_is_refused(self, page, tools_server):
        self.register_and_login(page, tools_server)
        _ready(page)
        select = page.locator(".vol-sequence-select")
        select.select_option(label="Copy")
        page.wait_for_function(f"{MANAGER}.imagePath === 'phantom_copy.nii.gz'", timeout=10_000)
        page.wait_for_function(
            f"{MANAGER}.views.axial.img.src.includes('phantom_copy.nii.gz')", timeout=10_000)
        select.select_option(label="Tiny")
        page.wait_for_function("document.querySelector('.vol-status').dataset.kind === 'error'",
                               timeout=10_000)
        assert "grid" in page.locator(".vol-status").inner_text()
        assert page.evaluate(f"{MANAGER}.imagePath") == "phantom_copy.nii.gz"
        assert page.evaluate("document.querySelector('.vol-sequence-select').options[2].disabled")
        select.select_option(label="Shifted")
        page.wait_for_function(
            "document.querySelector('.vol-sequence-select').options[3].disabled", timeout=10_000)
        assert "positioned differently" in page.locator(".vol-status").inner_text()
        assert page.evaluate(f"{MANAGER}.imagePath") == "phantom_copy.nii.gz"
        # The masks still belong to the primary volume.
        assert page.evaluate(f"{MANAGER}.serialize().volume") == "phantom.nii.gz"

    def test_a_middle_drag_pans_a_zoomed_view(self, page, tools_server):
        self.register_and_login(page, tools_server)
        _ready(page)
        page.locator(".vol-view[data-axis='axial'] .vol-stage").focus()
        page.keyboard.press("+")
        page.keyboard.press("+")
        assert page.evaluate(f"{MANAGER}.views.axial.zoom") > 1.4
        before = page.evaluate(f"{MANAGER}.views.axial.panX")
        box = _box(page, "axial")
        page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        page.mouse.down(button="middle")
        page.mouse.move(box["x"] + box["width"] * 0.6, box["y"] + box["height"] * 0.5, steps=5)
        page.mouse.up(button="middle")
        assert page.evaluate(f"{MANAGER}.views.axial.panX") != before
        page.keyboard.press("0")
        assert page.evaluate(f"{MANAGER}.views.axial.zoom") == 1


@pytest.fixture(scope="class")
def display_server():
    import yaml
    from tests.helpers.flask_test_setup import FlaskTestServer
    from tests.helpers.port_manager import find_free_port
    from tests.helpers.test_utils import create_test_directory

    test_dir = Path(create_test_directory("playwright_volume_display"))
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = test_dir
    gen.main()
    (test_dir / "items.json").write_text(json.dumps(
        [{"id": "qc1", "scan": "phantom.nii.gz", "aseg": "phantom_labels.mgz", "text": "QC"}]))
    config = {
        "port": 0, "annotation_task_name": "Volume QC", "task_dir": str(test_dir),
        "media_directory": str(test_dir / "media"), "output_annotation_dir": str(test_dir / "out"),
        "data_files": [str(test_dir / "items.json")],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True},
        "instance_display": {"fields": [
            {"key": "scan", "type": "volume", "label": "Scan",
             "display_options": {"labelmap_field": "aseg",
                                 "labels": [{"name": "Lesion", "value": 3, "color": "#e6553a"},
                                            {"name": "Bone", "value": 7, "color": "#3a8ee6"}]}}]},
        "annotation_schemes": [{"annotation_type": "radio", "name": "acceptable",
                                "description": "Is the segmentation acceptable?",
                                "labels": ["yes", "no"]}],
    }
    path = test_dir / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = FlaskTestServer(port=find_free_port(), debug=False, config_file=str(path))
    if not srv.start():
        raise RuntimeError("display server did not start")
    yield srv
    srv.stop()


@pytest.mark.playwright
class TestVolumeDisplay(BasePlaywrightTest):

    def test_the_display_shows_the_label_map_and_paints_nothing(self, page, display_server):
        self.register_and_login(page, display_server)
        _ready(page)
        assert page.evaluate(f"{MANAGER}.readOnly") is True
        assert page.evaluate(f"{MANAGER}.prefilledFrom") == "labelmap"
        assert page.evaluate(f"[...{MANAGER}.masks.Lesion.keys()].sort((a, b) => a - b)") == \
            list(range(21, 28))
        assert page.locator("[data-tool='brush']").count() == 0
        page.locator(".vol-view[data-axis='axial'] .vol-stage").focus()
        page.keyboard.press("+")
        before = page.evaluate(f"{MANAGER}.views.axial.panX")
        box = _box(page, "axial")
        page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] * 0.62, box["y"] + box["height"] * 0.5, steps=5)
        page.mouse.up()
        assert page.evaluate(f"{MANAGER}.views.axial.panX") != before
        page.locator("input[name='acceptable'][value='yes']").check()
        self.wait_for_debounce(page)
        stored = page.evaluate("fetch('/get_annotations?instance_id=qc1').then(r => r.json())")
        assert "display:scan" not in json.dumps(stored)       # the viewer saved nothing


@pytest.fixture(scope="class")
def niivue_server():
    import yaml
    from tests.helpers.flask_test_setup import FlaskTestServer
    from tests.helpers.port_manager import find_free_port
    from tests.helpers.test_utils import create_test_directory

    test_dir = Path(create_test_directory("playwright_volume_niivue"))
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = test_dir
    gen.main()
    (test_dir / "items.json").write_text(json.dumps(
        [{"id": "n1", "volume": "phantom.nii.gz", "labels": "phantom_labels.mgz", "text": "3D"}]))
    config = {
        "port": 0, "annotation_task_name": "Volume 3D", "task_dir": str(test_dir),
        "media_directory": str(test_dir / "media"), "output_annotation_dir": str(test_dir / "out"),
        "data_files": [str(test_dir / "items.json")],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True},
        "annotation_schemes": [{
            "annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
            "labels": [{"name": "Lesion", "value": 3}, {"name": "Bone", "value": 7}],
            "source_field": "volume", "prefill_labelmap_field": "labels", "engine": "niivue"}],
    }
    path = test_dir / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = FlaskTestServer(port=find_free_port(), debug=False, config_file=str(path))
    if not srv.start():
        raise RuntimeError("niivue server did not start")
    yield srv
    srv.stop()


@pytest.mark.playwright
class TestVolumeNiivue(BasePlaywrightTest):

    def test_the_3d_panel_shows_the_volume_and_the_label_overlay(self, page, niivue_server):
        self.register_and_login(page, niivue_server)
        _ready(page)
        page.wait_for_function(
            "['ready', 'unavailable', 'failed'].includes("
            "document.querySelector('.vol-3d').dataset.state)", timeout=30_000)
        state = page.evaluate("document.querySelector('.vol-3d').dataset.state")
        if state == "unavailable":
            pytest.skip("no WebGL 2 in this browser; the fallback test covers the message")
        assert state == "ready", page.locator(".vol-3d-status").inner_text()
        volumes = page.evaluate(f"{MANAGER}.nv.volumes.map(v => v.name)")
        assert volumes == ["volume.nii.gz", "labels.nii"]
        # The overlay holds the label map's values, on the volume's grid.
        values = page.evaluate(f"""(() => {{ const v = {MANAGER}.nv.volumes[1];
            const counts = {{}}; for (const x of v.img) if (x) counts[x] = (counts[x] || 0) + 1;
            return [Array.from(v.hdr.dims.slice(1, 4)), counts]; }})()""")
        assert values[0] == [96, 80, 48] and values[1] == {"3": 1927, "7": values[1]["7"]}
        # An edit reaches the overlay.
        page.locator(".vol-label-btn[data-label='Lesion']").click()
        page.locator("[data-tool='brush']").click()
        box = _box(page, "axial")
        page.mouse.click(box["x"] + box["width"] * 0.2, box["y"] + box["height"] * 0.2)
        page.wait_for_function(f"""(() => {{ const v = {MANAGER}.nv.volumes[1];
            let n = 0; for (const x of v.img) if (x === 3) n++; return n > 1927; }})()""",
                               timeout=10_000)

    def test_without_the_bundle_the_panel_says_so_and_the_slices_work(self, page, niivue_server):
        # The bundle "missing": its global can never be set.
        page.add_init_script("Object.defineProperty(window, 'niivue', "
                             "{get() { return undefined; }, set() {}, configurable: false});")
        self.register_and_login(page, niivue_server)
        _ready(page)
        page.wait_for_function("document.querySelector('.vol-3d').dataset.state === 'unavailable'",
                               timeout=20_000)
        assert "slice views work as usual" in page.locator(".vol-3d-status").inner_text()
        assert page.evaluate(f"[...{MANAGER}.masks.Lesion.keys()].length") == 7


@pytest.fixture(scope="class")
def adjudication_server():
    import yaml
    from tests.helpers.flask_test_setup import FlaskTestServer
    from tests.helpers.port_manager import find_free_port
    from tests.helpers.test_utils import create_test_directory
    from potato.media.volume_masks import masks_from_volume

    test_dir = Path(create_test_directory("playwright_volume_adjudication"))
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = test_dir
    gen.main()
    (test_dir / "items.json").write_text(json.dumps(
        [{"id": "a1", "volume": "phantom.nii.gz", "text": "Adjudicate"}]))
    config = {
        "port": 0, "annotation_task_name": "Volume adjudication", "task_dir": str(test_dir),
        "media_directory": str(test_dir / "media"), "output_annotation_dir": str(test_dir / "out"),
        "data_files": [str(test_dir / "items.json")],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True}, "max_annotations_per_item": 3,
        "adjudication": {"enabled": True, "adjudicator_users": ["adjudicator"],
                         "min_annotations": 2, "agreement_threshold": 1.0, "show_all_items": True},
        "annotation_schemes": [{
            "annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
            "labels": [{"name": "Lesion", "value": 3}], "source_field": "volume"}],
    }
    path = test_dir / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = FlaskTestServer(port=find_free_port(), debug=False, config_file=str(path))
    if not srv.start():
        raise RuntimeError("adjudication server did not start")
    import requests
    from tests.helpers.test_utils import issue_account
    for user in ("reader1", "reader2", "reader3", "adjudicator"):
        issue_account(user, "p")
    shape = (96, 80, 48)
    for user, x0 in (("reader1", 30), ("reader2", 32), ("reader3", 60)):
        mask = np.zeros(shape, bool)
        mask[x0:x0 + 10, 30:40, 20:28] = True
        s = requests.Session()
        s.post(f"{srv.base_url}/register", data={"email": user, "pass": "p"}, timeout=10)
        s.post(f"{srv.base_url}/auth", data={"email": user, "pass": "p"}, timeout=10)
        s.get(f"{srv.base_url}/annotate", timeout=20)
        value = {"volume": "phantom.nii.gz", "shape": list(shape), "labels": ["Lesion"],
                 "masks": {"Lesion": masks_from_volume(mask)}, "shapes": []}
        r = s.post(f"{srv.base_url}/updateinstance", json={
            "instance_id": "a1", "annotations": {"ct:::_data": json.dumps(value)}}, timeout=20)
        assert r.status_code == 200 and "error" not in r.text.lower(), r.text[:300]
    yield srv
    srv.stop()


ADJ = "document.querySelector('.adj-volume').volumeManager"


@pytest.mark.playwright
class TestVolumeAdjudication(BasePlaywrightTest):

    def test_clicking_an_item_whose_load_failed_retries(self, page, adjudication_server):
        """Clicking the open item does not reload it (that dropped unsaved
        edits), but an item whose load failed is not open: the click retries."""
        base = adjudication_server.base_url
        page.request.post(f"{base}/auth", form={"email": "adjudicator", "pass": "p"})
        calls = []

        def fail_first(route):
            calls.append(route.request.url)
            if len(calls) == 1:
                route.abort()
            else:
                route.continue_()
        page.route("**/adjudicate/api/item/**", fail_first)
        page.goto(f"{base}/adjudicate")
        page.wait_for_selector(".adj-queue-item", timeout=20_000)
        page.wait_for_function("document.querySelector('.adj-queue-item.active')", timeout=10_000)
        page.wait_for_timeout(500)
        assert len(calls) == 1 and page.locator(".adj-volume").count() == 0
        page.locator(".adj-queue-item").first.click()
        page.wait_for_function("(() => { const b = document.querySelector('.adj-volume');"
                               " return !!(b && b.volumeManager && b.volumeManager.info); })()",
                               timeout=30_000)
        assert len(calls) == 2
        page.unroute("**/adjudicate/api/item/**")

    def test_start_from_a_consensus_edit_and_submit(self, page, adjudication_server):
        # Every item has its three readers, so the adjudicator has nothing to
        # annotate: sign in and go straight to the adjudication page.
        base = adjudication_server.base_url
        page.request.post(f"{base}/auth", form={"email": "adjudicator", "pass": "p"})
        page.goto(f"{base}/adjudicate")
        page.wait_for_selector(".adj-queue-item", timeout=20_000)
        page.locator(".adj-queue-item").first.click()
        page.wait_for_function(f"(() => {{ const m = {ADJ}; return m && m.info; }})()",
                               timeout=30_000)
        page.wait_for_function("/majority vote of 3 readers/.test("
                               "document.querySelector('.adj-volume-status').textContent)",
                               timeout=20_000)
        assert page.evaluate(f"{ADJ}.layers.length") == 3
        # The readers' answers are summarised, not printed as stored JSON.
        assert page.evaluate("[...document.querySelectorAll('.adj-annotator-value')]"
                             ".map(e => e.textContent.trim())") == ["Lesion: 800 voxels on 8 slices"] * 3
        k = page.evaluate(f"(() => {{ const m = {ADJ}; m._setIndex('axial', 24); m._refreshAll();"
                          f" return [...m.masks.Lesion.keys()].length; }})()")
        assert k == 8                                       # slices 20..27, the readers' overlap
        # The outlier's outline and the heat map draw on the slice.
        count = ("(() => { const c = document.querySelector(\".adj-volume .vol-view[data-axis='axial'] "
                 ".vol-overlay\"); const d = c.getContext('2d').getImageData(0, 0, c.width, c.height)"
                 ".data; let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n++; return n; })()")
        before = page.evaluate(count)
        page.locator(".adj-volume-heat").check()
        assert page.evaluate(count) > before
        page.locator(".adj-volume-layer[value='reader3']").uncheck()
        # An edit, then submit: the decision is the adjudicator's masks.
        before_edit = page.evaluate(f"JSON.stringify({ADJ}.serialize().masks.Lesion['24'])")
        page.locator(".adj-volume [data-tool='brush']").click()
        overlay = page.locator(".adj-volume .vol-view[data-axis='axial'] .vol-overlay")
        overlay.scroll_into_view_if_needed()
        box = overlay.bounding_box()
        page.mouse.click(box["x"] + box["width"] * 0.15, box["y"] + box["height"] * 0.15)
        page.locator("#adj-confidence").select_option(index=1)
        page.locator("#adj-btn-submit").click()
        page.wait_for_timeout(1500)
        from potato.adjudication import get_adjudication_manager
        decision = get_adjudication_manager().get_decision("a1")
        assert decision is not None
        saved = json.loads(decision.label_decisions["ct"])
        assert json.dumps(saved["masks"]["Lesion"]["24"]).replace(" ", "") != before_edit
        assert sorted(int(k) for k in saved["masks"]["Lesion"]) == list(range(20, 28))
        assert decision.source.get("ct") == "adjudicator"
