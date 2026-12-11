"""Grading a training question whose gold answer is "Nothing to mark here"."""

import pytest

from potato.server_utils.config_module import ConfigValidationError, _nothing_gold_problem
from potato.server_utils.training_grading import check_training_answer

NOTHING = {"nothing_here": True}
BOX = '[{"type": "bbox", "label": "car", "x": 0.1, "y": 0.1, "width": 0.2, "height": 0.2}]'


def test_a_tick_with_no_marks_is_right():
    assert check_training_answer({}, {"cars": NOTHING}, nothing={"cars"})
    # The widget's empty structure is not a mark.
    assert check_training_answer({"cars": "[]"}, {"cars": NOTHING}, nothing={"cars"})


def test_no_tick_or_marks_beside_it_is_wrong():
    assert not check_training_answer({}, {"cars": NOTHING}, nothing=set())
    assert not check_training_answer({}, {"cars": NOTHING})
    assert not check_training_answer({"cars": BOX}, {"cars": NOTHING}, nothing={"cars"})


def test_other_gold_answers_are_graded_as_before():
    assert check_training_answer({"tone": "calm"}, {"tone": "calm"}, nothing={"cars"})
    assert not check_training_answer({}, {"tone": "calm"}, nothing={"tone"})


SCHEMES = [
    {"name": "cars", "annotation_type": "image_annotation", "required": True},
    {"name": "optional_cars", "annotation_type": "image_annotation"},
    {"name": "tone", "annotation_type": "radio", "labels": ["calm"], "required": True},
]


@pytest.mark.parametrize("scheme, ok", [("cars", True), ("optional_cars", False),
                                        ("tone", False)])
def test_the_gold_is_refused_where_no_checkbox_is_shown(scheme, ok):
    problem = _nothing_gold_problem(SCHEMES, scheme, NOTHING)
    assert (problem is None) is ok
    assert _nothing_gold_problem(SCHEMES, scheme, "calm") is None


def test_a_training_file_with_an_unanswerable_gold_stops_loading():
    import json
    import os
    from potato.flask_server import load_training_data
    from tests.helpers.test_utils import cleanup_test_directory, create_test_directory
    root = create_test_directory("training_nothing_gold")
    try:
        path = os.path.join(root, "training.json")

        def load(scheme):
            with open(path, "w") as handle:
                json.dump({"training_instances": [
                    {"id": "t1", "text": "x", "correct_answers": {scheme: NOTHING}}]}, handle)
            load_training_data({"training": {"enabled": True, "data_file": path},
                                "annotation_schemes": SCHEMES, "task_dir": root})

        load("cars")
        with pytest.raises(ConfigValidationError, match="Nothing to mark here"):
            load("tone")
    finally:
        cleanup_test_directory(root)


# What an untouched widget stores, as the collapse hands it to grading, and
# the same widget with one mark. Video always writes its metadata and a tier
# map its time slots, so without the type these read as marked.
WIDGETS = [
    ("image_annotation", "[]", BOX),
    ("audio_annotation", '{"segments": []}',
     '{"segments": [{"start_time": 1, "end_time": 2, "label": "call"}]}'),
    ("tiered_annotation", '{"annotations": {"t": []}, "time_slots": {}, "media_duration": 3}',
     '{"annotations": {"t": [{"start": 0, "end": 1, "value": "x"}]}, "time_slots": {}}'),
    ("video_annotation", '{"video_metadata": {"duration": 9, "fps": 30}, "segments": []}',
     '{"video_metadata": {"duration": 9}, "segments": [{"start": 1, "end": 2, "label": "a"}]}'),
    ("volume_annotation", '{"volume": "v", "masks": {}, "shapes": []}',
     '{"volume": "v", "masks": {}, "shapes": [{"type": "point", "label": "x"}]}'),
]


@pytest.mark.parametrize("atype, empty, marked", WIDGETS)
def test_an_untouched_widget_and_a_tick_is_right(atype, empty, marked):
    types = {"q": atype}
    assert check_training_answer({"q": empty}, {"q": NOTHING}, nothing={"q"},
                                 schema_types=types)
    assert not check_training_answer({"q": marked}, {"q": NOTHING}, nothing={"q"},
                                     schema_types=types)
