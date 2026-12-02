"""potato recordings export: recordings become items for a rating task."""

import json
import os

import yaml

from potato.item_state_management import Label
from potato.phase import UserPhase
from potato.recordings import annotator_dir, main, parse_answer, resolve, store_take
from potato.user_state_management import InMemoryUserState
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


def _study(tmp):
    out = os.path.join(tmp, "out")
    data = os.path.join(tmp, "data.jsonl")
    with open(data, "w") as f:
        f.write(json.dumps({"id": "p1", "text": "Oh, it's you."}) + "\n")
    config = {"task_dir": tmp, "output_annotation_dir": out, "data_files": [data],
              "item_properties": {"id_key": "id", "text_key": "text"},
              "annotation_schemes": [{"annotation_type": "record_audio", "name": "take",
                                      "description": "d"}]}
    path = os.path.join(tmp, "config.yaml")
    with open(path, "w") as f:
        yaml.dump(config, f)
    return config, path, out


def _answer(config, user, data=b"OggS fake audio"):
    relative = store_take(config, user, "p1", "take", data, "audio/ogg")
    state = InMemoryUserState(user)
    state.current_phase_and_page = (UserPhase.ANNOTATION, None)
    state.add_label_annotation("p1", Label("take", "recording"),
                               json.dumps({"file": relative, "duration": 1.5, "mime": "audio/ogg",
                                           "takes": 1}))
    user_dir = os.path.join(config["output_annotation_dir"], user)
    os.makedirs(user_dir, exist_ok=True)
    state.save(user_dir)
    return relative


def test_export_writes_items_and_copies_the_audio():
    tmp = os.path.abspath(create_test_directory("recordings_export"))
    try:
        config, path, out = _study(tmp)
        _answer(config, "alice")
        _answer(config, "bob")
        dest = os.path.join(tmp, "rating")
        assert main(["export", path, "--to", dest]) == 0
        with open(os.path.join(dest, "recordings.jsonl")) as f:
            items = [json.loads(line) for line in f]
        assert sorted(i["recorded_by"] for i in items) == ["speaker_1", "speaker_2"]
        for item in items:
            assert item["source_id"] == "p1" and item["prompt"] == "Oh, it's you."
            assert item["audio"].startswith("/media/recordings/rec_")
            assert os.path.isfile(os.path.join(dest, item["audio"].lstrip("/")))
            assert "alice" not in json.dumps(item) and "bob" not in json.dumps(item)
        assert main(["export", path, "--to", dest, "--names"]) == 0
        with open(os.path.join(dest, "recordings.jsonl")) as f:
            assert sorted(json.loads(line)["recorded_by"] for line in f) == ["alice", "bob"]
    finally:
        cleanup_test_directory(tmp)


def test_an_answer_pointing_into_another_annotators_folder_is_not_exported():
    tmp = os.path.abspath(create_test_directory("recordings_export_foreign"))
    try:
        config, path, out = _study(tmp)
        alice_file = _answer(config, "alice")
        # mallory's answer names alice's file
        state = InMemoryUserState("mallory")
        state.current_phase_and_page = (UserPhase.ANNOTATION, None)
        state.add_label_annotation("p1", Label("take", "recording"), json.dumps({"file": alice_file}))
        os.makedirs(os.path.join(out, "mallory"), exist_ok=True)
        state.save(os.path.join(out, "mallory"))
        dest = os.path.join(tmp, "rating")
        main(["export", path, "--to", dest])
        with open(os.path.join(dest, "recordings.jsonl")) as f:
            assert len(f.readlines()) == 1
    finally:
        cleanup_test_directory(tmp)


def test_resolve_refuses_paths_outside_the_recordings_folder():
    config = {"output_annotation_dir": "/tmp/nowhere-potato"}
    for bad in ("../x.ogg", "a/../../x", "/etc/passwd", "a/b/c.ogg", "a\\b.ogg", ".hidden/x.ogg"):
        assert resolve(config, bad) is None


def test_annotator_dir_is_unique_per_name():
    assert annotator_dir("a b") != annotator_dir("a_b")
    assert parse_answer("not json") is None
