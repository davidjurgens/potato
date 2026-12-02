"""video_annotation relations between tracks: config and saved-answer checks."""

import json

import pytest

from potato.server_utils.config_module import ConfigValidationError, validate_single_annotation_scheme
from potato.server_utils.schemas.track_relations import answer_problem, normalize_relations

SCHEME = {"annotation_type": "video_annotation", "name": "scene", "description": "d",
          "mode": "tracking", "labels": ["grasper", "gallbladder"],
          "relations": [{"name": "retracts", "subject_labels": ["grasper"],
                         "object_labels": ["gallbladder"]}]}
ANSWER = {"tracks": {"t1": {"label": "grasper"}, "t2": {"label": "gallbladder"}},
          "relations": [{"id": "r1", "subject": "t1", "predicate": "retracts", "object": "t2",
                         "start_frame": 3, "end_frame": 40}]}


def test_the_scheme_validates():
    validate_single_annotation_scheme(dict(SCHEME), "annotation_schemes[0]")


@pytest.mark.parametrize("change", [
    {"relations": []}, {"relations": [{"name": ""}]}, {"relations": [{"name": "a"}, {"name": "a"}]},
    {"relations": [{"name": "a", "subject_labels": ["scalpel"]}]},
    {"relations": [{"name": "a", "verb": "x"}]},
    {"mode": "segment"},
])
def test_bad_relations_are_refused(change):
    with pytest.raises(ConfigValidationError):
        validate_single_annotation_scheme(dict(SCHEME, **change), "annotation_schemes[0]")


def _rel(**change):
    return json.dumps(dict(ANSWER, relations=[dict(ANSWER["relations"][0], **change)]))


@pytest.mark.parametrize("value, ok", [
    (json.dumps(ANSWER), True),
    (_rel(predicate="cuts"), False),
    (_rel(start_frame=50), False),
    (_rel(object="t9"), False),
    (_rel(object="t1"), False),
    (_rel(start_frame=-1), False),
    (json.dumps({"tracks": {}}), True),        # no relations key: nothing to check
    (_rel(subject="t2", object="t1"), False),  # gallbladder retracts grasper: labels swapped
    (_rel(id=""), False),
    (_rel(end_frame=10**12), False),
    (_rel(extra=1), False),
    (json.dumps({"relations": ANSWER["relations"]}), False),   # no tracks at all
    (json.dumps(dict(ANSWER, relations=ANSWER["relations"] * 2)), False),   # repeated id
])
def test_saved_relations_are_checked(value, ok):
    assert (answer_problem(SCHEME, value) is None) is ok


def test_normalize_keeps_label_limits():
    assert normalize_relations(SCHEME["relations"], ["grasper", "gallbladder"], "s") == [
        {"name": "retracts", "subject_labels": ["grasper"], "object_labels": ["gallbladder"]}]
