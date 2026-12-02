"""Skeleton tracing in volume_annotation, driven with real clicks.

Clicks on the axial view add nodes joined in a path; clicking an earlier node
selects it, and the next node starts a branch there. Delete removes the
selected node and joins its children to its parent; undo brings it back. The
skeleton is stored with the item and comes back after navigating away and back.
"""

import json
import os
import time

import pytest
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from tests.selenium.test_vision_prelabel_ui import _Base

nib = pytest.importorskip("nibabel")
np = pytest.importorskip("numpy")
pytest.importorskip("pydicom")

SIZE = 24


class TestVolumeSkeleton(_Base):
    preferred_port = 9399
    needs_tiff = False
    schemes = [{"annotation_type": "volume_annotation", "name": "trace",
                "description": "Trace the neuron", "source_field": "volume",
                "labels": [{"name": "soma"}, {"name": "dendrite"}],
                "tools": ["navigate", "skeleton"]}]
    item = {"id": "n1", "text": "stack 1", "volume": "vol.nii.gz"}
    more_items = [{"id": "n2", "text": "stack 2", "volume": "vol.nii.gz"}]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        data = np.random.default_rng(0).normal(100, 10, (SIZE, SIZE, SIZE)).astype("float32")
        affine = np.diag([0.5, 0.5, 2.0, 1.0])
        nib.save(nib.Nifti1Image(data, affine), os.path.join(cls.test_dir, "media", "vol.nii.gz"))

    def _instance(self):
        return self.driver.execute_script(
            "const e = document.getElementById('instance_id'); return e && e.value;")

    def _stage(self):
        return self.driver.find_element(By.CSS_SELECTOR, ".vol-view[data-axis='axial'] .vol-stage")

    def _click(self, fx, fy):
        stage = self._stage()
        w, h = stage.size["width"], stage.size["height"]
        ActionChains(self.driver).move_to_element_with_offset(
            stage, int(w * (fx - 0.5)), int(h * (fy - 0.5))).click().perform()
        time.sleep(0.2)

    def _nodes(self):
        return self.driver.execute_script(
            "const m = document.querySelector('.volume-annotation-container').annotationManager;"
            "return {nodes: m.nodes, selected: m.selectedNode};")

    def _stored(self, instance_id):
        raw = self.driver.execute_async_script(
            "var done = arguments[arguments.length - 1];"
            "fetch('/get_annotations?instance_id=' + arguments[0], {credentials: 'same-origin'})"
            ".then(r => r.json()).then(done, e => done(String(e)));", instance_id)
        value = ((raw.get("label_values") or {}).get("trace") or {}).get("_data")
        return json.loads(value) if value else None

    def _ready(self):
        WebDriverWait(self.driver, 20).until(lambda d: d.execute_script(
            "const c = document.querySelector('.volume-annotation-container');"
            "return !!(c && c.annotationManager && c.annotationManager.nI);"))

    def test_trace_a_branching_skeleton(self):
        d = self.driver
        self._ready()
        d.find_element(By.CSS_SELECTOR, ".tool-btn[data-tool='skeleton']").click()
        d.find_element(By.CSS_SELECTOR, ".vol-label-btn[data-label='soma']").click()
        self._click(0.5, 0.5)                       # root
        d.find_element(By.CSS_SELECTOR, ".vol-label-btn[data-label='dendrite']").click()
        self._click(0.5, 0.25)                      # path: root -> a -> b
        self._click(0.5, 0.1)
        state = self._nodes()
        root, a, b = state["nodes"]
        self.assertIsNone(root["parent"])
        self.assertEqual((a["parent"], b["parent"]), (root["id"], a["id"]))
        self.assertEqual(state["selected"], b["id"])

        self._click(0.5, 0.25)                      # select a ...
        self.assertEqual(self._nodes()["selected"], a["id"])
        self._click(0.8, 0.25)                      # ... and branch from it
        branch = self._nodes()["nodes"][-1]
        self.assertEqual(branch["parent"], a["id"])
        self.assertEqual(branch["label"], "dendrite")

        # Delete a: its children join the root.
        self._click(0.5, 0.25)
        self._stage().send_keys(Keys.DELETE)
        nodes = {n["id"]: n for n in self._nodes()["nodes"]}
        self.assertNotIn(a["id"], nodes)
        self.assertEqual(nodes[b["id"]]["parent"], root["id"])
        self.assertEqual(nodes[branch["id"]]["parent"], root["id"])
        # Undo brings it back.
        ActionChains(d).key_down(Keys.CONTROL).send_keys("z").key_up(Keys.CONTROL).perform()
        self.assertEqual(len(self._nodes()["nodes"]), 4)

        self.wait_for(lambda: (self._stored("n1") or {}).get("skeleton") and
                      len(self._stored("n1")["skeleton"]["nodes"]) == 4, 10)
        stored = self._stored("n1")["skeleton"]
        self.assertEqual(stored["spacing"], [0.5, 0.5, 2.0])
        self.assertEqual(d.find_element(By.CSS_SELECTOR, ".vol-skeleton-summary").text,
                         "Skeleton: 4 nodes in 1 tree")

        d.find_element(By.ID, "next-btn").click()
        WebDriverWait(d, 10).until(lambda _: self._instance() == "n2")
        d.find_element(By.ID, "prev-btn").click()
        WebDriverWait(d, 10).until(lambda _: self._instance() == "n1")
        self._ready()
        self.wait_for(lambda: len(self._nodes()["nodes"]) == 4, 10)
        self.assertEqual(d.find_element(By.CSS_SELECTOR, ".vol-skeleton-summary").text,
                         "Skeleton: 4 nodes in 1 tree")
        self.assertEqual(self.console_errors(), [])
