"""
volume_annotation's tools added 2026-12-08, in a real browser, on the CT
example's 4D follow-up item: the oblique view, Threshold, Grow, frames, the
comparison volume through a registration, painting in the 3D panel, linked
zoom, and the layout on a phone.

Expected voxels come from numpy and volumes.py on the same files, not from the
page's own mapping.
"""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pydicom")
nib = pytest.importorskip("nibabel")

from tests.playwright.test_base import BasePlaywrightTest  # noqa: E402

GENERATOR = Path(__file__).resolve().parents[2] / "examples/image/ct-volume/generate_volume.py"
MANAGER = "document.querySelector('.volume-annotation-container').annotationManager"


@pytest.fixture(scope="class")
def advanced_server():
    import yaml
    from tests.helpers.flask_test_setup import FlaskTestServer
    from tests.helpers.port_manager import find_free_port
    from tests.helpers.test_utils import create_test_directory

    test_dir = Path(create_test_directory("playwright_volume_advanced"))
    spec = importlib.util.spec_from_file_location("generate_volume", GENERATOR)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.HERE = test_dir
    gen.main()
    media = test_dir / "media"
    item = {"id": "followup", "volume": "phantom_followup.nii.gz", "phase": 1,
            "baseline": "phantom.nii.gz", "registration": "followup_to_baseline.txt",
            "surface": "lesion_surface.surf.gii", "vessels": "vessels.tck", "text": "Follow-up"}
    items = [item, dict(item, id="second", text="Second")]
    (test_dir / "items.json").write_text(json.dumps(items))
    config = {
        "port": 0, "annotation_task_name": "Volume advanced tools", "task_dir": str(test_dir),
        "media_directory": str(media), "output_annotation_dir": str(test_dir / "out"),
        "data_files": [str(test_dir / "items.json")],
        "item_properties": {"id_key": "id", "text_key": "text"},
        "user_config": {"allow_all_users": True},
        "annotation_schemes": [{
            "annotation_type": "volume_annotation", "name": "ct", "description": "Segment",
            "labels": ["Lesion", "Bone"], "source_field": "volume",
            "tools": ["navigate", "brush", "eraser", "threshold", "grow_cut"],
            "views": ["axial", "coronal", "sagittal", "oblique"], "exclusive_labels": True,
            "engine": "niivue", "frame_field": "phase",
            "overlays": [{"name": "Surface", "field": "surface"}, {"name": "Vessels", "field": "vessels"}],
            "compare": {"name": "First scan", "field": "baseline", "transform_field": "registration"},
        }],
    }
    path = test_dir / "config.yaml"
    path.write_text(yaml.safe_dump(config))
    srv = FlaskTestServer(port=find_free_port(), debug=False, config_file=str(path))
    if not srv.start():
        raise RuntimeError("volume server did not start")
    from potato.media.volumes import read_volume
    srv.followup = read_volume(str(media / "phantom_followup.nii.gz"))
    srv.baseline = read_volume(str(media / "phantom.nii.gz"))
    srv.registration = np.loadtxt(str(media / "followup_to_baseline.txt"))
    yield srv
    srv.stop()


def _ready(page):
    page.wait_for_function(f"(() => {{ const m = {MANAGER}; return m && m.info && m.compare; }})()",
                           timeout=30_000)
    page.wait_for_timeout(600)


def _box(page, axis, compare=False):
    flag = "[data-compare]" if compare else ":not([data-compare])"
    canvas = page.locator(f".vol-view[data-axis='{axis}']{flag} .vol-overlay")
    canvas.scroll_into_view_if_needed()                        # raw mouse events do not scroll
    page.wait_for_timeout(200)
    return canvas.bounding_box()


def _saved(page, item):
    stored = page.evaluate(f"fetch('/get_annotations?instance_id={item}').then(r => r.json())")
    return json.loads(stored["label_values"]["ct"]["_data"])


def _mask(saved, label, shape):
    from potato.media import volume_masks as vm
    return vm.label_volume(saved, shape, label)


def _away_and_back(page):
    page.locator("#next-btn").click()
    page.wait_for_function("document.querySelector('[data-instance-json]').getAttribute('data-instance-json').includes('second')")
    page.locator("#prev-btn").click()
    page.wait_for_function("document.querySelector('[data-instance-json]').getAttribute('data-instance-json').includes('Follow-up')")
    _ready(page)


