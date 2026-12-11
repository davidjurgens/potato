"""Snapshot records carry every kind of stored answer.

``annotation_records`` read labels and spans only. A "Nothing to mark here"
answer (``instance_id_to_nothing``) and span links, coreference chains and
events (their own stores) were left out of ``annotations.jsonl``, out of the
content hash, and out of ``snapshot diff``.
"""

import json
import os
import stat

import pytest
import yaml

from potato.snapshots import build, diff
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


@pytest.fixture
def project():
    root = create_test_directory("snapshot_nothing")
    os.makedirs(os.path.join(root, "data"))
    with open(os.path.join(root, "data", "items.jsonl"), "w") as handle:
        for i in range(2):
            handle.write(json.dumps({"id": f"i{i}", "text": f"t{i}"}) + "\n")
    config = {"annotation_task_name": "Snap", "task_dir": ".",
              "output_annotation_dir": "annotation_output/",
              "data_files": ["data/items.jsonl"],
              "item_properties": {"id_key": "id", "text_key": "text"},
              "annotation_schemes": [
                  {"annotation_type": "span", "name": "ents", "description": "d",
                   "labels": ["PER"], "required": True},
                  {"annotation_type": "span_link", "name": "rels", "description": "d",
                   "span_schema": "ents", "link_types": [{"name": "knows"}]},
                  {"annotation_type": "event_annotation", "name": "evs",
                   "description": "d", "span_schema": "ents",
                   "event_types": [{"type": "MEET", "arguments": []}]}]}
    path = os.path.join(root, "config.yaml")
    with open(path, "w") as handle:
        yaml.safe_dump(config, handle)
    yield root, path
    for dirpath, _dirs, filenames in os.walk(root):
        for name in filenames:
            os.chmod(os.path.join(dirpath, name), stat.S_IRUSR | stat.S_IWUSR)
    cleanup_test_directory(root)


def _state(root, user, **stores):
    folder = os.path.join(root, "annotation_output", user)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "user_state.json"), "w") as handle:
        json.dump({"user_id": user, **stores}, handle)


LINK = {"id": "l1", "schema": "rels", "link_type": "knows",
        "span_ids": ["s1", "s2"], "direction": "directed", "properties": {}}
EVENT = {"id": "e1", "schema": "evs", "event_type": "MEET",
         "trigger_span_id": "s1", "arguments": [], "properties": {}}


def _records(path):
    return build.annotation_records(build.project_paths(path))


def test_nothing_here_is_a_record(project):
    root, path = project
    _state(root, "a", instance_id_to_nothing={"i0": ["ents"],
                                              "__phase_page__:survey": ["ents"]})
    records = _records(path)
    assert records == [{"annotator": "a", "item": "i0", "schema": "ents",
                        "value": {"nothing_here": True}}]


SPANS = [[{"schema": "ents", "name": "PER", "start": 0, "end": 4, "id": "s1"}, True],
         [{"schema": "ents", "name": "PER", "start": 9, "end": 12, "id": "s2"}, True]]


def test_links_and_events_are_records_that_name_their_spans(project):
    root, path = project
    _state(root, "a", instance_id_to_span_to_value={"i0": SPANS},
           instance_id_to_link_to_value={"i0": {"l1": LINK}},
           instance_id_to_event_to_value={"i0": {"e1": {
               **EVENT, "arguments": [{"role": "with", "span_id": "s2"}]}}})
    by_schema = {r["schema"]: r for r in _records(path)}
    link = by_schema["rels"]["value"]["links"][0]
    assert link["spans"] == [["ents", "PER", 0, 4], ["ents", "PER", 9, 12]]
    assert link["link_type"] == "knows" and "id" not in link
    event = by_schema["evs"]["value"]["events"][0]
    assert event["trigger"] == ["ents", "PER", 0, 4]
    assert event["arguments"] == [{"role": "with", "span": ["ents", "PER", 9, 12]}]
    assert "id" not in event


def test_the_same_links_under_new_ids_are_the_same_record(project):
    # Ids are generated, so re-drawing identical spans and links gives new
    # ones. The record names spans by position, so it does not change.
    root, path = project
    _state(root, "a", instance_id_to_span_to_value={"i0": SPANS},
           instance_id_to_link_to_value={"i0": {"l1": LINK}})
    before = _records(path)
    renamed = [[{**span, "id": "x" + span["id"]}, v] for span, v in SPANS]
    _state(root, "a", instance_id_to_span_to_value={"i0": renamed},
           instance_id_to_link_to_value={"i0": {"l9": {
               **LINK, "id": "l9", "span_ids": ["xs1", "xs2"]}}})
    assert _records(path) == before


def test_diff_says_when_the_formats_differ():
    old = {"id": "a", "content_hash": "x", "format": 1, "items": [], "records": []}
    new = {"id": "b", "content_hash": "y", "format": build.FORMAT_VERSION,
           "items": [], "records": []}
    result = diff.diff_snapshots(old, new)
    assert result["format_changed"] == {"from": 1, "to": build.FORMAT_VERSION}
    assert "format 1 -> 2" in diff.format_diff(result)
    assert diff.diff_snapshots(new, new)["format_changed"] is None


def test_a_tick_changes_the_hash_and_shows_in_diff(project):
    root, path = project
    _state(root, "a", instance_id_to_nothing={})
    paths = build.project_paths(path)
    ids = build.item_ids(paths)
    before = build.annotation_records(paths)
    hash_before = build.content_hash(paths, before, ids)
    _state(root, "a", instance_id_to_nothing={"i1": ["ents"]})
    after = build.annotation_records(paths)
    assert build.content_hash(paths, after, ids) != hash_before
    changes = diff.diff_snapshots(
        {"id": "old", "content_hash": "x", "items": ids, "records": before},
        {"id": "new", "content_hash": "y", "items": ids, "records": after})
    assert changes["annotations"]["added"] == [
        {"annotator": "a", "item": "i1", "schema": "ents"}]
