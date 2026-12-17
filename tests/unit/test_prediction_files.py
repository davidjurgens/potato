"""The shared reader for files of labels produced elsewhere.

The labeling engine's ``static`` source and a machine annotator's
``predictions_file`` both read through it, so the shapes one accepts the
other must accept too.
"""

import json
import os

import pytest

from potato.server_utils.prediction_files import read_prediction_records
from tests.helpers.test_utils import cleanup_test_directory, create_test_directory


@pytest.fixture
def workdir():
    path = create_test_directory("prediction_files")
    yield path
    cleanup_test_directory(path)


def _write(workdir, name, text):
    path = os.path.join(workdir, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _key(rows):
    return sorted((r["id"], r["schema"], json.dumps(r["label"]),
                   r.get("annotator")) for r in rows)


class TestShapes:
    def test_json_lines_rows(self, workdir):
        path = _write(workdir, "rows.jsonl",
                      '{"id": "a", "schema": "s", "label": "x", "confidence": 0.7}\n'
                      '{"id": "b", "schema": "s", "label": "y"}\n')
        rows = read_prediction_records(path)
        assert _key(rows) == [("a", "s", '"x"', None), ("b", "s", '"y"', None)]
        assert rows[0]["confidence"] == 0.7

    def test_a_map_of_items(self, workdir):
        path = _write(workdir, "map.json",
                      json.dumps({"a": {"s": "x", "t": ["p", "q"]}}))
        assert _key(read_prediction_records(path)) == [
            ("a", "s", '"x"', None), ("a", "t", '["p", "q"]', None)]

    def test_records_under_predictions(self, workdir):
        path = _write(workdir, "records.jsonl",
                      '{"id": "a", "predictions": {"s": {"label": "x", "confidence": 0.9}}}\n')
        rows = read_prediction_records(path)
        assert _key(rows) == [("a", "s", '"x"', None)]
        assert rows[0]["confidence"] == 0.9

    def test_records_under_a_named_field(self, workdir):
        path = _write(workdir, "field.jsonl",
                      '{"instance_id": "a", "model_out": {"s": "x"}}\n')
        assert _key(read_prediction_records(path, field="model_out")) == [
            ("a", "s", '"x"', None)]

    def test_a_one_line_file_is_one_row_not_a_map(self, workdir):
        # Read as a map it named an item "id" and gave the real item nothing.
        path = _write(workdir, "one.jsonl", '{"id": "a", "schema": "s", "label": "x"}\n')
        assert _key(read_prediction_records(path)) == [("a", "s", '"x"', None)]


class TestPanels:
    def test_rows_keep_their_annotator(self, workdir):
        path = _write(workdir, "panel.jsonl",
                      '{"id": "a", "annotator": "gpt_a", "schema": "s", "label": "x"}\n'
                      '{"id": "a", "annotator": "gpt_b", "schema": "s", "label": "y"}\n')
        assert _key(read_prediction_records(path)) == [
            ("a", "s", '"x"', "gpt_a"), ("a", "s", '"y"', "gpt_b")]

    def test_a_record_passes_its_annotator_to_each_label(self, workdir):
        path = _write(workdir, "panel_records.jsonl",
                      '{"id": "a", "annotator": "gpt_a", "predictions": {"s": "x", "t": "z"}}\n')
        assert {r["annotator"] for r in read_prediction_records(path)} == {"gpt_a"}


class TestFailures:
    def test_a_missing_file(self, workdir):
        with pytest.raises(FileNotFoundError):
            read_prediction_records(os.path.join(workdir, "absent.jsonl"))

    def test_a_bad_line_names_its_number(self, workdir):
        path = _write(workdir, "bad.jsonl",
                      '{"id": "a", "schema": "s", "label": "x"}\n{not json}\n')
        with pytest.raises(ValueError, match="line 2"):
            read_prediction_records(path)
