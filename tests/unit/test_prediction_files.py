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


class TestSpreadsheets:
    def test_a_wide_csv_has_a_column_per_coder(self, workdir):
        path = _write(workdir, "panel.csv",
                      "id,text,gpt_a,gpt_a:rationale,sonnet_a\n"
                      "p1,Some post,favor,Supports it,against\n"
                      "p2,Other post,,,none\n")
        rows = read_prediction_records(path, scheme="stance")
        got = sorted((r["id"], r["annotator"], r["label"]) for r in rows)
        # "text" is read as a coder here; the loaders drop item fields.
        assert ("p1", "gpt_a", "favor") in got
        assert ("p1", "sonnet_a", "against") in got
        assert ("p2", "sonnet_a", "none") in got
        assert not any(r["id"] == "p2" and r["annotator"] == "gpt_a" for r in rows)
        gpt = next(r for r in rows if r["annotator"] == "gpt_a")
        assert gpt["rationale"] == "Supports it"

    def test_a_coder_scheme_header_names_the_scheme(self, workdir):
        path = _write(workdir, "panel.csv", "id,gpt_a:stance,gpt_a:topic\np1,favor,tax\n")
        rows = read_prediction_records(path)
        assert {(r["schema"], r["label"]) for r in rows} == {("stance", "favor"),
                                                             ("topic", "tax")}

    def test_a_bare_header_with_several_schemes_names_no_scheme(self, workdir):
        path = _write(workdir, "panel.csv", "id,gpt_a\np1,favor\n")
        rows = read_prediction_records(path)
        assert rows[0]["schema"] is None

    def test_a_long_csv(self, workdir):
        path = _write(workdir, "long.tsv",
                      "id\tannotator\tschema\tlabel\trationale\n"
                      "p1\tgpt_a\tstance\tfavor\tbecause\n")
        rows = read_prediction_records(path)
        assert rows == [{"id": "p1", "schema": "stance", "label": "favor",
                         "annotator": "gpt_a", "rationale": "because"}]

    def test_an_xlsx_sheet(self, workdir):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.append(["id", "coder_1", "coder_2"])
        sheet.append(["p1", "favor", 3.0])
        path = os.path.join(workdir, "codes.xlsx")
        book.save(path)
        rows = read_prediction_records(path, scheme="stance")
        assert sorted((r["annotator"], r["label"]) for r in rows) == [
            ("coder_1", "favor"), ("coder_2", 3)]

    def test_a_sheet_without_an_id_column_is_refused(self, workdir):
        path = _write(workdir, "bad.csv", "post,gpt_a\np1,favor\n")
        with pytest.raises(ValueError, match="id column"):
            read_prediction_records(path, scheme="stance")


class TestSilentDrops:
    def test_a_formula_with_no_calculated_value_is_reported(self, workdir, caplog):
        import logging
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.append(["id", "m1", "m2"])
        sheet.append(["i1", "pos", "=B2"])
        path = os.path.join(workdir, "formula.xlsx")
        book.save(path)
        with caplog.at_level(logging.WARNING):
            rows = read_prediction_records(path, scheme="s")
        assert not any(r["annotator"] == "m2" for r in rows)
        assert "formula cell" in caplog.text

    def test_rows_without_an_id_are_reported(self, workdir, caplog):
        import logging
        path = _write(workdir, "merged.csv", "id,m1\ni1,pos\n,neg\n")
        with caplog.at_level(logging.WARNING):
            read_prediction_records(path, scheme="s")
        assert "1 row(s) have answers but no id" in caplog.text
