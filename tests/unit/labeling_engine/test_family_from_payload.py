"""Family.from_payload: a model's prediction read the way a person's answer is.

Model validation scores a model against people with each family's ``loss``.
That is only fair if the model's payload becomes the same kind of value a
person's stored answer becomes. These pin the payload shapes Potato already
produces (write-back, imports, engine sources, quality_control's
``{"label", "confidence"}``) for each family.
"""

import json
import math

import pytest

from potato.labeling_engine.families import Predicted, family_for
from potato.labeling_engine.schemes import SchemeSpec


def fam(**scheme):
    scheme.setdefault("name", "s")
    return family_for(SchemeSpec.from_scheme(scheme))


RADIO = dict(annotation_type="radio", labels=["positive", "negative", "neutral"])


class TestNominal:

    @pytest.mark.parametrize("payload,value,conf", [
        ("positive", "positive", None),
        ({"label": "negative", "confidence": 0.8}, "negative", 0.8),
        ({"value": "neutral", "score": "0.4"}, "neutral", 0.4),
        ([{"label": "positive", "confidence": 0.2}, {"label": "negative", "confidence": 0.7}],
         "negative", 0.7),
        ({"positive": 0.1, "negative": 0.3, "neutral": 0.6}, "neutral", 0.6),
    ])
    def test_shapes(self, payload, value, conf):
        p = fam(**RADIO).from_payload(payload)
        assert p.value == value and p.confidence == conf

    def test_a_distribution_is_kept(self):
        p = fam(**RADIO).from_payload({"positive": 0.1, "negative": 0.3, "neutral": 0.6})
        assert p.class_probs == {"positive": 0.1, "negative": 0.3, "neutral": 0.6}

    def test_the_value_compares_like_a_persons(self):
        f = fam(**RADIO)
        person = f.human_value({"positive": True})
        assert f.correct(f.from_payload({"label": "positive", "confidence": 0.9}).value, person)
        assert not f.correct(f.from_payload("negative").value, person)

    @pytest.mark.parametrize("bad", [float("nan"), 1.5, -0.1, True, "high"])
    def test_a_confidence_outside_0_1_is_none(self, bad):
        assert fam(**RADIO).from_payload({"label": "positive", "confidence": bad}).confidence is None

    def test_nothing_is_none(self):
        assert fam(**RADIO).from_payload(None).value is None


def test_ordinal_reads_like_nominal():
    f = fam(annotation_type="likert", size=5)
    assert f.from_payload({"label": "4", "confidence": 0.6}).value == "4"


class TestContinuous:

    @pytest.mark.parametrize("payload,value", [(3.5, 3.5), ("7", 7.0), ({"value": 2, "confidence": 0.9}, 2.0)])
    def test_shapes(self, payload, value):
        assert fam(annotation_type="slider", min_value=0, max_value=10).from_payload(payload).value == value

    def test_a_bool_is_not_a_number(self):
        assert fam(annotation_type="slider").from_payload(True).value is None


class TestMultiLabel:

    def test_a_list_of_labels_with_scores(self):
        f = fam(annotation_type="multiselect", labels=["a", "b", "c"])
        p = f.from_payload([{"label": "b", "confidence": 0.9}, {"label": "a", "confidence": 0.6}])
        assert p.value == ["a", "b"] and p.confidence == 0.6 and p.class_probs == {"a": 0.6, "b": 0.9}

    def test_bare_labels(self):
        f = fam(annotation_type="multiselect", labels=["a", "b", "c"])
        assert f.from_payload(["c", "a"]).value == ["a", "c"]
        assert f.from_payload({"labels": ["b"]}).value == ["b"]


BOXES = dict(annotation_type="image_annotation", labels=["person", "car"], tools=["bbox"])


class TestGeometry:

    def test_object_scores_follow_the_objects(self):
        f = fam(**BOXES)
        payload = [{"type": "bbox", "label": "person", "bbox": [0.1, 0.1, 0.2, 0.2], "score": 0.9},
                   {"type": "bbox", "label": "car", "bbox": [0.5, 0.5, 0.2, 0.2], "confidence": 0.4}]
        p = f.from_payload(payload)
        assert [o["label"] for o in p.value] == ["person", "car"]
        assert p.object_confidences == [0.9, 0.4] and p.confidence == 0.4

    def test_stored_shape_reads_too(self):
        f = fam(**BOXES)
        stored = {"_data": json.dumps([{"type": "bbox", "label": "car",
                                         "coordinates": {"x": 0, "y": 0, "width": 0.5, "height": 0.5}}])}
        p = f.from_payload(stored)
        assert len(p.value) == 1 and p.object_confidences == [None] and p.confidence is None

    def test_no_boxes_is_an_answer(self):
        p = fam(**BOXES).from_payload([])
        assert p.value == [] and p.object_confidences == []


def test_trace_steps():
    f = fam(annotation_type="process_reward")
    p = f.from_payload({"0": 1, "1": -1, "confidence": 0.7})
    assert p.value and p.confidence == 0.7


def test_predicted_defaults():
    p = Predicted("x")
    assert p.confidence is None and p.object_confidences == [] and p.class_probs == {}


def test_canonical_segments_compare_with_a_persons_segments():
    f = fam(annotation_type="audio_annotation", labels=["speech", "music"])
    p = f.from_payload([{"start": 1.0, "end": 2.0, "label": "speech", "confidence": 0.8}])
    person = f.human_value({"_data": json.dumps({"segments": [
        {"start_time": 1.0, "end_time": 2.0, "label": "speech"}]})})
    assert p.confidence == 0.8 and f.correct(p.value, person)


def test_canonical_boxes_compare_with_a_persons_boxes():
    f = fam(**BOXES)
    p = f.from_payload([{"type": "bbox", "label": "car", "bbox": [0.1, 0.1, 0.3, 0.3], "score": 0.7}])
    person = f.human_value({"_data": json.dumps([{"type": "bbox", "label": "car", "coordinates": {
        "x": 0.1, "y": 0.1, "width": 0.3, "height": 0.3}}])})
    assert p.object_confidences == [0.7] and f.correct(p.value, person)


@pytest.mark.parametrize("payload,value", [
    ({"positive": 0.5, "score": 0.9}, "positive"),
    ({"positive": 1, "confidence": 0.9}, "positive"),
    ({"positive": 0.2, "zzz": 0.8}, None),
    ("negative", "negative"),
])
def test_a_confidence_field_is_not_a_label(payload, value):
    assert fam(**RADIO).from_payload(payload).value == value


def test_likert_probability_map_and_float_text():
    f = fam(annotation_type="likert", size=5)
    assert f.from_payload({"3": 0.6, "confidence": 0.9}).value == "3"
    assert f.from_payload("3.0").value == "3"


def test_multilabel_map_ignores_confidence():
    f = fam(annotation_type="multiselect", labels=["a", "b"])
    assert f.from_payload({"a": 0.9, "b": 0.1, "confidence": 0.7}).value == ["a"]


@pytest.mark.parametrize("box", [[0.1, 0.1, 0, 0.2], [0.1, 0.1, -0.2, 0.2], [float("nan"), 0, 1, 1]])
def test_a_box_without_area_is_dropped(box):
    p = fam(**BOXES).from_payload([{"type": "bbox", "label": "car", "bbox": box}])
    assert p.value == []


@pytest.mark.parametrize("payload", [[{"step": 0, "label": 1}, {"step": 1, "label": -1}],
                                     [{"step_index": 0, "rating": 1}, {"step_index": 1, "rating": -1}]])
def test_trace_step_records(payload):
    assert fam(annotation_type="process_reward").from_payload(payload).value
