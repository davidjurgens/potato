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


# -- no pickle, and a guarded file name (CodeQL #629, #633-#636) -------------------

@pytest.mark.parametrize("n_classes", [2, 3])
def test_the_saved_classifier_gives_sklearns_probabilities(n_classes):
    """The fit is kept as coef/intercept/classes in JSON and reproduces
    LogisticRegression.predict_proba, binary (sigmoid) and multinomial."""
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    rng = np.random.RandomState(0)
    X = rng.normal(size=(90, 5))
    y = np.array([["a", "b", "c"][i % n_classes] for i in range(90)])
    X[np.arange(90), np.arange(90) % 5] += 2.0       # something to learn
    model = LogisticRegression(max_iter=2000).fit(X, y)
    saved = rl.LinearClassifier.from_dict(json.loads(json.dumps(
        rl.LinearClassifier.from_sklearn(model).to_dict())))
    assert saved.classes_ == list(model.classes_)
    assert np.allclose(saved.predict_proba(X), model.predict_proba(X), atol=1e-12)


def test_a_fit_is_saved_and_read_without_pickle(config, monkeypatch):
    import pickle
    images, states = study(noise=0.0)
    rl.fit(config, "objects", states, image_for=lambda iid: iid,
           load_image=lambda ref: images[ref], embedder=embed)
    folder = os.path.join(config["task_dir"], ".potato", "region_labels")
    assert sorted(os.listdir(folder)) == ["objects.json", "objects.weights.json"]
    rl._models.clear()

    def refuse(*a, **k):
        raise AssertionError("a pickle was loaded")
    monkeypatch.setattr(pickle, "load", refuse)
    monkeypatch.setattr(pickle, "loads", refuse)
    from potato.ai.critique import regions_from_objects
    region = regions_from_objects([box("apple", 10)], 200, 100)[0]
    probs = rl.predict(config, "objects", picture((RED, BLUE)), region, embedder=embed)
    assert probs is not None and max(probs, key=probs.get) == "apple"


def test_an_old_pickled_fit_is_never_loaded(config):
    """A fit saved by 2.15 as objects.joblib is ignored: status asks for a
    new fit and load reads nothing, so no file can run code on load."""
    folder = os.path.join(config["task_dir"], ".potato", "region_labels")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "objects.json"), "w") as handle:
        json.dump({"n": 500, "labels": ["apple", "cup"]}, handle)
    with open(os.path.join(folder, "objects.joblib"), "wb") as handle:
        handle.write(b"not read")
    assert rl.load(config, "objects") is None
    status = rl.status(config, "objects")
    assert status["ready"] is False and "fit again" in status["reason"]


@pytest.mark.parametrize("name", ["../../escape", "a/b", ".hidden", "", "x\x00y"])
def test_a_scheme_name_that_is_not_a_file_name_reaches_no_file(config, name):
    from potato.ai.study_files import study_file
    with pytest.raises(ValueError):
        study_file(config, "region_labels", name, "json")
    assert rl.load(config, name) is None
    assert rl.status(config, name)["ready"] is False
