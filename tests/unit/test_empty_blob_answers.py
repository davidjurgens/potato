"""
An empty JSON structure does not answer a required question.

Widgets that keep their state as JSON write an empty structure once the
annotator clears them: "[]" for image boxes, a tier map of empty lists, a
video blob whose `video_metadata` is always filled. The server dropped only
"" and None and treated any other string as an answer, so drawing a shape and
deleting it answered a required image, tier or timeline question.

Each EMPTY case is the shape the widget's serialize() writes when it holds
nothing (the file is named beside it); each ANSWERED case is the smallest
state the widget itself treats as an answer.
"""

import json
from unittest.mock import patch

import pytest

from potato.item_state_management import Label
from potato.phase import UserPhase
from potato.server_utils.annotation_values import value_has_answer
from potato.user_state_management import InMemoryUserState

EMPTY = [
    ("image_annotation", []),                                   # image-annotation.js
    ("spatial_annotation", []),                                 # pointcloud/pc-viewer.js
    ("spectrogram_annotation", []),                             # spectrogram-annotation.js
    ("spectrogram_annotation", {"boxes": []}),                  # legacy shape
    ("audio_annotation", {"segments": []}),                     # audio-annotation.js
    ("episode_annotation", {"phases": [], "reward": [],        # episode-timeline.js
                            "outcome": {"result": "", "cause": ""}, "instructions": []}),
    ("tiered_annotation", {"annotations": {"words": [], "gloss": []},
                           "time_slots": {}, "media_duration": 12.3}),
    ("video_annotation", {"video_metadata": {"duration": 4.0, "fps": 30, "width": 640,
                                             "height": 360, "frameCount": 120},
                          "segments": [], "frame_annotations": {}, "keyframes": [],
                          "tracking": {}, "tracks": {}, "relations": []}),
    # Every keyframe of a track deleted: the track entry stays.
    ("video_annotation", {"video_metadata": {"fps": 30}, "segments": [],
                          "tracks": {"t1": {"id": "t1", "label": "car", "keyframes": {}}}}),
    ("volume_annotation", {"volume": "scan.nii.gz", "shape": [64, 64, 32],
                           "spacing": [1.0, 1.0, 2.5], "labels": ["tumor"],
                           "masks": {}, "shapes": []}),
    ("grounding_eval", {"regions": {}, "absent": [], "verdicts": {}}),
    ("grounding_eval", {"regions": {}, "absent": [], "verdicts": {},
                        "spans": [{"text": "the dog", "start": 0, "end": 7}]}),
    ("region_caption", {"captions": []}),
    ("region_caption", {"captions": [{"region": {"x": 10, "y": 20, "w": 5, "h": 5},
                                      "caption": "  "}]}),
    ("rollout_evaluation", {"violations": [], "clean": [],
                            "preference": {"winner": "", "confidence": "2", "rubric": {}},
                            "counterfactual": {"verdict": "", "t": None, "note": "unsure"}}),
    ("affect_grid", {"display_field": "text", "sample_hz": 10, "trace": [], "final": None}),
]

ANSWERED = [
    ("image_annotation", [{"type": "bbox", "x": 1, "y": 2, "width": 3, "height": 4,
                           "label": "cat"}]),
    ("audio_annotation", {"segments": [{"id": "s1", "start_time": 0.0, "end_time": 1.2,
                                        "label": "speech", "annotations": {}}]}),
    # A reward of 0 is a value.
    ("episode_annotation", {"phases": [], "reward": [{"t": 0, "value": 0}],
                            "outcome": {"result": "", "cause": ""}, "instructions": []}),
    ("episode_annotation", {"phases": [], "reward": [],
                            "outcome": {"result": "success", "cause": ""}, "instructions": []}),
    ("tiered_annotation", {"annotations": {"words": [{"start": 0, "end": 400, "value": "hi"}]},
                           "time_slots": {"ts0": 0}, "media_duration": 12.3}),
    ("video_annotation", {"video_metadata": {"fps": 30},
                          "tracks": {"t1": {"id": "t1", "keyframes": {"0": {"x": 1}}}}}),
    ("volume_annotation", {"volume": "scan.nii.gz", "shape": [64, 64, 32],
                           "masks": {"tumor": {"12": "rle..."}}, "shapes": []}),
    # "Not present" is an answer.
    ("grounding_eval", {"regions": {}, "absent": ["e1"], "verdicts": {}}),
    ("region_caption", {"captions": [{"region": {"x": 1}, "caption": "a dog"}]}),
    # "No breaks" on a stream, and a tie, are answers.
    ("rollout_evaluation", {"violations": [], "clean": ["s1"],
                            "preference": {"winner": ""}, "counterfactual": {"verdict": ""}}),
    ("rollout_evaluation", {"violations": [], "clean": [],
                            "preference": {"winner": "__tie__"}, "counterfactual": {}}),
    ("affect_grid", {"trace": [[0.0, 0.1, 0.2]], "final": None}),
]


