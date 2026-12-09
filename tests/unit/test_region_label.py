"""A calibrated label chip for drawn regions and the critique gate (AI
assistance wave 3, idea 13). The embedder is a stand-in (the crop's mean
colour) so the tests need no CLIP weights."""

import json
import os
import random
import shutil

import pytest
from PIL import Image

from potato.ai import region_label as rl
from potato.ai.critique import CritiqueRegion
from tests.helpers.test_utils import create_test_directory


def embed(images):
    import numpy as np
    return np.array([[c / 255.0 for c in img.resize((4, 4)).convert("RGB")
                      .getpixel((2, 2))] for img in images])


def picture(colours):
    """A 200x100 image: one colour on the left, another on the right."""
    img = Image.new("RGB", (200, 100))
    img.paste(Image.new("RGB", (100, 100), colours[0]), (0, 0))
    img.paste(Image.new("RGB", (100, 100), colours[1]), (100, 0))
    return img


RED, BLUE = (220, 20, 20), (20, 20, 220)


class Label:
    def __init__(self, schema, name):
        self.schema, self.name = schema, name

    def get_schema(self):
        return self.schema

    def get_name(self):
        return self.name


class State:
    def __init__(self, items):
        self.items = items              # iid -> objects

    def get_annotated_instance_ids(self):
        return list(self.items)

    def get_label_annotations(self, iid):
        return {Label("objects", "_data"): json.dumps(self.items[iid])}


def box(label, x):
    return {"type": "bbox", "label": label,
            "coordinates": {"x": x / 200, "y": 0.1, "width": 0.4, "height": 0.8}}


@pytest.fixture
def config():
    task_dir = create_test_directory("region_label_unit")
    shutil.rmtree(os.path.join(task_dir, ".potato"), ignore_errors=True)
    rl._models.clear()
    return {"task_dir": task_dir,
            "annotation_schemes": [{"name": "objects", "annotation_type": "image_annotation"}],
            "region_labels": {"enabled": True, "schemes": ["objects"], "min_labels": 10}}


def study(n=12, noise=0.15, seed=0):
    """Items with a red apple on one side and a blue cup on the other; a share
    of labels are swapped, as careless annotators would."""
    rng = random.Random(seed)
    images, states = {}, {}
    for k in range(n):
        left_red = k % 2 == 0
        images[f"i{k}"] = picture((RED, BLUE) if left_red else (BLUE, RED))
        labels = ["apple", "cup"] if left_red else ["cup", "apple"]
        if rng.random() < noise:
            labels = labels[::-1]
        states[f"u{k}"] = State({f"i{k}": [box(labels[0], 10), box(labels[1], 110)]})
    return images, states


def test_fit_learns_the_labels_and_reports_calibration(config):
    images, states = study()
    meta = rl.fit(config, "objects", states, image_for=lambda iid: iid,
                  load_image=lambda ref: images[ref], embedder=embed)
    assert meta["n"] == 24 and meta["labels"] == ["apple", "cup"]
    assert meta["cv_accuracy"] >= 0.7
    assert rl.status(config, "objects")["ready"]


def test_the_chip_is_preselected_only_above_the_confident_threshold(config):
    images, states = study(noise=0.0)
    rl.fit(config, "objects", states, image_for=lambda iid: iid,
           load_image=lambda ref: images[ref], embedder=embed)
    image = picture((RED, BLUE))
    region = CritiqueRegion(index=0, label="", type="bbox", bbox=(10, 10, 80, 80))
    probs = rl.predict(config, "objects", image, region, embedder=embed)
    assert max(probs, key=probs.get) == "apple"
    config["region_labels"]["confident"] = 0.5
    assert rl.chip(config, "objects", image, region, embedder=embed)["label"] == "apple"
    config["region_labels"]["confident"] = 1.0
    assert rl.chip(config, "objects", image, region, embedder=embed) is None


def test_no_chip_and_no_gate_before_a_fit_with_enough_regions(config):
    image = picture((RED, BLUE))
    region = CritiqueRegion(index=0, label="cup", type="bbox", bbox=(10, 10, 80, 80))
    assert rl.chip(config, "objects", image, region, embedder=embed) is None
    images, states = study(n=3)
    with pytest.raises(ValueError, match="min_labels"):
        rl.fit(config, "objects", states, image_for=lambda iid: iid,
               load_image=lambda ref: images[ref], embedder=embed)


class Verdict:
    def __init__(self, verdict):
        self.verdict, self.rationale = verdict, "The model thinks so."


def test_the_gate_keeps_a_wrong_label_flag_only_when_the_classifier_agrees(config):
    images, states = study(noise=0.0)
    rl.fit(config, "objects", states, image_for=lambda iid: iid,
           load_image=lambda ref: images[ref], embedder=embed)
    image = picture((RED, BLUE))
    on_red = (10, 10, 80, 80)
    agreed = rl.gate_verdict(config, "objects", image,
                             CritiqueRegion(0, "cup", "bbox", on_red), Verdict("wrong_label"),
                             embedder=embed)
    assert agreed.verdict == "wrong_label"          # red region drawn as a cup
    demoted = rl.gate_verdict(config, "objects", image,
                              CritiqueRegion(0, "apple", "bbox", on_red), Verdict("wrong_label"),
                              embedder=embed)
    assert demoted.verdict == "uncertain" and "not queued" in demoted.rationale
    other = rl.gate_verdict(config, "objects", image, CritiqueRegion(0, "apple", "bbox", on_red),
                            Verdict("ok"), embedder=embed)
    assert other.verdict == "ok"


@pytest.mark.parametrize("block, match", [
    ({"enabled": True, "schemes": ["nope"]}, "image_annotation"),
    ({"confident": 2}, "confident"),
    ({"min_labels": 3}, "min_labels"),
])
def test_validation(block, match):
    with pytest.raises(ValueError, match=match):
        rl.validate({"annotation_schemes": [], "region_labels": block})


class SavedState:
    """An annotator who saved these shapes on item i1."""

    def __init__(self, shapes):
        self.shapes = shapes
        self.instance_id_to_behavioral_data = {}

    def get_label_annotations(self, iid):
        return {Label("objects", "_data"): json.dumps(self.shapes)} if iid == "i1" else {}


def test_only_a_saved_shape_is_checked():
    """potato-skill: the route ran CLIP on any box and label the page sent."""
    state = SavedState([dict(box("car", 10), id="s1")])
    assert rl.saved_shape(state, "i1", "objects", "s1")["label"] == "car"
    assert rl.saved_shape(state, "i1", "objects", "s2") is None
    assert rl.saved_shape(state, "i2", "objects", "s1") is None


def test_each_saved_shape_is_checked_once_with_a_cap_and_a_throttle():
    from potato.ai.exposure import log_exposure
    rl._last_check.clear()
    state = SavedState([])
    assert rl.may_check(state, "u1", "i1", "s1", "car") is None
    log_exposure(state, "i1", "objects", "region_label", "after_answer",
                 object_id="s1", drawn="car", noted=False)
    rl._last_check.clear()
    assert rl.may_check(state, "u1", "i1", "s1", "car") == "already checked"
    assert rl.may_check(state, "u1", "i1", "s2", "car") is None
    assert rl.may_check(state, "u1", "i1", "s3", "car") == "throttled"
    for n in range(rl.MAX_CHECKS_PER_ITEM):
        log_exposure(state, "i1", "objects", "region_label", "after_answer",
                     object_id=f"x{n}", drawn="car", noted=False)
    rl._last_check.clear()
    assert rl.may_check(state, "u1", "i1", "s9", "car") == "item check cap"