@pytest.mark.playwright
class TestVolumeAdvancedTools(BasePlaywrightTest):

    def test_the_item_opens_at_its_frame_and_the_slider_shows_the_others(self, page, advanced_server):
        self.register_and_login(page, advanced_server)
        _ready(page)
        assert page.locator(".vol-frame-label").inner_text() == "2 / 3"
        page.locator(".vol-frame-input").fill("2")
        page.wait_for_timeout(800)
        # The raw values the page fetches for the shown slice are frame 2's.
        k = page.evaluate(f"{MANAGER}.cursor.k")
        values = page.evaluate(f"""(async () => {{ const m = {MANAGER};
            const r = await fetch(m._url({{...m._sliceParams('axial', {k}), raw: 1}}));
            return Array.from(new Int16Array(await r.arrayBuffer())); }})()""")
        from potato.media.volumes import frame_of, view_slice
        expected = view_slice(frame_of(advanced_server.followup, 2), "axial", k)
        assert values == expected.astype(np.int16).ravel().tolist()

    def test_painting_on_the_oblique_view_sets_the_voxel_it_shows(self, page, advanced_server):
        self.register_and_login(page, advanced_server)
        _ready(page)
        page.locator(".vol-tilt-i").fill("40")
        page.locator(".vol-tilt-j").fill("-25")
        page.wait_for_timeout(500)
        page.locator("[data-tool='brush']").click()
        page.locator(".vol-brush-size").fill("1")
        box = _box(page, "oblique")
        fx, fy = 0.5731, 0.4472
        page.mouse.click(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
        page.wait_for_timeout(1500)
        state = page.evaluate(f"(() => {{ const m = {MANAGER}; return [m.tool, m.oblique, "
                              f"m.masks.Lesion ? [...m.masks.Lesion.keys()] : null, "
                              f"document.querySelector('.vol-status').textContent]; }})()")
        assert state[2], state
        cursor = page.evaluate(f"{MANAGER}.cursor")
        from potato.media.volumes import oblique_geometry, oblique_voxels
        cells, _step = oblique_geometry(advanced_server.followup)
        col, row = int(fx * cells), int(fy * cells)
        voxels = oblique_voxels(advanced_server.followup, (cursor["i"], cursor["j"], cursor["k"]), 40, -25)
        want = tuple(int(v) for v in np.rint(voxels[row, col]))
        _away_and_back(page)
        mask = _mask(_saved(page, "followup"), "Lesion", advanced_server.followup.shape)
        assert mask[want], f"voxel {want} not painted; painted {np.argwhere(mask).tolist()[:5]}"

    def test_threshold_and_grow_fill_the_lesion_and_leave_bone_alone(self, page, advanced_server):
        self.register_and_login(page, advanced_server)
        _ready(page)
        shape = advanced_server.followup.shape
        data = advanced_server.followup.frames_data[..., 1]
        lesion = (data > 90) & (data < 200)
        k = page.evaluate(f"{MANAGER}.cursor.k")
        # A box inside the body around the lesion, in the axial view's cells.
        cols = np.where(lesion[:, :, k].any(axis=1))[0]
        rows = np.where(lesion[:, :, k].any(axis=0))[0]
        c0, c1 = shape[0] - 1 - cols.max() - 2, shape[0] - 1 - cols.min() + 2
        r0, r1 = shape[1] - 1 - rows.max() - 2, shape[1] - 1 - rows.min() + 2
        box = _box(page, "axial")
        to_px = lambda c, r: (box["x"] + c / shape[0] * box["width"], box["y"] + r / shape[1] * box["height"])
        page.locator("[data-tool='threshold']").click()
        page.mouse.move(*to_px(c0, r0))
        page.mouse.down()
        page.mouse.move(*to_px(c1, r1), steps=4)
        page.mouse.up()
        page.wait_for_function("document.querySelector('.vol-status').textContent.startsWith('Threshold')")
        page.locator("[data-action='grow-cut']").click()
        page.wait_for_function("document.querySelector('.vol-status').textContent.startsWith('Grew')",
                               timeout=30_000)
        _away_and_back(page)
        saved = _saved(page, "followup")
        got = _mask(saved, "Lesion", shape)
        dice = 2 * (got & lesion).sum() / (got.sum() + lesion.sum())
        assert dice > 0.9, dice
        assert not (got & (data > 600)).any()                  # the bone ring is not lesion

    def test_a_click_on_the_first_scan_moves_the_cursor_through_the_registration(self, page, advanced_server):
        self.register_and_login(page, advanced_server)
        _ready(page)
        base = advanced_server.baseline
        target = (30, 40, 20)                                  # a baseline voxel
        page.evaluate(f"{MANAGER}._cursorFromCompare({list(target)})")  # put its axial slice up
        box = _box(page, "axial", compare=True)
        zoom = page.evaluate(f"(() => {{ const v = {MANAGER}.compareViews.axial; return [v.zoom, v.panX, v.panY, v.overlay.width, v.overlay.height]; }})()")
        col, row = base.shape[0] - 1 - target[0], base.shape[1] - 1 - target[1]
        x = (col + 0.5) / base.shape[0] * zoom[3] * zoom[0] + zoom[1]
        y = (row + 0.5) / base.shape[1] * zoom[4] * zoom[0] + zoom[2]
        page.mouse.click(box["x"] + x * box["width"] / zoom[3], box["y"] + y * box["height"] / zoom[4])
        page.wait_for_timeout(500)
        cursor = page.evaluate(f"{MANAGER}.cursor")
        mm = base.affine @ np.r_[target, 1]
        follow = np.linalg.inv(advanced_server.followup.affine) @ (np.linalg.inv(advanced_server.registration) @ mm)
        assert (cursor["i"], cursor["j"], cursor["k"]) == tuple(int(v) for v in np.rint(follow[:3]))

    def test_linked_zoom_zooms_every_view(self, page, advanced_server):
        self.register_and_login(page, advanced_server)
        _ready(page)
        page.locator(".vol-view[data-axis='axial']:not([data-compare]) .vol-stage").focus()
        page.keyboard.press("+")
        zooms = page.evaluate(f"{MANAGER}._allViews().map(v => v.zoom)")
        assert len(zooms) == 7 and all(z == pytest.approx(1.25) for z in zooms)
        page.locator(".vol-link-input").uncheck()
        page.locator(".vol-view[data-axis='axial']:not([data-compare]) .vol-stage").focus()
        page.keyboard.press("+")
        zooms = page.evaluate(f"{MANAGER}._allViews().map(v => v.zoom)")
        assert sorted(zooms)[-1] == pytest.approx(1.5625) and sorted(zooms)[0] == pytest.approx(1.25)

    def test_painting_in_the_3d_panel_lands_on_niivues_voxel(self, page, advanced_server):
        self.register_and_login(page, advanced_server)
        _ready(page)
        page.wait_for_function("['ready', 'unavailable', 'failed'].includes(document.querySelector('.vol-3d').dataset.state)",
                               timeout=30_000)
        if page.locator(".vol-3d").get_attribute("data-state") != "ready":
            pytest.skip("no WebGL 2 in this browser")
        page.locator(".vol-label-btn[data-label='Bone']").click()
        page.locator(".vol-3d-paint-input").check()
        page.wait_for_timeout(500)
        page.locator(".vol-3d-canvas").scroll_into_view_if_needed()
        page.wait_for_timeout(200)
        canvas = page.locator(".vol-3d-canvas").bounding_box()
        # NiiVue's three planes: the axial one is the left tile.
        x, y = canvas["x"] + canvas["width"] * 0.12, canvas["y"] + canvas["height"] * 0.45
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 12, y, steps=3)
        page.mouse.up()
        page.wait_for_timeout(800)
        cross = page.evaluate(f"(() => {{ const nv = {MANAGER}.nv; return Array.from(nv.frac2vox(nv.scene.crosshairPos)).map(Math.round); }})()")
        _away_and_back(page)
        bone = _mask(_saved(page, "followup"), "Bone", advanced_server.followup.shape)
        assert bone.any() and set(np.argwhere(bone)[:, 2].tolist()) == {cross[2]}
        # The stroke ends at NiiVue's crosshair.
        assert bone[tuple(cross)]


@pytest.mark.playwright
def test_the_viewer_fits_a_phone(advanced_server, browser_instance, playwright_instance):
    # The session's own browser: a second sync Playwright cannot start
    # inside the one the page fixture runs.
    from tests.helpers.mobile import layout_problems
    context = browser_instance.new_context(**playwright_instance.devices["iPhone 13"],
                                  base_url=advanced_server.base_url)
    try:
        page = context.new_page()
        context.request.post(f"{advanced_server.base_url}/auth", form={"email": "vol_phone", "pass": ""})
        page.goto("/annotate")
        _ready(page)
        assert not layout_problems(page, reachable=[".vol-view[data-axis='oblique'] .vol-stage",
                                                    ".vol-tilt-i", ".vol-frame-input",
                                                    ".vol-compare .vol-stage", "#next-btn"])
    finally:
        context.close()