@pytest.mark.parametrize("kind,blob", EMPTY, ids=[k for k, _ in EMPTY])
def test_an_empty_blob_is_not_an_answer(kind, blob):
    assert value_has_answer(json.dumps(blob), kind, "_data") is False


@pytest.mark.parametrize("kind,blob", ANSWERED, ids=[k for k, _ in ANSWERED])
def test_the_smallest_answer_counts(kind, blob):
    assert value_has_answer(json.dumps(blob), kind, "_data") is True


class TestValuesThatAreNotBlobs:
    def test_typed_text_is_never_read_as_json(self):
        assert value_has_answer("[]", "text", "text_box") is True
        assert value_has_answer("{}", "radio", "free_response") is True

    def test_only_brackets_and_braces_are_parsed(self):
        # An option named "null" or "0" is an answer, not JSON.
        for value in ("null", "0", "false", '""', "yes"):
            assert value_has_answer(value, "radio", value) is True

    def test_numbers_and_booleans_are_content(self):
        assert value_has_answer('{"score": 0}', "agent_scorecard", "scorecard") is True
        assert value_has_answer('[false]', "pairwise", "x") is True

    def test_blank_and_unparseable(self):
        assert value_has_answer("   ", "radio", "a") is False
        assert value_has_answer(None, "radio", "a") is False
        assert value_has_answer("[not json", "radio", "a") is True

    def test_affect_grid_point_is_judged_whole(self):
        # The per-type rule describes the `_data` trace, not the point label.
        assert value_has_answer('{"x": 0.3, "y": -0.2}', "affect_grid", "affect") is True


IID = "item-1"


def _state():
    us = InMemoryUserState("annotator")
    us.advance_to_phase(UserPhase.ANNOTATION, None)
    return us


def _unsatisfied(schemes, user_state):
    from potato import flask_server
    with patch.object(flask_server, "config", {"annotation_schemes": schemes}):
        return flask_server._instance_meets_required_annotation_rules(user_state, IID)


IMAGE = {"annotation_type": "image_annotation", "name": "boxes", "required": True,
         "tools": ["bbox"], "labels": ["cat"]}
TIERS = {"annotation_type": "tiered_annotation", "name": "tiers", "required": True}


class TestTheGate:
    def test_boxes_drawn_then_deleted_do_not_answer(self):
        us = _state()
        us.add_label_annotation(IID, Label("boxes", "_data"), "[]")
        assert _unsatisfied([IMAGE], us) == ["boxes"]

    def test_a_box_answers(self):
        us = _state()
        us.add_label_annotation(IID, Label("boxes", "_data"), json.dumps(ANSWERED[0][1]))
        assert _unsatisfied([IMAGE], us) == []

    def test_an_emptied_tier_map_does_not_answer(self):
        us = _state()
        us.add_label_annotation(IID, Label("tiers", "_data"), json.dumps(
            {"annotations": {"words": []}, "time_slots": {}, "media_duration": 3.0}))
        assert _unsatisfied([TIERS], us) == ["tiers"]

    def test_phase_page_agrees(self):
        from potato import routes
        us = InMemoryUserState("participant")
        us.advance_to_phase(UserPhase.PRESTUDY, "survey")
        us.add_label_annotation(None, Label("boxes", "_data"), "[]")
        with patch.object(routes, "config", {"_phase_page_schemes": {"survey": [IMAGE]}}):
            assert routes._unmet_required_labels(us) == ["boxes"]
            us.add_label_annotation(None, Label("boxes", "_data"), json.dumps(ANSWERED[0][1]))
            assert routes._unmet_required_labels(us) == []


class TestAnEmptyListThatIsAnAnswer:
    """speech_transcript and multi_document_event store "" for no answer and
    write "[]" only when the annotator acts: clearing every flag on an item
    that arrived with some, or emptying a document that had memberships.
    Found by potato-skill: the generic rule refused both."""

    @pytest.mark.parametrize("kind,label", [("speech_transcript", "speech_errors"),
                                            ("multi_document_event", "events")])
    def test_empty_list_answers_and_blank_does_not(self, kind, label):
        assert value_has_answer("[]", kind, label) is True
        assert value_has_answer("", kind, label) is False

    def test_the_gate_accepts_it(self):
        scheme = {"annotation_type": "speech_transcript", "name": "speech_errors",
                  "required": True}
        us = _state()
        us.add_label_annotation(IID, Label("speech_errors", "speech_errors"), "[]")
        assert _unsatisfied([scheme], us) == []
